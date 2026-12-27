import unittest
from unittest import mock

from tests.helpers import addon, h, stream
from ponte import config, health, releases, search, store, upstream


class Merge(unittest.TestCase):
    def setUp(self):
        upstream.streams_cache = upstream.TTLCache()

    def test_merge_by_hash_and_keep_seed_hint(self):
        a = [stream(h(1), "A.S01E01.mkv"), stream(h(2), "B.S01E01.mkv")]
        b = [dict(stream(h(1), "A.S01E01.mkv"), _meta={"seeders": 18}), stream(h(3), "C.S01E01.mkv")]
        answers = {"Uno": a, "Due": b}

        def fake(addon, path):
            return [dict(s, _source=addon.name) for s in answers[addon.name]]
        with mock.patch.object(config, "ADDONS", [addon("Uno"), addon("Due", per_min=5)]), \
                mock.patch.object(upstream, "_addon_streams", fake):
            got, _ = upstream.streams("series/tt1:1:1")
        self.assertEqual([s["infoHash"] for s in got], [h(1), h(2), h(3)])
        self.assertEqual(got[0]["_sources"], ["Uno", "Due"])
        self.assertEqual(got[0]["_meta"]["seeders"], 18)

    def test_one_source_down_is_not_fatal(self):
        def fake(addon, path):
            if addon.name == "Due":
                raise OSError("down")
            return [dict(stream(h(1), "A.S01E01.mkv"), _source=addon.name)]
        with mock.patch.object(config, "ADDONS", [addon("Uno"), addon("Due", per_min=5)]), \
                mock.patch.object(upstream, "_addon_streams", fake):
            got, _ = upstream.streams("series/tt1:1:2")
        self.assertEqual(len(got), 1)


class Budget(unittest.TestCase):
    def test_budget_and_cooldown(self):
        upstream._hits.clear(); upstream._cooldown.clear()
        self.assertTrue(all(upstream._take_budget("X", 3) for _ in range(3)))
        self.assertFalse(upstream._take_budget("X", 3))
        self.assertTrue(upstream._take_budget("Y", 0))
        upstream._cooldown["Y"] = 1e12
        self.assertFalse(upstream._take_budget("Y", 0))


class SeedHint(unittest.TestCase):
    def test_hint_from_description_used_when_trackers_silent(self):
        s = stream(h(9), "A.S01E01.mkv")
        s["description"] += "\n\U0001F517 Fonte \U0001F465 7"
        st = releases.parse_stream(s)
        self.assertEqual(st["seeders_hint"], 7)
        store.scrape.clear()
        r = releases.episode_releases([s], "A", 1, 1)
        with mock.patch.object(health, "_one", lambda t, hs: {}), mock.patch.object(config, "UNKNOWN_SEEDERS", "drop"):
            out = health.apply(r)
        self.assertEqual(out[0]["seeders"], 7)



class IconFormat(unittest.TestCase):
    def test_parse(self):
        s = {"name": "Addon 4k", "infoHash": h(7), "fileIdx": 3, "video_size": 4756000000,
             "title": "\U0001F4C1 The.Studio.2025.S01E07-08.2160p.ITA-ENG-G66\n"
                      "\U0001F4C4 The.Studio.S01E07.Casting.2160p-G66.mkv\n"
                      "\U0001F4E6 4.43 GB \U0001F464 2\n\U0001F50D 1337x\n\U0001F50A \U0001F1EC\U0001F1E7 / \U0001F1EE\U0001F1F9"}
        st = releases.parse_stream(s)
        self.assertEqual(st["file"], "The.Studio.S01E07.Casting.2160p-G66.mkv")
        self.assertEqual(st["idx"], 3)
        self.assertEqual(st["size"], 4756000000)
        self.assertEqual(st["seeders_hint"], 2)
        self.assertTrue(st["audio"])
        with mock.patch.object(config, "ADDONS", [addon("Uno"), addon("Due", audio_flags=False)]):
            s["_source"] = "Due"            # solo da qui: la bandiera può indicare i soli sottotitoli
            self.assertFalse(releases.parse_stream(s)["audio"])
            s["_sources"] = ["Uno", "Due"]
            self.assertTrue(releases.parse_stream(s)["audio"])
        del s["video_size"]
        self.assertGreater(releases.parse_stream(s)["size"], 4 * 10 ** 9)

    def test_plain_format(self):
        """Un addon senza icone né nome file: nome dalla prima riga, dimensione dal testo."""
        st = releases.parse_stream({"infoHash": h(8), "title": "\U0001F3AC Film.2024.1080p.WEB-DL\nSeed: 12 | 2.5 GB"})
        self.assertEqual(st["file"], "Film.2024.1080p.WEB-DL")
        self.assertEqual(st["size"], int(2.5 * (1 << 30)))


class AddonSettings(unittest.TestCase):
    def test_numbered_variables(self):
        got = config.read_addons({
            "ADDON_10_URL": "https://b.example/conf/manifest.json", "ADDON_10_MAX_PER_MIN": "5", "ADDON_10_RSS": "0",
            "ADDON_10_SEASON_EPS": "2", "ADDON_10_AUDIO_FLAGS": "0", "ADDON_10_NAME": "Due",
            "ADDON_2_URL": "stremio://a.example/manifest.json", "ADDON_3_URL": "", "ADDON_X_URL": "https://no.example"})
        self.assertEqual(got, [config.Addon("a.example", "https://a.example", 0, 0, True, True),
                               config.Addon("Due", "https://b.example/conf", 5, 2, False, False)])

    def test_same_name_stays_distinct(self):
        got = config.read_addons({"ADDON_1_URL": "https://a.example/x", "ADDON_2_URL": "https://a.example/y"})
        self.assertEqual([a.name for a in got], ["a.example", "a.example (2)"])

    def test_no_addon_is_an_error_not_an_empty_answer(self):
        with mock.patch.object(config, "ADDONS", []), self.assertRaises(RuntimeError):
            upstream.streams("movie/tt404")

    def test_season_limit_skips_the_addon(self):
        asked = []

        def fake(path, skip=()):
            asked.append((path, sorted(skip)))
            return [], False
        with mock.patch.object(config, "ADDONS", [addon("Uno"), addon("Due", season_eps=2)]), \
                mock.patch.object(upstream, "streams", fake):
            search._season("tt1", "A", 1, 3, "tt1", None, {})
        self.assertEqual(sorted(asked), [("series/tt1:1:1", []), ("series/tt1:1:2", []), ("series/tt1:1:3", ["Due"])])


class AudioLanguage(unittest.TestCase):
    def title(self, name, lang, flag):
        with mock.patch.object(config, "AUDIO_LANG", lang):
            st = releases.parse_stream({"infoHash": h(5), "description": "\U0001F4C4 %s\n%s" % (name, flag)})
            return releases.make_title(st, "movie", "Film", year="2024")

    def test_labels(self):
        de, fr = "\U0001F1E9\U0001F1EA", "\U0001F1EB\U0001F1F7"
        self.assertTrue(self.title("Film.2024.mkv", "de", de).endswith(" GERMAN"))
        self.assertEqual(self.title("Film.2024.VFF.mkv", "fr", fr), "Film.2024.VFF")
        self.assertEqual(self.title("Film.2024.mkv", "", de), "Film.2024")      # nessuna lingua: titolo intatto
        self.assertEqual(self.title("Film.2024.mkv", "it", de), "Film.2024")    # bandiera di un'altra lingua


if __name__ == "__main__":
    unittest.main()

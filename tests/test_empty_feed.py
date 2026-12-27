import unittest
from unittest import mock

from tests.helpers import addon, h, stream
from ponte import config, health, history, rss, search, upstream
from ponte.clients import radarr, sonarr

META = {"name": "Esempio", "year": "2020", "eps": {1: 10}}


class EmptyFeed(unittest.TestCase):
    """Se non manca nulla il test di Sonarr/Radarr deve comunque ricevere un risultato."""

    def setUp(self):
        self.asked = []

        def streams(path, skip=()):
            self.asked.append((path, sorted(skip)))
            return [stream(h(1), "Esempio.S01E01.1080p.mkv"), stream(h(2), "Esempio.S01E01.720p.mkv")], False
        for p in (mock.patch.multiple(sonarr, url="http://x", key="k"), mock.patch.multiple(radarr, url="http://x", key="k"),
                  mock.patch.multiple(config, RSS_SIMULATE=True, EMPTY_SAMPLE=True,
                                      ADDONS=[addon("Uno"), addon("Due", in_rss=False)]),
                  mock.patch.object(upstream, "streams", streams), mock.patch.object(upstream, "meta", lambda *a: META),
                  mock.patch.object(history, "apply", lambda rels, stats: rels),
                  mock.patch.object(health, "counts", lambda rels: {h(1): (5, 1), h(2): (0, 0)}),
                  mock.patch.object(rss, "feed", lambda kind, stats: [])):
            p.start()
            self.addCleanup(p.stop)

    def test_series_and_movies(self):
        for t, cat, path in (("tvsearch", 5000, "series/%s:1:1" % config.SAMPLE_SERIES_ID),
                             ("movie", 2000, "movie/" + config.SAMPLE_ID)):
            rels, _ = search.search(t, {"cat": str(cat)})
            self.assertEqual([r["hash"] for r in rels], [h(1)])       # senza seed: escluso come sempre
            self.assertIn(cat, rels[0]["cats"])
            self.assertEqual(self.asked[-1], (path, ["Due"]))         # rispetta ADDON_n_RSS

    def test_real_feed_is_not_touched(self):
        from ponte import releases
        real = releases.episode_releases([stream(h(1), "Vera.S02E03.mkv")], "Vera", 2, 3)
        with mock.patch.object(rss, "feed", lambda kind, stats: real):
            rels, _ = search.search("tvsearch", {})
        self.assertEqual(rels[0]["title"][:11], "Vera.S02E03")
        self.assertEqual(self.asked, [])

    def test_can_be_disabled(self):
        with mock.patch.object(config, "EMPTY_SAMPLE", False):
            self.assertEqual(search.search("tvsearch", {})[0], [])

    def test_addons_down_do_not_break_the_feed(self):
        def down(path, skip=()):
            raise RuntimeError("nessun addon ha risposto")
        with mock.patch.object(upstream, "streams", down):
            self.assertEqual(search.search("tvsearch", {})[0], [])
            with mock.patch.object(config, "RSS_SIMULATE", False), self.assertRaises(RuntimeError):
                search.search("tvsearch", {})       # qui è un vero test di connessione: l'errore si deve vedere


if __name__ == "__main__":
    unittest.main()

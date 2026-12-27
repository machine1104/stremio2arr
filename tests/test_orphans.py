import time
import unittest
from unittest import mock

from tests.helpers import h
from ponte import config, history, orphans, speedcheck, store, trimmer

T0 = 1_766_000_000


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def ev(kind, ts, ep, indexer="stremio2arr (Prowlarr)", i=1):
    return {"id": i, "eventType": kind, "date": iso(ts), "episodeId": 100 + ep, "seriesId": 5,
            "episode": {"seasonNumber": 1, "episodeNumber": ep, "hasFile": True}, "data": {"indexer": indexer}}


class Find(unittest.TestCase):
    def test_grab_after_import_is_an_orphan(self):
        recs = [ev("grabbed", T0, 7), ev("downloadFolderImported", T0 + 600, 7), ev("grabbed", T0 + 5000, 8)]
        got = orphans.find(recs, T0 + 5002)
        self.assertEqual([r["episodeId"] for r in got], [108])
        self.assertEqual(got[0]["indexer"], "stremio2arr (Prowlarr)")

    def test_normal_downloads_are_not(self):
        self.assertEqual(orphans.find([ev("grabbed", T0, 7)], T0), [])                 # never imported yet
        self.assertEqual(orphans.find([ev("grabbed", T0, 7), ev("downloadFolderImported", T0 + 9, 7)], T0), [])
        self.assertEqual(orphans.find([], T0), [])                                     # added by hand


class Handle(unittest.TestCase):
    """One orphan through the whole cycle with fake Sonarr and qBittorrent."""
    def setUp(self):
        for d in (store.files, store.trims, store.adopted, store.drops, orphans._hist, history._cache,
                  history._local, speedcheck._samples):
            d.clear()
        self.app_calls, self.q_calls, self.file_date, self.commands = [], [], 0, []
        orphans._asked.clear()
        orphans._restarted.clear()
        self.hash = h(5)
        self.now = time.time()
        self.t = {"hash": self.hash, "name": "Pack", "state": "downloading", "progress": 0.0, "size": 2 << 30,
                  "downloaded": 0, "added_on": int(self.now - 600), "save_path": "C:\\dl"}
        self.files = [{"index": 0, "name": "Pack/A.S01E07.mkv", "priority": 1, "progress": 1},
                      {"index": 1, "name": "Pack/A.S01E08.mkv", "priority": 1, "progress": 1}]
        self.hist = [ev("grabbed", self.now - 9000, 7), ev("downloadFolderImported", self.now - 8000, 7),
                     ev("grabbed", self.now - 600, 8, i=42)]
        store.files[self.hash] = {"kind": "series", "map": {"S01E07": "A.S01E07.mkv", "S01E08": "A.S01E08.mkv"}}
        store.trims[self.hash] = {"action": "trimmed", "added": 1, "ts": 1, "eps": ["S01E07"]}   # old download
        test = self

        class App:
            name, enabled = "Sonarr", True

            def __call__(self, path, method="GET", body=None, **k):
                if method != "GET":
                    test.app_calls.append((path, body))
                    return {}
                if path == "command":
                    return test.commands
                if path.startswith("queue"):
                    return {"records": []}
                if path.startswith("history"):
                    return {"records": test.hist if "downloadId=" in path else []}
                if path.startswith("episodefile/"):
                    return {"dateAdded": iso(test.file_date)}
                return {"episodeFileId": 9}

        class Off(App):
            name, enabled = "Radarr", False

        def qbit(path, data=None):
            if data is not None:
                test.q_calls.append((path, data))
                return ""
            if path.startswith("transfer"):
                return {"connection_status": "connected"}
            return test.files if path.startswith("torrents/files") else [test.t]
        app = App()
        for p in (mock.patch.object(trimmer, "sonarr", app), mock.patch.object(trimmer, "radarr", Off()),
                  mock.patch.object(history, "sonarr", app),
                  mock.patch.object(trimmer, "qbit", qbit), mock.patch.object(orphans, "qbit", qbit),
                  mock.patch.object(speedcheck, "qbit", qbit),
                  mock.patch.multiple(config, SPEED_CHECK=True, TRIMMER=True, TRIM_DRY_RUN=False)):
            p.start()
            self.addCleanup(p.stop)

    def test_trimmed_for_the_new_episode_then_imported_and_removed(self):
        trimmer.cycle()
        self.assertEqual(self.q_calls, [("torrents/filePrio", {"hash": self.hash, "id": "0", "priority": 0})])
        self.files[0]["priority"] = 0
        self.t.update(state="stoppedUP", progress=1.0)
        trimmer.cycle()
        path, body = self.app_calls[-1]
        self.assertEqual((path, body["name"], body["path"]),
                         ("command", "DownloadedEpisodesScan", "C:\\dl\\Pack\\A.S01E08.mkv"))
        n = len(self.q_calls)
        store.adopted[self.hash]["ts"] -= 60
        trimmer.cycle()                                   # not on disk yet: nothing is deleted
        self.assertEqual(len(self.q_calls), n)
        self.file_date = time.time()
        trimmer.cycle()
        self.assertEqual(self.q_calls[-1], ("torrents/delete", {"hashes": self.hash, "deleteFiles": "true"}))
        self.assertEqual(sum(1 for c in self.app_calls if c[0] == "command"), 1)

    def test_restart_once_and_only_when_idle(self):
        with mock.patch.object(config, "ARR_RESTART", True):
            self.commands = [{"status": "completed"}, {"status": "started"}]
            trimmer.cycle()
            self.assertEqual(self.app_calls, [])
            self.commands = [{"status": "completed"}]
            trimmer.cycle()
            trimmer.cycle()
        self.assertEqual(self.app_calls, [("system/restart", {})])

    def test_stuck_orphan_is_dropped_and_marked_failed(self):
        speedcheck._samples[self.hash] = ("data", self.now - 2000, 0, self.now - 2000, 0)
        trimmer.cycle()
        self.assertIn(("torrents/delete", {"hashes": self.hash, "deleteFiles": "true"}), self.q_calls)
        self.assertEqual(self.app_calls, [("history/failed/42", {})])
        self.assertEqual(store.drops[self.hash]["n"], 1)

    def test_added_by_hand_or_other_indexer_is_never_touched(self):
        speedcheck._samples[self.hash] = ("data", self.now - 2000, 0, self.now - 2000, 0)
        self.hist = []
        trimmer.cycle()
        self.hist = [ev("downloadFolderImported", self.now - 8000, 7), ev("grabbed", self.now - 600, 8, "1337x")]
        orphans._hist.clear()
        trimmer.cycle()
        self.assertEqual((self.q_calls, self.app_calls), ([], []))


if __name__ == "__main__":
    unittest.main()

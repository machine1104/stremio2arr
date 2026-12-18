import time
import unittest
from unittest import mock

from tests.helpers import h, stream
from easyjack import config, history, releases
from easyjack.clients import sonarr


def imported(hh, ep, file_id, current):
    return {"downloadId": hh.upper(), "data": {"fileId": str(file_id)},
            "episode": {"seasonNumber": 1, "episodeNumber": ep, "episodeFileId": current}}


def ago(days):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))


class History(unittest.TestCase):
    def setUp(self):
        history._cache.clear()
        history._local.clear()
        for p in (mock.patch.object(sonarr, "url", "http://x"), mock.patch.object(sonarr, "key", "k"),
                  mock.patch.multiple(config, EXCLUDE_FAILED_DAYS=7, EXCLUDE_PRESENT=True)):
            p.start()
            self.addCleanup(p.stop)

    def run_with(self, failed, present_recs, rels):
        def api(self_, path, **kw):
            return {"records": failed if "eventType=4" in path else present_recs}
        stats = {}
        with mock.patch.object(type(sonarr), "__call__", api):
            return [r["hash"] for r in history.apply(rels, stats)], stats

    def test_failed_hash_is_dropped_until_it_expires(self):
        rels = releases.episode_releases([stream(h(1), "A.S01E01.mkv"), stream(h(2), "B.S01E01.mkv")], "A", 1, 1)
        failed = [{"downloadId": h(1).upper(), "date": ago(1)}, {"downloadId": h(2).upper(), "date": ago(9)}]
        got, stats = self.run_with(failed, [], rels)
        self.assertEqual(got, [h(2)])
        self.assertEqual(stats["gia_falliti"], 1)

    def test_dropped_by_us_counts_at_once(self):
        rels = releases.episode_releases([stream(h(1), "A.S01E01.mkv")], "A", 1, 1)
        history.add_failed(h(1))
        self.assertEqual(self.run_with([], [], rels)[0], [])

    def test_same_file_on_disk_is_dropped_only_for_that_episode(self):
        recs = [imported(h(1), 1, 10, 10)]
        one = releases.episode_releases([stream(h(1), "A.S01E01.mkv")], "A", 1, 1)
        two = releases.episode_releases([stream(h(1), "A.S01E02.mkv", idx=1)], "A", 1, 2)
        self.assertEqual(self.run_with([], recs, one)[0], [])
        self.assertEqual(self.run_with([], recs, two)[0], [h(1)])

    def test_replaced_or_deleted_file_can_be_offered_again(self):
        one = releases.episode_releases([stream(h(1), "A.S01E01.mkv")], "A", 1, 1)
        self.assertEqual(self.run_with([], [imported(h(1), 1, 10, 11)], one)[0], [h(1)])
        history._cache.clear()
        self.assertEqual(self.run_with([], [imported(h(1), 1, 10, 0)], one)[0], [h(1)])

    def test_api_down_drops_nothing(self):
        one = releases.episode_releases([stream(h(1), "A.S01E01.mkv")], "A", 1, 1)
        with mock.patch.object(type(sonarr), "__call__", side_effect=OSError("down")):
            self.assertEqual(len(history.apply(one, {})), 1)


if __name__ == "__main__":
    unittest.main()

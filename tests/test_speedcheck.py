import time
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from easyjack import config, speedcheck, store

GB = 1 << 30
NOW = 1_000_000.0


def tor(state="downloading", progress=0.1, size=4 * GB, downloaded=0, added_min=20):
    return {"state": state, "progress": progress, "size": size, "downloaded": downloaded,
            "added_on": NOW - added_min * 60, "hash": "a" * 40, "name": "x"}


class Verdict(unittest.TestCase):
    def setUp(self):
        p = mock.patch.multiple(config, SPEED_META_MIN=5, SPEED_STALL_MIN=30, SPEED_GRACE_MIN=10, SPEED_MIN_KBS=500,
                                SPEED_MAX_ETA_H=3, SPEED_MAX_PROGRESS=0.5)
        p.start()
        self.addCleanup(p.stop)

    def test_no_metadata_counts_only_time_spent_trying(self):
        t = tor("metaDL", 0, 0, added_min=600)            # long in the queue: the clock starts now
        drop, _, s = speedcheck.verdict(t, None, NOW)
        self.assertEqual((drop, s), (False, ("meta", NOW)))
        self.assertFalse(speedcheck.verdict(t, s, NOW + 290)[0])
        drop, why, _ = speedcheck.verdict(t, s, NOW + 310)
        self.assertTrue(drop)
        self.assertIn("metadato", why)

    def test_slow_is_dropped_after_the_window(self):
        _, _, s = speedcheck.verdict(tor(downloaded=100), None, NOW)
        self.assertEqual(s, ("data", NOW, 100, NOW, 100))
        slow = tor(downloaded=100 + 50 * 1024 * 660)
        self.assertFalse(speedcheck.verdict(slow, s, NOW + 300)[0])
        drop, why, _ = speedcheck.verdict(slow, s, NOW + 660)
        self.assertTrue(drop)
        self.assertIn("troppo lento", why)

    def test_slow_but_small_is_kept(self):
        t = tor(size=300 * 1024 * 1024, downloaded=200 * 1024 * 660)
        self.assertFalse(speedcheck.verdict(t, ("data", NOW, 0, NOW, 0), NOW + 660)[0])

    def test_fast_start_then_slow_is_dropped(self):
        got = 2 * 1024 * 1024 * 660
        drop, _, s = speedcheck.verdict(tor(size=40 * GB, downloaded=got), ("data", NOW, 0, NOW, 0), NOW + 660)
        self.assertFalse(drop)
        self.assertEqual(s[1:3], (NOW + 660, got))
        t = tor(size=40 * GB, downloaded=got + 20 * 1024 * 660)
        self.assertTrue(speedcheck.verdict(t, s, NOW + 1320)[0])

    def test_stuck_at_any_point_is_dropped(self):
        s = ("data", NOW, 4 * GB, NOW, 4 * GB)
        t = tor("stalledDL", progress=0.95, downloaded=4 * GB + 1000)      # a trickle is not progress
        drop, _, s = speedcheck.verdict(t, s, NOW + 1200)
        self.assertFalse(drop)
        drop, why, _ = speedcheck.verdict(t, s, NOW + 1810)
        self.assertTrue(drop)
        self.assertIn("bloccato al 95%", why)

    def test_past_half_slow_is_kept(self):
        t = tor(progress=0.6, downloaded=50 * 1024 * 660)
        self.assertFalse(speedcheck.verdict(t, ("data", NOW, 0, NOW, 0), NOW + 660)[0])

    def test_queued_or_paused_resets(self):
        for st in ("queuedDL", "stoppedDL", "stalledUP"):
            self.assertEqual(speedcheck.verdict(tor(st), ("data", NOW, 0, NOW, 0), NOW + 9999), (False, None, None))


class SecondChance(unittest.TestCase):
    def test_old_drops_are_lifted_once(self):
        calls = []

        class App:
            name = "Sonarr"

            def __call__(self, path, method="GET", body=None, **k):
                calls.append((method, body))
                iso = lambda ts: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
                return {"records": [{"id": 1, "date": iso(NOW + 2)}, {"id": 2, "date": iso(NOW + 5000)}]}
        with mock.patch.dict(store.drops, {"a": {"app": "Sonarr", "ts": NOW, "n": 1},
                                           "b": {"app": "Sonarr", "ts": NOW + 5000, "n": 3}}, clear=True):
            self.assertEqual(speedcheck.second_chances(App(), NOW + 3 * 86400), 0)
            self.assertEqual(speedcheck.second_chances(App(), NOW + 8 * 86400), 1)
            self.assertIn(("DELETE", {"ids": [1]}), calls)
            self.assertEqual(speedcheck.second_chances(App(), NOW + 9 * 86400), 0)


if __name__ == "__main__":
    unittest.main()

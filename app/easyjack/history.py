"""Do not offer again what Sonarr/Radarr already tried or already have, recognised by info hash.

Sonarr compares releases by title, so the same torrent offered with another title (single episode, pack,
another source) looks new to it. Using its own history, a release is left out when:
- that torrent was marked as failed (by the speed check, Cleanuparr or by hand) in the last
  EXCLUDE_FAILED_DAYS days, whichever indexer it came from;
- the file on disk for that episode/movie is the one imported from that very torrent. Without this a file
  whose name scores lower than the release title ("ITA" missing) is 'upgraded' to itself forever.
If Sonarr/Radarr do not answer nothing is left out."""
import datetime
import threading
import time

from . import config
from .clients import radarr, sonarr
from .util import ep_key, log

TTL = 60
_lock = threading.Lock()
_cache = {}      # app name -> (expires, failed {hash: epoch}, present {(hash, key)})
_local = {}      # hash -> epoch: dropped by us just now, maybe not in the history yet


def _epoch(s):
    try:
        return datetime.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(
            tzinfo=datetime.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return 0


def parse(failed_recs, imported_recs):
    """Pure: history records -> (failed {hash: epoch}, present {(hash, 'S01E02' | 'movie')})."""
    failed, present = {}, set()
    for r in failed_recs:
        h = (r.get("downloadId") or "").lower()
        if h:
            failed[h] = max(failed.get(h, 0), _epoch(r.get("date")))
    for r in imported_recs:
        h, fid = (r.get("downloadId") or "").lower(), str((r.get("data") or {}).get("fileId") or "")
        e, m = r.get("episode"), r.get("movie")
        if not h or not fid:
            continue
        if e and str(e.get("episodeFileId") or "") == fid:
            present.add((h, ep_key(e["seasonNumber"], e["episodeNumber"])))
        elif m and str(m.get("movieFileId") or "") == fid:
            present.add((h, "movie"))
    return failed, present


def _state(app):
    with _lock:
        c = _cache.get(app.name)
        if c and c[0] > time.time():
            return c[1], c[2]
        inc = "includeEpisode=true" if app is sonarr else "includeMovie=true"
        url = "history?eventType=%d&pageSize=1000&sortKey=date&sortDirection=descending&" + inc
        try:
            failed, present = parse(app(url % 4, timeout=15)["records"], app(url % 3, timeout=15)["records"])
        except Exception as e:
            log("storico di %s non disponibile: %r" % (app.name, e))
            failed, present = (c[1], c[2]) if c else ({}, set())
        _cache[app.name] = (time.time() + TTL, failed, present)
        return failed, present


def add_failed(h):
    _local[h.lower()] = time.time()


def is_present(app, h, key):
    return config.EXCLUDE_PRESENT and app.enabled and (h.lower(), key) in _state(app)[1]


def apply(releases, stats):
    out = []
    for r in releases:
        app = radarr if r["kind"] == "movie" else sonarr
        failed, present = _state(app) if app.enabled else ({}, set())
        h = r["hash"]
        when = max(failed.get(h, 0), _local.get(h, 0))
        if config.EXCLUDE_FAILED_DAYS and when > time.time() - config.EXCLUDE_FAILED_DAYS * 86400:
            stats["gia_falliti"] = stats.get("gia_falliti", 0) + 1
            continue
        keys = list(r.get("files") or ())
        if config.EXCLUDE_PRESENT and keys and all((h, k) in present for k in keys):
            stats["gia_su_disco"] = stats.get("gia_su_disco", 0) + 1
            continue
        out.append(r)
    return out

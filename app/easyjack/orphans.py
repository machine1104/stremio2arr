"""Orphans: downloads that Sonarr/Radarr started and then lost sight of.

Once a torrent has been imported, Sonarr considers its hash done: if it grabs the same torrent again
(another episode of the same pack, for instance) the new download never shows up in its queue, is never
imported and never fails. We recognise it from the history (a grab newer than the last import, nothing in
the queue), hand its records to the trimmer and the speed check, and ask for the import when it is done.
The state lives in Sonarr's memory: with ARR_RESTART=1 we restart it when it is idle, after which the
download is back in its queue and everything goes the normal way; asking for the import is the fallback.
Torrents added by hand have no grab in the history and are never touched."""
import time

from . import config, history, store
from .clients import qbit
from .util import ep_key, event, log

GRACE = 90          # seconds given to the queue to show a new download
RESTART_EVERY = 600  # at most one restart per app in this time
_restarted = {}      # app -> epoch of the last restart
_asked = set()       # (app, hash, added_on) already restarted for: once is enough
_hist = {}           # (app, hash) -> (expires, records)


def find(records, added_on):
    """Pure: history records of one hash -> records of the lost grab, or []."""
    grabs = [r for r in records if r.get("eventType") == "grabbed"]
    imports = [history.epoch(r["date"]) for r in records if r.get("eventType") == "downloadFolderImported"]
    if not grabs or not imports:
        return []
    last = max(history.epoch(r["date"]) for r in grabs)
    if last < max(imports) or last < (added_on or 0) - 300:
        return []
    out, seen = [], set()
    for r in sorted(grabs, key=lambda r: r["date"], reverse=True):
        key = r.get("episodeId") or r.get("movieId")
        if history.epoch(r["date"]) >= (added_on or 0) - 300 and key not in seen:
            seen.add(key)
            out.append(dict(r, indexer=(r.get("data") or {}).get("indexer") or "",
                            episodeHasFile=bool((r.get("episode") or {}).get("hasFile"))))
    return out


def records(app, t):
    if time.time() - (t.get("added_on") or 0) < GRACE:
        return []
    k = (app.name, t["hash"].lower())
    c = _hist.get(k)
    if not c or c[0] < time.time():
        inc = "includeMovie=true" if app.name == "Radarr" else "includeEpisode=true"
        d = app("history?pageSize=500&sortKey=date&sortDirection=descending&downloadId=%s&%s" % (t["hash"].upper(), inc))
        c = _hist[k] = (time.time() + 60, d["records"])
    return find(c[1], t.get("added_on"))


def restart(app, t):
    """Restart Sonarr/Radarr so that they see this download again. True when it was asked."""
    k, now = (app.name, t["hash"].lower(), t.get("added_on")), time.time()
    if not config.ARR_RESTART or config.TRIM_DRY_RUN or k in _asked or now - _restarted.get(app.name, 0) < RESTART_EVERY:
        return False
    if any(c.get("status") in ("queued", "started") for c in app("command")):
        return False                                   # searching, importing...: try again at the next cycle
    _asked.add(k)
    _restarted[app.name] = now
    log("orfano [%s] %s non lo mostra in coda: lo riavvio" % (t["name"], app.name))
    app("system/restart", "POST", {})
    event("riavvio " + app.name, what=t["name"])
    return True


def _key(r):
    e = r.get("episode")
    return ep_key(e["seasonNumber"], e["episodeNumber"]) if e else "movie"


def _delete(t):
    if not config.TRIM_DRY_RUN:
        qbit("torrents/delete", {"hashes": t["hash"], "deleteFiles": "true"})


def _file_date(app, r):
    """When the file now on disk for this episode/movie was added (0 = no file)."""
    if app.name == "Radarr":
        f = (app("movie/%d" % r["movieId"]) or {}).get("movieFile")
    else:
        fid = (app("episode/%d" % r["episodeId"]) or {}).get("episodeFileId")
        f = app("episodefile/%d" % fid) if fid else None
    return history.epoch((f or {}).get("dateAdded"))


def redundant(app, t, recs):
    """The lost download is for files already on disk from this same torrent: just remove it."""
    if not all(history.is_present(app, t["hash"], _key(r)) for r in recs):
        return False
    log("orfano [%s] stesso file gia su disco: rimosso" % t["name"])
    _delete(t)
    event("doppione rimosso", what=t["name"])
    return True


def adopt(app, t, recs, is_video):
    """Finished: ask for the import of every wanted file, then remove the torrent once it is on disk."""
    h, now = t["hash"].lower(), time.time()
    if (t.get("progress") or 0) < 1 or not t["state"].lower().startswith(("stopped", "paused")):
        return
    st = store.adopted.get(h)
    if not st or st.get("added") != t.get("added_on"):
        files = [f["name"] for f in qbit("torrents/files?hash=" + h)
                 if f.get("priority") and (f.get("progress") or 0) >= 1 and is_video(f["name"])]
        if not files or config.TRIM_DRY_RUN:
            return
        sep = "\\" if "\\" in t["save_path"] else "/"
        name = "DownloadedMoviesScan" if app.name == "Radarr" else "DownloadedEpisodesScan"
        for f in files:
            app("command", "POST", {"name": name, "path": t["save_path"].rstrip("\\/") + sep + f.replace("/", sep),
                                    "downloadClientId": t["hash"].upper(), "importMode": "Move"})
        log("orfano [%s] completato: chiesto a %s l'import di %d file" % (t["name"], app.name, len(files)))
        with store._lock:
            store.adopted[h] = {"ts": now, "added": t.get("added_on"), "name": t["name"]}
        store.touch()
        return
    if st.get("done") or now - st["ts"] < 20:
        return
    if all(_file_date(app, r) >= st["ts"] - 5 for r in recs):
        log("orfano [%s] importato: torrent rimosso" % t["name"])
        _delete(t)
        st["done"] = "importato"
        event("import recuperato", what=t["name"])
    elif now - st["ts"] > 1800:
        log("orfano [%s] non importato da %s: lasciato in qBittorrent" % (t["name"], app.name))
        st["done"] = "non importato"
        event("import rifiutato", what=t["name"])
    store.touch()


def forget_missing(live):
    for k in [k for k in _hist if k[1] not in live]:
        _hist.pop(k, None)

"""Trimmer: per i torrent presi da questo indexer fa scaricare a qBittorrent solo i file chiesti da Sonarr/Radarr,
come Stremio, che riproduce un file di un pack senza scaricare il resto.

Per ogni torrent restituito si ricorda quale file contiene quale episodio (lo dice l'addon). Quando
Sonarr/Radarr aggiungono quel torrent a qBittorrent, gli altri file video vengono impostati su "Non scaricare".
Per una release con più episodi (ricerca di stagione) si tengono solo quelli che servono ancora a Sonarr (mancanti
o migliori del file su disco); quando sono importati, le voci dei file saltati vengono tolte dalla coda,
altrimenti il download li aspetterebbe per sempre. I torrent degli altri indexer non vengono mai ridotti."""
import re
import time

from . import config, history, orphans, speedcheck, store
from .clients import qbit, radarr, sonarr
from .util import basename, ep_key, event, log

VIDEO = re.compile(r"\.(mkv|mp4|avi|m4v|ts|wmv|mov)$", re.I)
SIDE = re.compile(r"\.(srt|ass|ssa|sub|idx|sup|vtt)$", re.I)
SAMPLE = re.compile(r"(^|[\\/._ -])sample([\\/._ -]|$)", re.I)


def _stem(name):
    return re.sub(r"\.[^.]+$", "", basename(name).lower())


def decide(files, keep_names, mapped_names, multi):
    """Decisione. files: elenco dei file di qBittorrent; keep_names / mapped_names: nomi file in minuscolo.
    -> (da tenere, da saltare), indici dei file; vuoti se non corrisponde nulla (non toccare)."""
    keep, skip, kept_stems = [], [], []
    for i, f in enumerate(files):
        idx, name = f.get("index", i), f["name"]
        bn = basename(name).lower()
        if not VIDEO.search(bn):
            continue
        if bn in keep_names and not SAMPLE.search(name):
            keep.append(idx)
            kept_stems.append(_stem(name))
        elif multi and bn not in mapped_names and not SAMPLE.search(name):
            keep.append(idx)            # file sconosciuto in un pack: per sicurezza si tiene
            kept_stems.append(_stem(name))
        else:
            skip.append(idx)
    if not any(basename(files[i]["name"]).lower() in keep_names for i in range(len(files))):
        return [], []
    for i, f in enumerate(files):
        idx = f.get("index", i)
        if SIDE.search(f["name"]):
            st = _stem(f["name"])
            (keep if any(st.startswith(k) or k.startswith(st) for k in kept_stems) else skip).append(idx)
    return keep, skip


def _needed(rec, files_by_ep):
    """A Sonarr serve questo episodio di una release con più episodi?"""
    if not rec.get("episodeHasFile"):
        return True, "mancante"
    cur = files_by_ep.get(rec["episodeId"])
    if not cur:
        return True, "file non trovato"
    if (rec.get("customFormatScore") or 0) > (cur.get("customFormatScore") or 0):
        return True, "upgrade punteggio"
    res = lambda q: ((q or {}).get("quality") or {}).get("resolution") or 0
    if res(rec.get("quality")) > res(cur.get("quality")):
        return True, "upgrade risoluzione"
    return False, "gia presente"


def _wanted_episodes(recs):
    by_key = {}
    for r in recs:
        e = r.get("episode") or {}
        if e.get("seasonNumber") is not None and e.get("episodeNumber") is not None:
            by_key[ep_key(e["seasonNumber"], e["episodeNumber"])] = r
    if len(by_key) <= 1:
        return set(by_key), False, {}
    sid = recs[0]["seriesId"]
    ep_files = {f["id"]: f for f in sonarr("episodefile?seriesId=%d" % sid)}
    files_by_ep = {e["id"]: ep_files[e["episodeFileId"]] for e in sonarr("episode?seriesId=%d" % sid)
                   if e.get("episodeFileId") in ep_files}
    want, why = set(), {}
    for k, r in by_key.items():
        if history.is_present(sonarr, r.get("downloadId") or "", k):
            ok, reason = False, "stesso file gia su disco"
        else:
            ok, reason = _needed(r, files_by_ep)
        why[k] = reason
        if ok:
            want.add(k)
    return want, True, why


def _save(h, name, action, **extra):
    d = dict(action=action, name=name, ts=time.time(), **extra)
    with store._lock:
        store.trims[h] = d
    store.touch()
    return d


def _trim(app, t, recs, info, again=False):
    h, name = t["hash"].lower(), t["name"]

    def _record(h, name, action, **extra):
        return _save(h, name, action, added=t.get("added_on"), eps=_episodes(recs), **extra)
    if not again and t["progress"] > config.TRIM_MAX_PROGRESS:
        return _record(h, name, "troppo avanti")
    files = qbit("torrents/files?hash=" + h)
    if sum(1 for f in files if VIDEO.search(f["name"])) < 2:
        return _record(h, name, "file singolo")
    if app is sonarr:
        want, multi, why = _wanted_episodes(recs)
    else:
        want, multi, why = {"movie"}, False, {}
    fmap = info.get("map") or {}
    keep_names = {fmap[k].lower() for k in want if k in fmap}
    if not want:
        return _record(h, name, "nessun episodio necessario")
    if not keep_names:
        return _record(h, name, "file non noto", want=sorted(want))
    keep, skip = decide(files, keep_names, {v.lower() for v in fmap.values()}, multi)
    if not keep:
        return _record(h, name, "nessun file corrispondente", want=sorted(want))
    if not skip:
        return _record(h, name, "tutti necessari", multi=multi)
    log("trimmer [%s] scarico %d file, salto %d%s%s" % (
        name, len(keep), len(skip), " | episodi: " + ", ".join("%s=%s" % kv for kv in sorted(why.items())) if why else "",
        " | DRY_RUN" if config.TRIM_DRY_RUN else ""))
    if not config.TRIM_DRY_RUN:
        if again:
            qbit("torrents/filePrio", {"hash": h, "id": "|".join(map(str, keep)), "priority": 1})
        qbit("torrents/filePrio", {"hash": h, "id": "|".join(map(str, skip)), "priority": 0})
    event("trimmer", what=name, kept=len(keep), skipped=len(skip), multi=multi)
    return _record(h, name, "trimmed", multi=multi, want=sorted(want), skipped=len(skip))


def _cleanup(app, t, recs, st):
    """Release con più episodi finita e importata: toglie dalla coda le voci rimaste."""
    if t["progress"] < 1 or not t["state"].lower().startswith(("stopped", "paused")):
        return False
    hist = app("history?pageSize=500&eventType=3&downloadId=" + t["hash"].upper())
    imported = set()
    for r in (hist.get("records") if isinstance(hist, dict) else hist) or []:
        e = r.get("episode") or {}
        if e:
            imported.add(ep_key(e["seasonNumber"], e["episodeNumber"]))
        elif r.get("episodeId"):
            imported.add(r["episodeId"])
    keys = {ep_key((r.get("episode") or {}).get("seasonNumber", 0), (r.get("episode") or {}).get("episodeNumber", 0))
            : r["episodeId"] for r in recs}
    want = set(st.get("want") or [])
    if not all(k in imported or keys.get(k) in imported for k in want):
        return False
    log("trimmer [%s] importato: rimuovo %d voci rimaste dalla coda di %s" % (t["name"], len(recs), app.name))
    if not config.TRIM_DRY_RUN:
        app("queue/bulk?removeFromClient=true&blocklist=false&skipRedownload=true", "DELETE",
            {"ids": [r["id"] for r in recs]})
    event("pulizia coda", what=t["name"], entries=len(recs))
    return True


def _episodes(recs):
    return sorted({ep_key(r["episode"]["seasonNumber"], r["episode"]["episodeNumber"])
                   for r in recs if r.get("episode")}) or ["movie"]


_next_chances = [0.0]


def _handle(app, t, recs, orphan, online):
    h = t["hash"].lower()
    ours = any(n in (recs[0].get("indexer") or "").lower() for n in config.INDEXER_NAMES)
    if not recs[0].get("indexer") or not (ours or config.SPEED_ALL_INDEXERS):
        return
    if orphan and (orphans.redundant(app, t, recs) or orphans.restart(app, t)):
        return
    if config.SPEED_CHECK and online and speedcheck.check(app, t, recs, orphan=orphan):
        return
    if ours and config.TRIMMER and h in store.files:
        st = store.trims.get(h)
        # una decisione vale per un download: lo stesso torrent può tornare per un altro episodio
        if st and st.get("added") != t.get("added_on"):
            st = None
        more = st and st.get("action") == "trimmed" and not set(_episodes(recs)) <= set(st.get("eps") or _episodes(recs))
        if st is None or more:
            if t["state"] not in ("metaDL", "forcedMetaDL") and t.get("size"):
                _trim(app, t, recs, store.files[h], again=bool(more))
        elif config.TRIM_CLEANUP and not orphan and st.get("action") == "trimmed" and st.get("multi") \
                and not st.get("cleaned") and _cleanup(app, t, recs, st):
            st["cleaned"] = time.time()
            store.touch()
    if orphan:
        orphans.adopt(app, t, recs, lambda n: VIDEO.search(n) and not SAMPLE.search(n))


def cycle():
    live = set()
    online = speedcheck.online()
    if not online:
        speedcheck.reset()
    for app, cat, inc in ((sonarr, config.SONARR_CATEGORY, "includeEpisode=true"),
                          (radarr, config.RADARR_CATEGORY, "includeMovie=true")):
        if not app.enabled or not cat:
            continue
        if time.time() > _next_chances[0]:
            speedcheck.second_chances(app)
        torrents = qbit("torrents/info?category=" + cat)
        live.update(t["hash"].lower() for t in torrents)
        if not torrents:
            continue
        by_hash = {}
        for r in app("queue?pageSize=1000&" + inc)["records"]:
            if r.get("downloadId"):
                by_hash.setdefault(r["downloadId"].lower(), []).append(r)
        for t in torrents:
            try:
                recs, orphan = by_hash.get(t["hash"].lower()), False
                if not recs:
                    recs, orphan = orphans.records(app, t), True
                if recs:
                    _handle(app, t, recs, orphan, online)
            except Exception as e:
                log("download [%s] errore: %r" % (t["name"], e))
    if time.time() > _next_chances[0]:
        _next_chances[0] = time.time() + 3600
    speedcheck.forget_missing(live)
    orphans.forget_missing(live)


def loop():
    log("trimmer=%s controllo velocita=%s (metadati %g min, prova %g min, min %g KB/s, max %g h, blocco %g min, tutti gli indexer=%s) | qBittorrent=%s"
        " | categorie %s/%s | ogni %ds%s" % (
        config.TRIMMER, config.SPEED_CHECK, config.SPEED_META_MIN, config.SPEED_GRACE_MIN, config.SPEED_MIN_KBS,
        config.SPEED_MAX_ETA_H, config.SPEED_STALL_MIN, config.SPEED_ALL_INDEXERS, config.QBIT_URL, config.SONARR_CATEGORY, config.RADARR_CATEGORY, config.TRIM_INTERVAL,
        " | DRY_RUN" if config.TRIM_DRY_RUN else ""))
    while True:
        try:
            cycle()
        except Exception as e:
            log("trimmer: ciclo fallito", repr(e))
        time.sleep(config.TRIM_INTERVAL)

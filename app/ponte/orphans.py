"""Orfani: download avviati da Sonarr/Radarr e poi persi di vista.

Dopo aver importato un torrent, Sonarr considera chiuso quell'hash: se prende di nuovo lo stesso torrent (per
esempio un altro episodio dello stesso pack) il nuovo download non compare in coda, non viene importato e non
fallisce mai. Si riconosce dallo storico (una presa più recente dell'ultimo import, niente in coda): le sue righe
passano al trimmer e al controllo di velocità, e a fine download si chiede l'import.
Lo stato sta nella memoria di Sonarr: con ARR_RESTART=1 viene riavviato quando è inattivo, dopo di che il
download torna in coda e tutto procede normalmente; chiedere l'import è il piano di riserva.
I torrent aggiunti a mano non hanno una presa nello storico e non vengono mai toccati."""
import time

from . import config, history, store
from .clients import qbit
from .util import ep_key, event, log

GRACE = 90          # secondi concessi alla coda per mostrare un nuovo download
RESTART_EVERY = 600  # al massimo un riavvio per app in questo tempo
_restarted = {}      # app -> ora dell'ultimo riavvio
_asked = set()       # (app, hash, added_on) per cui si è già riavviato: basta una volta
_hist = {}           # (app, hash) -> (scadenza, righe)


def find(records, added_on):
    """Righe dello storico di un hash -> righe della presa persa, o []."""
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
    """Riavvia Sonarr/Radarr perché rivedano questo download. True se il riavvio è stato chiesto."""
    k, now = (app.name, t["hash"].lower(), t.get("added_on")), time.time()
    if not config.ARR_RESTART or config.TRIM_DRY_RUN or k in _asked or now - _restarted.get(app.name, 0) < RESTART_EVERY:
        return False
    if any(c.get("status") in ("queued", "started") for c in app("command")):
        return False                                   # ricerca o import in corso: si riprova al prossimo giro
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
    """Quando è stato aggiunto il file ora su disco per questo episodio o film (0 = nessun file)."""
    if app.name == "Radarr":
        f = (app("movie/%d" % r["movieId"]) or {}).get("movieFile")
    else:
        fid = (app("episode/%d" % r["episodeId"]) or {}).get("episodeFileId")
        f = app("episodefile/%d" % fid) if fid else None
    return history.epoch((f or {}).get("dateAdded"))


def redundant(app, t, recs):
    """Il download perso riguarda file già su disco presi da questo stesso torrent: basta toglierlo."""
    if not all(history.is_present(app, t["hash"], _key(r)) for r in recs):
        return False
    log("orfano [%s] stesso file gia su disco: rimosso" % t["name"])
    _delete(t)
    event("doppione rimosso", what=t["name"])
    return True


def adopt(app, t, recs, is_video):
    """Finito: chiede l'import di ogni file voluto, poi toglie il torrent quando il file è su disco."""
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

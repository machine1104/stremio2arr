"""Controllo di velocità, come farebbe una persona: se un torrent non parte, si trascina o si blocca lo scarta e
lascia che Sonarr/Radarr scelgano un'altra release.

Regole (tutte configurabili):
- nessun metadato (elenco dei file) dopo SPEED_META_MIN minuti di tentativi                    -> scartato;
- nessun progresso reale per SPEED_STALL_MIN minuti, a qualsiasi punto del download            -> scartato;
- in una prova di SPEED_GRACE_MIN minuti, velocità media sotto SPEED_MIN_KBS con più di SPEED_MAX_ETA_H ore
  rimaste (solo prima di SPEED_MAX_PROGRESS)                                                   -> scartato.
Conta solo il tempo passato davvero a provare: non in coda, in pausa o senza connessione.
Scartato = dati rimossi e release in blocklist, quindi parte subito una nuova ricerca. Dopo EXCLUDE_FAILED_DAYS
la voce viene tolta dalla blocklist (al massimo MAX_RETRIES volte): la versione migliore potrebbe essere tornata viva."""
import time

from . import config, history, store
from .clients import qbit
from .util import event, log

_samples = {}     # hash -> ("meta", da quando) o ("data", inizio prova, byte allora, ultimo progresso, byte allora)
MIN_STEP = 1 << 20        # meno di 1 MB non è un progresso
MAX_RETRIES = 2

ACTIVE = ("downloading", "stalleddl", "metadl", "forceddl", "forcedmetadl")


def verdict(t, sample, now):
    """Decisione -> (scartare: bool, motivo, nuovo campione)."""
    state = (t.get("state") or "").lower()
    if state not in ACTIVE:
        return False, None, None                       # in coda, in pausa, in verifica, finito
    if state in ("metadl", "forcedmetadl") or not t.get("size"):
        if not sample or sample[0] != "meta":
            sample = ("meta", now)
        if now - sample[1] > config.SPEED_META_MIN * 60:
            return True, "nessun metadato dopo %g min" % config.SPEED_META_MIN, None
        return False, None, sample
    got, progress = t.get("downloaded") or 0, t.get("progress") or 0
    if not sample or sample[0] != "data":
        return False, None, ("data", now, got, now, got)
    _, start, start_b, moved, moved_b = sample
    if got - moved_b >= MIN_STEP:
        moved, moved_b = now, got
    if now - moved >= config.SPEED_STALL_MIN * 60:
        return True, "bloccato al %d%% da %d min" % (progress * 100, (now - moved) // 60), None
    sample = ("data", start, start_b, moved, moved_b)
    elapsed = now - start
    if elapsed < config.SPEED_GRACE_MIN * 60:
        return False, None, sample
    speed = max(0, got - start_b) / elapsed
    left = (t.get("size") or 0) * (1 - progress)
    eta = left / speed if speed > 0 else float("inf")
    if progress < config.SPEED_MAX_PROGRESS and speed < config.SPEED_MIN_KBS * 1024 \
            and eta > config.SPEED_MAX_ETA_H * 3600:
        return True, "troppo lento: %.0f KB/s in %d min, tempo stimato %s" % (
            speed / 1024, elapsed // 60, ("%.1f h" % (eta / 3600)) if eta != float("inf") else "infinito"), None
    return False, None, ("data", now, got, moved, moved_b)      # superata: parte una nuova prova


def online():
    """False quando è qBittorrent a non avere connessione: allora la colpa non è del torrent."""
    info = qbit("transfer/info")
    return info.get("connection_status") != "disconnected"


def check(app, t, recs, now=None, orphan=False):
    """recs: righe della coda o, per un orfano (vedi orphans.py), quelle dello storico."""
    now = now or time.time()
    h = t["hash"].lower()
    drop, reason, sample = verdict(t, _samples.get(h), now)
    if sample is None:
        _samples.pop(h, None)
    else:
        _samples[h] = sample
    if not drop:
        return False
    log("controllo velocita [%s] scartato (%s): blocklist e nuova ricerca in %s%s"
        % (t["name"], reason, app.name, " | DRY_RUN" if config.TRIM_DRY_RUN else ""))
    if not config.TRIM_DRY_RUN:
        if orphan:
            qbit("torrents/delete", {"hashes": t["hash"], "deleteFiles": "true"})
            app("history/failed/%d" % recs[0]["id"], "POST", {})
        else:
            app("queue/bulk?removeFromClient=true&blocklist=true&skipRedownload=false", "DELETE",
                {"ids": [r["id"] for r in recs]})
        history.add_failed(h)
        with store._lock:
            n = (store.drops.get(h) or {}).get("n", 0) + 1
            store.drops[h] = {"app": app.name, "ts": now, "n": n}
    with store._lock:
        store.trims[h] = {"action": "scartato: " + reason, "name": t["name"], "ts": now, "added": t.get("added_on")}
    store.touch()
    event("torrent scartato", what=t["name"], reason=reason)
    return True


def second_chances(app, now=None):
    """Toglie dalla blocklist le voci create dai nostri scarti dopo EXCLUDE_FAILED_DAYS giorni."""
    now = now or time.time()
    if not config.EXCLUDE_FAILED_DAYS or config.TRIM_DRY_RUN:
        return 0
    with store._lock:
        due = [d for d in store.drops.values() if d["app"] == app.name and not d.get("lifted")
               and d["n"] <= MAX_RETRIES and now - d["ts"] > config.EXCLUDE_FAILED_DAYS * 86400]
    if not due:
        return 0
    recs = app("blocklist?page=1&pageSize=1000&sortKey=date&sortDirection=descending")["records"]
    ids = [b["id"] for b in recs if any(abs(history.epoch(b.get("date")) - d["ts"]) < 60 for d in due)]
    if ids:
        app("blocklist/bulk", "DELETE", {"ids": ids})
        log("%s: %d release scartate da oltre %g giorni possono essere riprovate"
            % (app.name, len(ids), config.EXCLUDE_FAILED_DAYS))
    with store._lock:
        for d in due:
            d["lifted"] = now
    store.touch()
    return len(ids)


def reset():
    _samples.clear()


def forget_missing(live_hashes):
    for h in [h for h in _samples if h not in live_hashes]:
        _samples.pop(h, None)

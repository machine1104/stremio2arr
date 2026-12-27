"""Stato persistente (un file JSON): quando un torrent è stato visto la prima volta, quale suo file contiene
quale episodio o film (serve al trimmer), risposte dei tracker e decisioni prese."""
import json
import os
import threading
import time

from . import config
from .util import log

_lock = threading.RLock()
_dirty = [False]
first_seen = {}   # hash -> epoch
files = {}        # hash -> {"kind": "series"|"movie", "map": {"S01E07"|"movie": filename}, "ts": epoch}
scrape = {}       # hash -> [scadenza, seeders|None, leechers|None]
trims = {}        # hash -> decisione del trimmer
drops = {}        # hash -> {"app", "ts", "n": volte in cui è stato scartato, "lifted"}
adopted = {}      # hash -> import chiesto per un download perso di vista da Sonarr/Radarr


def load():
    try:
        with open(config.STATE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        log("stato illeggibile, riparto da zero:", repr(e))
        return
    with _lock:
        first_seen.update(d.get("first_seen", {}))
        files.update(d.get("files", {}))
        scrape.update(d.get("scrape", {}))
        trims.update(d.get("trims", {}))
        adopted.update(d.get("adopted", {}))
        drops.update(d.get("drops") or {
            h: {"app": "Radarr" if (files.get(h) or {}).get("kind") == "movie" else "Sonarr", "ts": v["ts"], "n": 1}
            for h, v in trims.items() if v.get("action", "").startswith("scartato")})
    log("stato caricato: %d torrent noti, %d mappe file, %d conteggi tracker"
        % (len(first_seen), len(files), len(scrape)))


def touch():
    _dirty[0] = True


def save(force=False):
    if not (_dirty[0] or force):
        return
    now = time.time()
    with _lock:
        for h in [h for h, v in files.items() if now - v.get("ts", 0) > 60 * 86400]:
            files.pop(h, None)
        for h in [h for h, v in scrape.items() if v[0] < now]:
            scrape.pop(h, None)
        for h in [h for h, v in trims.items() if now - v.get("ts", 0) > 30 * 86400]:
            trims.pop(h, None)
        for h in [h for h, v in first_seen.items() if now - v > 180 * 86400]:
            first_seen.pop(h, None)
        for h in [h for h, v in drops.items() if now - v.get("ts", 0) > 180 * 86400]:
            drops.pop(h, None)
        for h in [h for h, v in adopted.items() if now - v.get("ts", 0) > 30 * 86400]:
            adopted.pop(h, None)
        data = {"first_seen": first_seen, "files": files, "scrape": scrape, "trims": trims, "drops": drops,
                "adopted": adopted}
        _dirty[0] = False
        try:
            os.makedirs(os.path.dirname(config.STATE_FILE) or ".", exist_ok=True)
            tmp = config.STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, config.STATE_FILE)
        except Exception as e:
            _dirty[0] = True
            log("stato non salvato:", repr(e))


def remember_files(h, kind, mapping):
    """mapping: {"S01E07": "nome file.mkv"} o {"movie": "nome file.mkv"}."""
    if not mapping:
        return
    with _lock:
        cur = files.setdefault(h, {"kind": kind, "map": {}})
        cur["map"].update(mapping)
        cur["ts"] = time.time()
    touch()


def first_seen_at(h):
    with _lock:
        if h not in first_seen:
            first_seen[h] = time.time()
            touch()
        return first_seen[h]


def saver_loop(interval=15):
    while True:
        time.sleep(interval)
        save()

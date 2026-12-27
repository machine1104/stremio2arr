"""Richieste agli addon (protocollo degli addon Stremio) e a Cinemeta (titoli, anni, numero di episodi)."""
import collections
import json
import re
import urllib.error
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import urllib.parse
import urllib.request

from . import NAME, __version__, config
from .util import TTLCache, log

UA = "Mozilla/5.0 (compatible; %s/%s)" % (NAME, __version__)
_spacing = {}       # host -> lock: una richiesta alla volta, distanziate
_last = {}
streams_cache = TTLCache()
meta_cache = TTLCache()


def http_json(url):
    host = urllib.parse.urlparse(url).netloc
    lock = _spacing.setdefault(host, threading.Lock())
    with lock:  # non sovraccaricare i server
        wait = config.MIN_INTERVAL - (time.time() - _last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=config.UPSTREAM_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


class Skipped(Exception):
    """Addon non interrogato: richieste al minuto finite, o in pausa dopo un 429."""


_budget_lock = threading.Lock()
_hits = collections.defaultdict(collections.deque)   # addon -> orari delle ultime richieste
_cooldown = {}                                       # addon -> fino a quando non va interrogato


def _take_budget(name, per_min):
    now = time.time()
    with _budget_lock:
        if _cooldown.get(name, 0) > now:
            return False
        if per_min:
            q = _hits[name]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= per_min:
                return False
            q.append(now)
        return True


def _addon_streams(addon, path):
    if not _take_budget(addon.name, addon.per_min):
        raise Skipped(addon.name)
    try:
        out = http_json("%s/stream/%s.json" % (addon.url, path)).get("streams") or []
    except urllib.error.HTTPError as e:
        if e.code == 429:
            try:
                wait = int(e.headers.get("Retry-After") or 120)
            except ValueError:          # Retry-After può essere anche una data
                wait = 120
            _cooldown[addon.name] = time.time() + wait + 5
            log("addon %s: troppe richieste (429), in pausa per %d s" % (addon.name, wait))
        else:
            log("addon %s fallito per %s: %r" % (addon.name, path, e))
        raise
    except Exception as e:
        log("addon %s fallito per %s: %r" % (addon.name, path, e))
        raise
    for s in out:
        s["_source"] = addon.name
    return out


def streams(path, skip=()):
    """Stream per 'series/tt123:1:2' o 'movie/tt123' da tutti gli addon (tranne quelli in skip), uniti per
    info hash: un torrent trovato da più addon compare una volta sola e li elenca tutti.
    -> (lista, presa dalla cache). Una risposta a cui manca un addon resta in cache solo per poco."""
    hit = streams_cache.get(path)
    if hit is not None:
        return hit, True
    if not config.ADDONS:
        raise RuntimeError("nessun addon configurato (ADDON_1_URL)")
    addons = [a for a in config.ADDONS if a.name not in skip]
    if not addons:
        return [], False
    with ThreadPoolExecutor(max_workers=len(addons)) as pool:
        jobs = [pool.submit(_addon_streams, a, path) for a in addons]
    merged, by_hash, ok, partial = [], {}, 0, len(addons) < len(config.ADDONS)
    for j in jobs:
        try:
            res = j.result()
            ok += 1
        except Exception:
            partial = True
            continue
        for s in res:
            h = (s.get("infoHash") or "").lower()
            if h and h in by_hash:
                prev = by_hash[h]
                prev["_sources"] = prev.get("_sources", [prev["_source"]]) + [s["_source"]]
                if not (prev.get("_meta") or {}).get("seeders") and (s.get("_meta") or {}).get("seeders"):
                    prev["_meta"] = s["_meta"]
                continue
            if h:
                by_hash[h] = s
            merged.append(s)
    if not ok:
        raise RuntimeError("nessun addon ha risposto")
    streams_cache.put(path, merged, config.EMPTY_TTL if (partial or not merged) else config.CACHE_TTL)
    return merged, False


def search_title(kind, q):
    url = "%s/catalog/%s/top/search=%s.json" % (config.CINEMETA, kind, urllib.parse.quote(q))
    return meta_cache.get_or_set("cm:%s:%s" % (kind, q.lower()), lambda: http_json(url).get("metas") or [],
                                 lambda v: config.META_TTL if v else config.EMPTY_TTL)[0]


def meta(kind, imdb):
    """{"name", "year", "eps": {stagione: numero di episodi}}"""
    def fetch():
        m = http_json("%s/meta/%s/%s.json" % (config.CINEMETA, kind, imdb)).get("meta") or {}
        y = re.search(r"(?:19|20)\d{2}", str(m.get("year") or m.get("releaseInfo") or ""))
        eps = {}
        for v in m.get("videos") or []:
            try:
                s_, e_ = int(v.get("season")), int(v.get("episode") or v.get("number"))
            except (TypeError, ValueError):
                continue
            if s_ > 0 and e_ > 0:
                eps[s_] = max(eps.get(s_, 0), e_)
        return {"name": m.get("name"), "year": y.group(0) if y else None, "eps": eps}
    return meta_cache.get_or_set("meta:%s:%s" % (kind, imdb), fetch, lambda v: config.META_TTL)[0]

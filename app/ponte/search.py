"""Ricerca Torznab -> richieste agli addon -> release (filtrate per salute, con la mappa dei file in memoria)."""
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, health, history, releases, rss, store, upstream
from .clients import radarr, sonarr
from .util import event, log, norm_imdb, to_int


def _parse_query(t, p):
    q = (p.get("q") or "").strip()
    season, ep = to_int(p.get("season")), to_int(p.get("ep"))
    if t == "movie":
        return "movie", q, None, None
    if t == "tvsearch":
        return "series", q, season, ep
    m = re.search(r"^(.+?)\s+S(\d{1,2})E(\d{1,3})\b", q, re.I)
    ms = re.search(r"^(.+?)\s+S(\d{1,2})$", q, re.I)
    if m:
        return "series", m.group(1).strip(), int(m.group(2)), int(m.group(3))
    if ms:   # "Nome S02" = stagione intera
        return "series", ms.group(1).strip(), int(ms.group(2)), None
    return "movie", q, None, None


def _resolve_title(kind, q):
    """Testo -> (imdb, nome) tramite Cinemeta; l'anno in fondo sceglie il titolo giusto."""
    ym = re.search(r"\s+((?:19|20)\d{2})$", q)
    year = ym.group(1) if ym else None
    qc = q[:ym.start()] if ym else q
    metas = upstream.search_title(kind, qc)
    if not metas:
        return None, None
    pick = metas[0]
    if year:
        pick = next((m for m in metas if str(m.get("year") or m.get("releaseInfo") or "").startswith(year)), pick)
    return pick.get("imdb_id") or pick.get("id"), pick.get("name")


def _season(ident, name, season, n_eps, imdb, tmdb, stats):
    if not config.SEASON_SEARCH or not n_eps:
        stats["motivo"] = "ricerca stagione disattivata" if not config.SEASON_SEARCH else "episodi sconosciuti"
        return []
    eps = list(range(1, min(n_eps, config.SEASON_MAX_EPS) + 1))

    def fetch(e):
        path = "series/%s:%d:%d" % (ident, season, e)
        skip = {a.name for a in config.ADDONS if a.season_eps and e > a.season_eps}
        try:
            return e, upstream.streams(path, skip)[0]
        except Exception as ex:
            log("stagione: nessuna risposta per", path, repr(ex))
            return e, []
    with ThreadPoolExecutor(max_workers=max(1, config.SEASON_WORKERS)) as pool:
        per_ep = dict(pool.map(fetch, eps))
    return releases.season_releases(per_ep, name, season, imdb, tmdb, stats)


def _sample(want_tv, t0, rss_feed=False):
    """Risposta di esempio per i test di connessione. Nel feed RSS passa dai controlli di sempre, perché chi ha
    proprio quel titolo in libreria potrebbe scaricarla, e un errore degli addon non deve far fallire il feed."""
    kind, imdb = ("series", config.SAMPLE_SERIES_ID) if want_tv else ("movie", config.SAMPLE_ID)
    stats = {}
    try:
        meta = upstream.meta(kind, imdb)
        path = "series/%s:1:1" % imdb if want_tv else "movie/" + imdb
        skip = {a.name for a in config.ADDONS if not a.in_rss} if rss_feed else ()
        streams = upstream.streams(path, skip)[0]
    except Exception as e:
        if not rss_feed:
            raise
        log("titolo di esempio non disponibile:", repr(e))
        return [], {"motivo": "niente da cercare"}
    if want_tv:
        rels = releases.episode_releases(streams, meta["name"], 1, 1, imdb, stats=stats, single_files=config.TRIMMER,
                                         n_eps=meta["eps"].get(1))
    else:
        rels = releases.movie_releases(streams, meta["name"], meta["year"], imdb, stats=stats)
    return _finish(rels if rss_feed else rels[:10], stats, "titolo di esempio", t0, 10, check=rss_feed)


def search(t, p):
    """-> (release, statistiche)."""
    t0 = time.time()
    stats = {}
    kind, q, season, ep = _parse_query(t, p)
    imdb, tmdb = norm_imdb(p.get("imdbid")), (p.get("tmdbid") or "").strip() or None
    limit = min(to_int(p.get("limit")) or 100, 100)
    name, label = None, ""

    if not imdb and not tmdb and not q:   # ricerca vuota = RSS o test di connessione
        cats = [int(c) for c in re.findall(r"\d+", p.get("cat") or "")]
        want_tv = t == "tvsearch" or (any(5000 <= c < 6000 for c in cats) and not any(2000 <= c < 3000 for c in cats))
        app = sonarr if want_tv else radarr
        if config.RSS_SIMULATE and app.enabled:
            rels = rss.feed("series" if want_tv else "movie", stats)
            label = "rss " + ("serie" if want_tv else "film")
            out = _finish(rels, stats, label, t0, limit, rss_order=True)
            # non manca nulla: è una risposta giusta, ma il test di Sonarr/Radarr (che parte anche quando si salva
            # l'indexer) la prende per un guasto e lo esclude per un po'. Un titolo di esempio lo fa passare.
            return out if out[0] or not config.EMPTY_SAMPLE else _sample(want_tv, t0, rss_feed=True)
        if not config.EMPTY_SAMPLE:
            return [], {"motivo": "ricerca vuota"}
        return _sample(want_tv, t0)
    if not imdb and not tmdb:
        imdb, name = _resolve_title(kind, q)
        if not imdb:
            log("ricerca %r: nessun titolo su Cinemeta" % q)
            return [], {"motivo": "titolo non trovato"}
    ident = imdb or ("tmdb:" + tmdb)
    imdb_tt = imdb if imdb and imdb.startswith("tt") else None
    meta = {}
    if imdb_tt:
        try:
            meta = upstream.meta(kind, imdb_tt)
        except Exception as e:
            log("meta non disponibili:", repr(e))
    name = name or meta.get("name")

    if kind == "series":
        if season is None:
            return [], {"motivo": "serie senza stagione"}
        n_eps = (meta.get("eps") or {}).get(season)
        if ep is None:
            label = "%s S%02d (stagione, %s ep)" % (name or ident, season, n_eps)
            rels = _season(ident, name, season, n_eps, imdb_tt, tmdb, stats)
        else:
            label = "%s S%02dE%02d" % (name or ident, season, ep)
            streams, hit = upstream.streams("series/%s:%d:%d" % (ident, season, ep))
            stats["cache"] = hit
            rels = releases.episode_releases(streams, name, season, ep, imdb_tt, tmdb, stats,
                                             single_files=config.TRIMMER, n_eps=n_eps)
    else:
        label = "%s (%s)" % (name or ident, meta.get("year"))
        streams, hit = upstream.streams("movie/%s" % ident)
        stats["cache"] = hit
        rels = releases.movie_releases(streams, name, meta.get("year"), imdb_tt, tmdb, stats)
    return _finish(rels, stats, label, t0, limit)


def _finish(rels, stats, label, t0, limit, rss_order=False, check=True):
    n_in = len(rels)
    if check:
        rels = history.apply(rels, stats)
        rels = health.apply(rels, stats)
    for r in rels:
        r["ts"] = store.first_seen_at(r["hash"])
        if r["files"]:
            store.remember_files(r["hash"], r["kind"], r["files"])
    if rss_order:
        rels.sort(key=lambda r: r["ts"], reverse=True)
    rels = rels[:limit]
    ms = int((time.time() - t0) * 1000)
    log("ricerca %s | trovati=%d restituiti=%d | %s | %d ms" % (label, n_in, len(rels), stats, ms))
    event("ricerca", what=label, found=n_in, returned=len(rels), ms=ms,
          stats={k: v for k, v in stats.items() if k != "cache"})
    return rels, stats

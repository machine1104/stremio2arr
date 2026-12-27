"""Server HTTP: API Torznab (/api), /health, /status (HTML) e /status.json."""
import html
import json
import signal
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import NAME, __version__, config, search, store, torznab
from .util import EVENTS, log

STARTED = time.time()


def status_data():
    with store._lock:
        trims = sorted(store.trims.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)[:50]
        n_files, n_scrape = len(store.files), len(store.scrape)
    return {"version": __version__, "uptime_s": int(time.time() - STARTED), "warnings": config.WARNINGS,
            "addons": [a._asdict() | {"url": "nascosto"} for a in config.ADDONS],   # può contenere chiavi personali
            "settings": {"min_seeders": config.MIN_SEEDERS, "unknown_seeders": config.UNKNOWN_SEEDERS,
                         "trimmer": config.TRIMMER, "trim_dry_run": config.TRIM_DRY_RUN,
                         "speed_check": config.SPEED_CHECK and "%g min metadati, %g min prova, %g KB/s, %g h" % (
                             config.SPEED_META_MIN, config.SPEED_GRACE_MIN, config.SPEED_MIN_KBS,
                             config.SPEED_MAX_ETA_H),
                         "packs": config.ALLOW_PACKS, "season_search": config.SEASON_SEARCH,
                         "rss": config.RSS_SIMULATE},
            "known_torrents": n_files, "tracker_counts_cached": n_scrape,
            "events": list(EVENTS)[:100], "trims": [dict(v, hash=h) for h, v in trims]}


def status_html():
    d = status_data()
    t = lambda ts: time.strftime("%d/%m %H:%M:%S", time.localtime(ts))
    e = html.escape
    rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        t(x["ts"]), e(x["kind"]), e(str(x.get("what", ""))),
        e(", ".join("%s=%s" % (k, v) for k, v in x.items() if k not in ("ts", "kind", "what")))) for x in d["events"])
    trows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        t(x["ts"]), e(x["action"]), e(x.get("name", ""))) for x in d["trims"])
    return ("<!doctype html><meta charset=utf-8><title>%s</title><style>body{font:14px system-ui;margin:20px}"
            "table{border-collapse:collapse;width:100%%;margin-bottom:24px}td,th{border-bottom:1px solid #ddd;"
            "padding:4px 8px;text-align:left;vertical-align:top}th{background:#f4f4f4}</style>"
            "<h2>%s %s</h2>%s<p>attivo da %d min &middot; addon: %s &middot; %d torrent con mappa file &middot; "
            "impostazioni: %s</p><h3>Eventi recenti</h3><table><tr><th>ora</th><th>tipo</th><th>cosa</th>"
            "<th>dettagli</th></tr>%s</table><h3>Trimmer</h3><table><tr><th>ora</th><th>azione</th>"
            "<th>torrent</th></tr>%s</table>" % (
                e(NAME), e(NAME), e(d["version"]), "".join("<p><b>Attenzione:</b> %s</p>" % e(w) for w in d["warnings"]),
                d["uptime_s"] // 60, e(", ".join(a["name"] for a in d["addons"]) or "nessuno"), d["known_torrents"],
                e(", ".join("%s=%s" % kv for kv in d["settings"].items())), rows, trows))


class Handler(BaseHTTPRequestHandler):
    server_version = NAME + "/" + __version__

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, body, ctype="application/xml; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        p = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        path = u.path.rstrip("/")
        if path == "/health":
            return self.reply(200, "ok", "text/plain")
        if path in ("/status", "/status.json"):
            if config.API_KEY and p.get("apikey") != config.API_KEY:
                return self.reply(401, "apikey richiesta: /status?apikey=...", "text/plain; charset=utf-8")
            if path == "/status.json":
                return self.reply(200, json.dumps(status_data(), indent=1), "application/json")
            return self.reply(200, status_html(), "text/html; charset=utf-8")
        if path not in ("/api", ""):
            return self.reply(404, torznab.error(404, "not found"))
        t = (p.get("t") or "").lower()
        if t == "caps":
            return self.reply(200, torznab.caps())
        if config.API_KEY and p.get("apikey") != config.API_KEY:
            return self.reply(401, torznab.error(100, "Incorrect user credentials"))
        if t in ("search", "tvsearch", "movie"):
            try:
                rels, _ = search.search(t, p)
                return self.reply(200, torznab.feed(rels))
            except Exception as e:
                log("ERRORE ricerca:", repr(e))
                return self.reply(200, torznab.error(900, "errore degli addon: %s" % e))
        return self.reply(200, torznab.error(202, "No such function"))


class Server(ThreadingHTTPServer):
    daemon_threads = False        # alla chiusura finisce le ricerche in corso
    block_on_close = True


def serve():
    """Resta in ascolto fino a SIGTERM (docker stop/restart), poi risponde alle richieste aperte e chiude."""
    srv = Server(("0.0.0.0", config.PORT), Handler)
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown).start())
    srv.serve_forever()
    log("chiusura: completo le richieste in corso")
    srv.server_close()

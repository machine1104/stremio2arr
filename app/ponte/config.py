"""Tutte le impostazioni arrivano dalle variabili d'ambiente (vedi README e .env.example)."""
import collections
import os
import re
import urllib.parse

from . import NAME

WARNINGS = []       # problemi di configurazione, scritti nei log all'avvio e mostrati su /status


def _bool(name, default):
    return (os.environ.get(name) or ("1" if default else "0")).strip().lower() in ("1", "true", "yes", "si", "sì")


def _int(name, default):
    return int(os.environ.get(name) or default)


def _float(name, default):
    return float(os.environ.get(name) or default)


def _list(name, default):
    return [x.strip() for x in (os.environ.get(name) or ",".join(default)).split(",") if x.strip()]


PORT = _int("PORT", 8001)
API_KEY = os.environ.get("API_KEY", "")
STATE_FILE = os.environ.get("STATE_FILE", "/data/state.json")

# --- addon Stremio da interrogare
# name: nome mostrato nei log; url: indirizzo senza /manifest.json; per_min: richieste al minuto (0 = senza limite);
# season_eps: quanti episodi al massimo nella ricerca di una stagione (0 = tutti); in_rss: usato anche per l'RSS;
# audio_flags: le bandiere indicano la lingua dell'audio (False = anche quella dei sottotitoli)
Addon = collections.namedtuple("Addon", "name url per_min season_eps in_rss audio_flags")


def clean_url(u):
    u = (u or "").strip().rstrip("/")
    if u.startswith("stremio://"):
        u = "https://" + u[len("stremio://"):]
    return u[:-len("/manifest.json")] if u.endswith("/manifest.json") else u


def read_addons(env):
    """ADDON_1_URL, ADDON_2_URL, ... -> lista di Addon, in ordine di numero."""
    out, names = [], set()
    for n in sorted(int(m.group(1)) for m in (re.fullmatch(r"ADDON_(\d+)_URL", k) for k in env) if m):
        get = lambda k, default="": (env.get("ADDON_%d_%s" % (n, k)) or default).strip()
        url = clean_url(get("URL"))
        if not url:
            continue
        name = get("NAME") or urllib.parse.urlparse(url).netloc or "addon %d" % n
        if name in names:
            name = "%s (%d)" % (name, n)
        names.add(name)
        yes = lambda k: get(k, "1").lower() in ("1", "true", "yes", "si", "sì")
        out.append(Addon(name, url, int(get("MAX_PER_MIN", "0")), int(get("SEASON_EPS", "0")), yes("RSS"),
                         yes("AUDIO_FLAGS")))
    return out


ADDONS = read_addons(os.environ)
if not ADDONS:
    WARNINGS.append("nessun addon configurato: imposta almeno ADDON_1_URL")

# --- lingua dell'audio: se la bandiera è nella descrizione ma il titolo non la dice, si aggiunge l'etichetta
LANGS = {   # codice -> (bandiere, etichetta aggiunta, come si riconosce nel titolo)
    "it": (("\U0001F1EE\U0001F1F9",), "ITA", r"ITA(LIAN[OA]?)?"),
    "en": (("\U0001F1EC\U0001F1E7", "\U0001F1FA\U0001F1F8"), "ENG", r"ENG(LISH)?"),
    "fr": (("\U0001F1EB\U0001F1F7",), "FRENCH", r"(TRUE)?FRENCH|FR[AE]?|VF[FQI2]?"),
    "es": (("\U0001F1EA\U0001F1F8",), "SPANISH", r"SPA(NISH)?|ESP(A[NÑ]OL)?|CASTELLANO"),
    "de": (("\U0001F1E9\U0001F1EA",), "GERMAN", r"GER(MAN)?|DEU(TSCH)?"),
    "pt": (("\U0001F1F5\U0001F1F9", "\U0001F1E7\U0001F1F7"), "PORTUGUESE", r"POR(TUGU[EÊ]SE?)?|DUBLADO"),
}
AUDIO_LANG = os.environ.get("AUDIO_LANG", "").strip().lower()
if AUDIO_LANG and AUDIO_LANG not in LANGS:
    WARNINGS.append("AUDIO_LANG=%s non riconosciuta (valori: %s): ignorata" % (AUDIO_LANG, ", ".join(sorted(LANGS))))
    AUDIO_LANG = ""

# --- titoli e risposte
CINEMETA = os.environ.get("CINEMETA", "https://v3-cinemeta.strem.io").rstrip("/")   # titoli, anni, numero di episodi
CACHE_TTL = _int("CACHE_TTL", 1800)          # risposte con risultati
EMPTY_TTL = _int("EMPTY_TTL", 300)           # risposte vuote o incomplete
META_TTL = _int("META_TTL", 86400)           # titoli ed episodi
MIN_INTERVAL = _float("MIN_INTERVAL", 0.7)   # secondi tra due richieste allo stesso server
UPSTREAM_TIMEOUT = _int("UPSTREAM_TIMEOUT", 40)

# --- risultati
ALLOW_PACKS = _bool("ALLOW_PACKS", True)      # propone i pack nelle ricerche di stagione
SEASON_SEARCH = _bool("SEASON_SEARCH", True)  # la ricerca di una stagione interroga ogni episodio
SEASON_WORKERS = _int("SEASON_WORKERS", 4)
SEASON_MAX_EPS = _int("SEASON_MAX_EPS", 40)
SAMPLE_ID = os.environ.get("SAMPLE_ID", "tt0133093")
SAMPLE_SERIES_ID = os.environ.get("SAMPLE_SERIES_ID", "tt0944947")
EMPTY_SAMPLE = _bool("EMPTY_SAMPLE", True)

# --- salute dei torrent: solo quelli che partono davvero
FAST_TRACKERS = _list("FAST_TRACKERS", [
    "udp://tracker.opentrackr.org:1337/announce", "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce", "udp://open.demonii.com:1337/announce",
    "udp://exodus.desync.com:6969/announce", "udp://tracker.qu.ax:6969/announce",
    "udp://explodie.org:6969/announce", "udp://tracker.dler.org:6969/announce",
    "udp://open.tracker.cl:1337/announce", "udp://tracker.bittor.pw:1337/announce",
    "http://tracker.opentrackr.org:1337/announce"])
SCRAPE = _bool("SCRAPE", True)                     # chiede seeders e peers reali ai tracker
SCRAPE_OWN_TRACKERS = _bool("SCRAPE_OWN_TRACKERS", True)   # anche ai tracker propri di ogni torrent
SCRAPE_TIMEOUT = _float("SCRAPE_TIMEOUT", 3)
SCRAPE_TTL = _int("SCRAPE_TTL", 1800)
SCRAPE_WORKERS = _int("SCRAPE_WORKERS", 64)
SCRAPE_BUDGET = _float("SCRAPE_BUDGET", 5)         # secondi al massimo per ricerca spesi sui tracker
MIN_SEEDERS = _int("MIN_SEEDERS", 1)               # sotto questa soglia il torrent non viene restituito
UNKNOWN_SEEDERS = (os.environ.get("UNKNOWN_SEEDERS") or "drop").lower()   # drop | keep, se nessun tracker risponde
UNKNOWN_AS = _int("UNKNOWN_AS", 1)                 # seeders dichiarati per gli sconosciuti tenuti
MAX_MAGNET_TRACKERS = _int("MAX_MAGNET_TRACKERS", 30)

# --- Sonarr / Radarr (RSS simulato e controllo dei download)
SONARR_URL = os.environ.get("SONARR_URL", "").rstrip("/")
SONARR_KEY = os.environ.get("SONARR_KEY", "")
RADARR_URL = os.environ.get("RADARR_URL", "").rstrip("/")
RADARR_KEY = os.environ.get("RADARR_KEY", "")
RSS_SIMULATE = _bool("RSS_SIMULATE", True)
RSS_MAX_FETCH = _int("RSS_MAX_FETCH", 6)
RSS_RECENT_TTL = _int("RSS_RECENT_TTL", 1800)
RSS_OLD_TTL = _int("RSS_OLD_TTL", 21600)
RSS_UPGRADES = _bool("RSS_UPGRADES", True)
RSS_UPGRADE_RECENT_TTL = _int("RSS_UPGRADE_RECENT_TTL", 3600)
RSS_UPGRADE_OLD_TTL = _int("RSS_UPGRADE_OLD_TTL", 86400)

# --- trimmer: scarica solo i file chiesti da Sonarr/Radarr, come fa Stremio
TRIMMER = _bool("TRIMMER", True)
QBIT_URL = (os.environ.get("QBIT_URL") or "http://host.docker.internal:8080").rstrip("/")
QBIT_USER = os.environ.get("QBIT_USER", "")
QBIT_PASS = os.environ.get("QBIT_PASS", "")
SONARR_CATEGORY = os.environ.get("SONARR_CATEGORY", "sonarr")
RADARR_CATEGORY = os.environ.get("RADARR_CATEGORY", "radarr")
# nome (o parte del nome) dato a questo indexer in Prowlarr: si toccano solo i download presi da qui
INDEXER_NAMES = [x.lower() for x in _list("INDEXER_NAME", [NAME])]
TRIM_INTERVAL = _int("TRIM_INTERVAL", 10)
TRIM_MAX_PROGRESS = _float("TRIM_MAX_PROGRESS", 0.5)
TRIM_CLEANUP = _bool("TRIM_CLEANUP", True)
TRIM_DRY_RUN = _bool("TRIM_DRY_RUN", False)

# --- non riproporre un torrent (riconosciuto dall'info hash) già fallito, o il cui file è già su disco
EXCLUDE_FAILED_DAYS = _float("EXCLUDE_FAILED_DAYS", 7)   # 0 = disattivato
EXCLUDE_PRESENT = _bool("EXCLUDE_PRESENT", True)

# --- controllo di velocità: un torrent che non parte o si trascina viene scartato (blocklist + nuova ricerca)
SPEED_CHECK = _bool("SPEED_CHECK", True)
SPEED_ALL_INDEXERS = _bool("SPEED_ALL_INDEXERS", False)  # anche i download degli altri indexer
SPEED_STALL_MIN = _float("SPEED_STALL_MIN", 30)     # minuti senza progressi, a qualsiasi punto
SPEED_META_MIN = _float("SPEED_META_MIN", 5)        # minuti concessi per ricevere i metadati
SPEED_GRACE_MIN = _float("SPEED_GRACE_MIN", 10)     # durata della prova di velocità
SPEED_MIN_KBS = _float("SPEED_MIN_KBS", 500)        # sotto questa velocità media ...
SPEED_MAX_ETA_H = _float("SPEED_MAX_ETA_H", 3)      # ... e con più di queste ore stimate, viene scartato
SPEED_MAX_PROGRESS = _float("SPEED_MAX_PROGRESS", 0.5)   # oltre questa frazione la prova di velocità non vale più
# Sonarr/Radarr ricordano fino al riavvio che un torrent è "già importato" e ignorano un nuovo download dello
# stesso torrent. 1 = li riavvia (solo se inattivi) per far ricomparire il download nella loro coda.
ARR_RESTART = _bool("ARR_RESTART", False)

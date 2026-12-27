# stremio2arr

Da Stremio a Sonarr e Radarr: usa uno o più **addon Stremio** come **indexer Torznab** in Prowlarr, con un comportamento il più possibile simile a Stremio: un episodio = un file, e solo torrent che partono davvero.

Funziona con qualunque addon che restituisca torrent (campo `infoHash`). Usa solo la libreria standard di Python: niente da installare, niente da compilare.

> Il progetto non ospita, non indicizza e non consiglia contenuti o addon: inoltra le richieste agli indirizzi che scegli tu. L'uso è sotto la tua responsabilità, nel rispetto delle leggi del tuo paese.

## Come funziona

```
Sonarr / Radarr → Prowlarr → stremio2arr → addon 1, addon 2, ...
                                   │
                                   ├─ unisce i risultati e toglie i doppioni
                                   ├─ chiede ai tracker chi ha seed davvero
                                   └─ segue il download in qBittorrent (facoltativo)
```

## Cosa fa

**Ricerca**
- **Più addon insieme:** interrogati in parallelo; lo stesso torrent trovato da più addon compare una volta sola.
- **Film, episodi e stagioni intere**, per testo, `imdbid` o `tmdbid`.
- **Un episodio = un file:** anche un pack di stagione viene proposto come il singolo episodio, con la dimensione del solo file.
- **Stagione intera:** gli addon rispondono per episodio, quindi vengono interrogati tutti gli episodi. Un torrent che compare in più episodi è un pack, mostrato una volta con l'intervallo reale (`S01E07-E08`).
- **RSS simulato:** gli addon non hanno un elenco delle ultime uscite, quindi il feed si costruisce da ciò che manca a Sonarr/Radarr e dai file ancora migliorabili.

**Solo torrent che partono**
- **Seed reali**, chiesti ai tracker al momento della ricerca. I torrent senza seed vengono scartati, gli altri ordinati dal più seminato.
- **Partenza veloce:** a ogni magnet si aggiunge una lista di tracker pubblici veloci.
- **Niente ripetizioni:** i torrent già falliti di recente, o da cui arriva il file già su disco, non vengono riproposti. Sono riconosciuti dall'info hash, non dal titolo.

**Download** (serve qBittorrent; ogni parte si può disattivare)
- **Trimmer:** di un pack scarica solo i file richiesti; gli altri vengono impostati su "Non scaricare".
- **Controllo di velocità:** se un torrent non parte, si blocca o è troppo lento viene tolto e messo in blocklist, e parte subito la ricerca di un altro. Dopo 7 giorni può essere riprovato, al massimo due volte.
- **Download persi:** recupera quelli che Sonarr/Radarr non seguono più, per esempio un altro episodio di un pack già importato.

I torrent aggiunti a mano non vengono mai toccati.

## Avvio

Serve Docker.

```bash
git clone https://github.com/machine1104/stremio2arr.git
cd stremio2arr
cp .env.example .env        # poi modificalo: almeno API_KEY e ADDON_1_URL
docker compose up -d
curl http://localhost:8001/health      # -> ok
```

In qBittorrent è consigliato attivare *Opzioni → Download → "Mantieni i file non selezionati nella cartella .unwanted"*: così i pezzi dei file saltati non finiscono accanto a quelli da importare.

### Aggiungere gli addon

L'indirizzo è quello che Stremio usa per installare l'addon, configurazione compresa (di solito finisce con `/manifest.json`). Ogni addon ha un numero:

```ini
ADDON_1_NAME=Primo
ADDON_1_URL=https://addon.example.com/configurazione/manifest.json

ADDON_2_NAME=Secondo
ADDON_2_URL=https://altro.example.com/manifest.json
ADDON_2_MAX_PER_MIN=5
```

> ⚠️ L'indirizzo può contenere chiavi personali. Tienilo solo nel file `.env`, che Git ignora. Nei log e in `/status` compare solo il nome.

### Collegarlo a Prowlarr

*Indexers → Add Indexer → Generic Torznab*:

| Campo | Valore |
|---|---|
| Name | `stremio2arr` (se ne usi un altro, scrivilo in `INDEXER_NAME`) |
| URL | `http://<host>:8001` (se Prowlarr è in Docker: `http://host.docker.internal:8001`) |
| API Key | il valore di `API_KEY` |
| Categorie | `2000,5000,5070` |

## Impostazioni

Si scrivono nel file `.env`. Bastano `API_KEY` e `ADDON_1_URL`; per RSS simulato e gestione dei download servono anche i dati di Sonarr, Radarr e qBittorrent.

### Generali

| Variabile | Predefinito | Significato |
|---|---|---|
| `API_KEY` | | chiave richiesta da `/api` e `/status` (vuota = nessun controllo) |
| `PORT` | `8001` | porta HTTP |
| `AUDIO_LANG` | | `it`, `en`, `fr`, `es`, `de`, `pt`: se l'addon segnala la lingua con una bandiera ma il titolo non la dice, aggiunge l'etichetta (per esempio `ITA`), così i profili di Sonarr/Radarr la riconoscono. Vuota = titoli intatti |

### Addon

`n` è un numero a piacere; gli addon vengono letti in ordine.

| Variabile | Predefinito | Significato |
|---|---|---|
| `ADDON_n_URL` | | indirizzo dell'addon, con la sua configurazione |
| `ADDON_n_NAME` | nome del sito | nome mostrato nei log e in `/status` |
| `ADDON_n_MAX_PER_MIN` | `0` | richieste al minuto (`0` = senza limite). Alcuni server bloccano l'IP di chi esagera, e l'IP è lo stesso di Stremio in casa: finite le richieste, l'addon viene saltato. Dopo un errore 429 si rispetta sempre l'attesa indicata |
| `ADDON_n_SEASON_EPS` | `0` | nella ricerca di una stagione, usa l'addon solo per i primi N episodi (`0` = tutti) |
| `ADDON_n_RSS` | `1` | `0` = non usarlo per l'RSS simulato |
| `ADDON_n_AUDIO_FLAGS` | `1` | `0` = le bandiere di questo addon indicano anche i sottotitoli, quindi non provano la lingua dell'audio |

### Risultati

| Variabile | Predefinito | Significato |
|---|---|---|
| `MIN_SEEDERS` | `1` | sotto questa soglia il torrent non viene restituito |
| `UNKNOWN_SEEDERS` | `drop` | `drop` scarta i torrent per cui nessun tracker risponde, `keep` li tiene (con `UNKNOWN_AS` seeders) |
| `ALLOW_PACKS` | `1` | propone i pack nelle ricerche di stagione |
| `SEASON_SEARCH` / `SEASON_WORKERS` / `SEASON_MAX_EPS` | `1` / `4` / `40` | ricerca di una stagione intera |
| `EXCLUDE_FAILED_DAYS` | `7` | giorni per cui un torrent fallito non viene riproposto (`0` = disattivato) |
| `EXCLUDE_PRESENT` | `1` | non riproporre il torrent da cui arriva il file già su disco |
| `EMPTY_SAMPLE` | `1` | quando non c'è nulla da proporre nell'RSS: `1` = un titolo di esempio, `0` = nessun risultato. Con `0` il test di Sonarr/Radarr fallisce se non manca nulla, e l'indexer resta escluso per qualche minuto |

### Sonarr, Radarr e RSS simulato

| Variabile | Predefinito | Significato |
|---|---|---|
| `SONARR_URL` / `SONARR_KEY` | | indirizzo e chiave API di Sonarr |
| `RADARR_URL` / `RADARR_KEY` | | indirizzo e chiave API di Radarr |
| `RSS_SIMULATE` | `1` | attiva l'RSS simulato |
| `RSS_UPGRADES` | `1` | include i file sotto la soglia dei custom format |
| `RSS_MAX_FETCH` | `6` | titoli interrogati al massimo per ogni giro |
| `RSS_RECENT_TTL` / `RSS_OLD_TTL` | `1800` / `21600` | ogni quanti secondi ricontrollare i titoli mancanti usciti da meno / più di 7 giorni |
| `RSS_UPGRADE_RECENT_TTL` / `RSS_UPGRADE_OLD_TTL` | `3600` / `86400` | lo stesso, per i file migliorabili |

### Download

| Variabile | Predefinito | Significato |
|---|---|---|
| `QBIT_URL` | `http://host.docker.internal:8080` | WebUI di qBittorrent |
| `QBIT_USER` / `QBIT_PASS` | | non servono se la WebUI salta il login per la rete locale |
| `SONARR_CATEGORY` / `RADARR_CATEGORY` | `sonarr` / `radarr` | categorie usate in qBittorrent |
| `INDEXER_NAME` | `stremio2arr` | nome dato a questo indexer in Prowlarr, anche solo una parte; più nomi separati da virgola. Il trimmer tocca solo i download presi da qui |
| `TRIMMER` | `1` | scarica solo i file richiesti (con `0` i pack trovati per un episodio portano nel titolo tutta la stagione) |
| `TRIM_INTERVAL` / `TRIM_MAX_PROGRESS` | `10` / `0.5` | secondi tra due controlli; oltre questa frazione scaricata il trimmer non interviene |
| `TRIM_CLEANUP` | `1` | toglie dalla coda di Sonarr le voci rimaste dei pack importati |
| `TRIM_DRY_RUN` | `0` | `1` = scrive nei log cosa farebbe, senza modificare nulla |
| `SPEED_CHECK` | `1` | attiva il controllo di velocità |
| `SPEED_ALL_INDEXERS` | `0` | `1` = controlla anche i download degli altri indexer |
| `SPEED_META_MIN` | `5` | minuti concessi per ricevere i metadati |
| `SPEED_STALL_MIN` | `30` | minuti senza progressi, a qualsiasi punto, prima di scartare |
| `SPEED_GRACE_MIN` | `10` | durata in minuti della prova di velocità |
| `SPEED_MIN_KBS` / `SPEED_MAX_ETA_H` | `500` / `3` | scartato se sta sotto questa velocità media **e** mancano più di queste ore |
| `SPEED_MAX_PROGRESS` | `0.5` | oltre questa frazione scaricata la prova di velocità non vale più |
| `ARR_RESTART` | `0` | `1` = riavvia Sonarr/Radarr (solo se inattivi, al massimo ogni 10 minuti) quando non mostrano in coda un nuovo download di un torrent già importato: finché non ripartono lo considerano già concluso |

### Avanzate

| Variabile | Predefinito | Significato |
|---|---|---|
| `SCRAPE` / `SCRAPE_OWN_TRACKERS` | `1` / `1` | chiede i seed ai tracker / anche a quelli propri di ogni torrent |
| `SCRAPE_BUDGET` / `SCRAPE_TIMEOUT` / `SCRAPE_TTL` | `5` / `3` / `1800` | secondi al massimo per ricerca, per tracker, e durata della cache |
| `FAST_TRACKERS` | 11 tracker pubblici | tracker interrogati e aggiunti ai magnet, separati da virgola |
| `MAX_MAGNET_TRACKERS` | `30` | tracker al massimo in un magnet |
| `CACHE_TTL` / `EMPTY_TTL` / `META_TTL` | `1800` / `300` / `86400` | durata in secondi della cache: risultati, risposte vuote, titoli |
| `MIN_INTERVAL` / `UPSTREAM_TIMEOUT` | `0.7` / `40` | secondi tra due richieste allo stesso server / attesa massima |
| `CINEMETA` | Cinemeta pubblico | servizio per titoli, anni e numero di episodi |
| `SCRAPE_WORKERS` | `64` | tracker interrogati in parallelo |
| `SAMPLE_ID` / `SAMPLE_SERIES_ID` | un film / una serie noti | titoli usati per il test di connessione (`EMPTY_SAMPLE`) |
| `STATE_FILE` | `/data/state.json` | dove salvare lo stato |

## Indirizzi

| Percorso | |
|---|---|
| `/api?t=caps` | funzioni Torznab disponibili |
| `/api?t=search\|tvsearch\|movie&...&apikey=` | ricerca |
| `/health` | `ok` |
| `/status?apikey=` | ultime ricerche (trovati, restituiti, scartati e perché) e decisioni sui download; `/status.json` in JSON |

## Compatibilità degli addon

Ogni addon scrive le informazioni a modo suo. Vengono letti:

- **nome del file:** `behaviorHints.filename`, poi la riga 📄 o 📁 della descrizione, poi la prima riga;
- **dimensione:** `behaviorHints.videoSize`, poi 💾 o 📦, poi la prima dimensione che compare nel testo;
- **seed:** 👤, 👥 o 🌱, usati solo se i tracker non rispondono.

Gli stream senza `infoHash` (collegamenti diretti, servizi debrid) vengono ignorati. Se un addon non dichiara il nome del file dentro un pack, il trimmer non interviene e il pack viene scaricato per intero.

## Struttura

```
app/main.py               avvio
app/ponte/config.py       impostazioni
app/ponte/upstream.py     richieste agli addon e a Cinemeta (cache, limiti)
app/ponte/releases.py     da stream a release (titolo, dimensione, magnet, mappa dei file)
app/ponte/health.py       seed reali dai tracker, filtro e ordinamento
app/ponte/search.py       ricerche Torznab
app/ponte/rss.py          RSS simulato
app/ponte/history.py      esclude i torrent già falliti o già su disco
app/ponte/trimmer.py      scelta dei file in qBittorrent
app/ponte/speedcheck.py   controllo di velocità
app/ponte/orphans.py      recupero dei download persi
app/ponte/server.py       server HTTP
tests/                    test
```

Per eseguire i test, senza bisogno della rete:

```bash
python -m unittest discover -s tests -t .
```

## Passare dalla versione 2 alla 3

La versione 3 non è più legata a un addon preciso e **non ne ha uno predefinito**. Nel file `.env`:

| Prima | Ora |
|---|---|
| `ES_BASE` + `ES_CONFIG`, `TORRENTIO_URL`, `ICV_URL` | `ADDON_1_URL`, `ADDON_2_URL`, `ADDON_3_URL` |
| `TORRENTIO_MAX_PER_MIN`, `ICV_MAX_PER_MIN` | `ADDON_n_MAX_PER_MIN` |
| `ICV_IN_SEASON`, `ICV_IN_RSS` | `ADDON_n_SEASON_EPS`, `ADDON_n_RSS` |
| etichetta `ITA` sempre attiva | `AUDIO_LANG=it` |
| `INDEXER_MATCH` | `INDEXER_NAME` |
| `QBIT_URL` predefinito sulla porta 8081 | porta 8080 |

Lo stato salvato in `data/` resta valido.

## Licenza

[MIT](LICENSE)

#!/usr/bin/env python3
"""Avvio: server Torznab, salvataggio dello stato, controllo dei download."""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ponte import NAME, __version__, config, server, store, trimmer  # noqa: E402
from ponte.util import log  # noqa: E402


def main():
    # degli addon si scrive solo il nome: l'indirizzo può contenere chiavi personali
    log("%s %s in ascolto su :%d | addon: %s | lingua audio: %s | seed minimi: %d (sconosciuti: %s) | pack: %s | "
        "trimmer: %s | api_key: %s" % (
            NAME, __version__, config.PORT, ", ".join(a.name for a in config.ADDONS) or "nessuno",
            config.AUDIO_LANG or "nessuna", config.MIN_SEEDERS, config.UNKNOWN_SEEDERS, config.ALLOW_PACKS,
            config.TRIMMER, "si" if config.API_KEY else "no"))
    for w in config.WARNINGS:
        log("ATTENZIONE:", w)
    store.load()
    threading.Thread(target=store.saver_loop, name="saver", daemon=True).start()
    if config.TRIMMER or config.SPEED_CHECK:
        threading.Thread(target=trimmer.loop, name="trimmer", daemon=True).start()
    try:
        server.serve()
    finally:
        store.save(force=True)


if __name__ == "__main__":
    main()

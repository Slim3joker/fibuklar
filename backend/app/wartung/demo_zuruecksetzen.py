"""Setzt die oeffentliche Demo nachts neu auf.

WARUM

Besucher duerfen in der Demo buchen und stornieren. Damit die Vorfuehrung am
naechsten Tag wieder sauber aussieht, loescht dieses Werkzeug einmal pro Nacht
die Demo-Mandanten samt Benutzern und legt sie mit denselben erfundenen Daten
neu an (`app/seed/demo_daten.py --zuruecksetzen`).

WAS HIER AUSDRUECKLICH NICHT PASSIERT

Dieses Werkzeug laeuft nur gegen eine Datenbank, deren Name "demo" enthaelt.
Das ist keine Hoeflichkeit: `demo_daten.zuruecksetzen` ist die einzige Stelle
im Projekt, die Buchungen loescht (Unveraenderbarkeits-Trigger werden dafuer
abgeschaltet). Gegen die echte Buchfuehrung waere derselbe Weg ein
GoBD-Verstoss. Deshalb prueft dieses Werkzeug den Datenbanknamen VOR dem
ersten Lauf und bricht sonst ab; der Demo-Stack bekommt ausserdem nie die
Zugangsdaten der echten Datenbank.

AUFRUF

    python app/wartung/demo_zuruecksetzen.py --einmal      einmal, dann Ende
    python app/wartung/demo_zuruecksetzen.py --schleife    jede Nacht um 03:30

Umgebung: DATABASE_URL_EIGENTUEMER (die Demo-Datenbank, Eigentuemer), DEMO_KENNUNG
(legt die Anmeldeadresse fest: demo-<kennung>@example.de).
"""
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    ZEIT = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover
    ZEIT = dt.timezone(dt.timedelta(hours=1))

STUNDE, MINUTE = 3, 30
WURZEL = Path(__file__).resolve().parents[2]


def log(text: str) -> None:
    print(f"[{dt.datetime.now(ZEIT):%Y-%m-%d %H:%M:%S}] {text}", flush=True)


def demo_datenbank_pruefen() -> None:
    """Bricht ab, wenn die Verbindung nicht eindeutig die Demo-Datenbank ist."""
    url = os.environ.get("DATABASE_URL_EIGENTUEMER") or os.environ.get("DATABASE_URL") or ""
    name = url.rsplit("/", 1)[-1].split("?", 1)[0]
    if "demo" not in name.lower():
        log(f"ABBRUCH: Datenbank '{name}' ist nicht als Demo erkennbar. Nichts geloescht.")
        raise SystemExit(1)


def zuruecksetzen() -> bool:
    demo_datenbank_pruefen()
    umgebung = dict(os.environ, FIBUKLAR_UMGEBUNG="test")
    ergebnis = subprocess.run(
        [sys.executable, str(WURZEL / "app" / "seed" / "demo_daten.py"), "--zuruecksetzen"],
        cwd=str(WURZEL),
        env=umgebung,
        capture_output=True,
        text=True,
    )
    # Die Ausgabe enthaelt Zugangsdaten der erfundenen Demo (Passwort, 2FA).
    # Die Anmeldung laeuft ueber den Direkteinstieg; die Daten gehoeren nicht
    # ins Protokoll, deshalb nur die Kopfzeilen und der Exitcode.
    kopf = [z for z in ergebnis.stdout.splitlines() if "gelöscht" in z or "angelegt" in z]
    for zeile in kopf:
        log(zeile.strip())
    if ergebnis.returncode != 0:
        log("FEHLER beim Zuruecksetzen:")
        for zeile in ergebnis.stderr.splitlines()[-8:]:
            log("  " + zeile)
        return False
    log("Demo neu aufgesetzt.")
    return True


def sekunden_bis_naechste_nacht() -> float:
    jetzt = dt.datetime.now(ZEIT)
    ziel = jetzt.replace(hour=STUNDE, minute=MINUTE, second=0, microsecond=0)
    if ziel <= jetzt:
        ziel += dt.timedelta(days=1)
    return (ziel - jetzt).total_seconds()


def main() -> None:
    if "--einmal" in sys.argv:
        raise SystemExit(0 if zuruecksetzen() else 1)
    if "--schleife" not in sys.argv:
        print(__doc__)
        raise SystemExit(2)
    log(f"Demo-Zuruecksetzen laeuft, naechster Lauf um {STUNDE:02d}:{MINUTE:02d} Uhr.")
    while True:
        time.sleep(sekunden_bis_naechste_nacht())
        zuruecksetzen()


if __name__ == "__main__":
    main()

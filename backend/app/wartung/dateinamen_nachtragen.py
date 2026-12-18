"""Einmalig: Belege aus Paperless bekommen ihren ursprünglichen Dateinamen.

Bis 20.10.2026 schickte die Belegbrücke jede Datei als ``paperless-<id>``.
Im Belegeingang hieß dann jeder Beleg gleich. Der Name eines Belegs steht in
seiner Lesart (``beleg_extraktion.strukturiert.dateiname``, jüngster Lauf).
Diese ist unveränderbar — also wird der Beleg mit dem richtigen Namen NEU
gelesen. Das ergibt einen weiteren Lauf; der alte bleibt stehen, der Beleg
selbst wird nicht angefasst.

Betroffen sind nur Belege mit Paperless-Herkunft, deren jüngste Lesart noch
``paperless-<Nummer>`` heißt. Mehrfach ausführbar: Ein schon umbenannter
Beleg wird übersprungen.

Eingabe auf stdin: JSON ``{"<paperless_id>": "<Dateiname>", ...}`` — auf dem
Server aus der Paperless-API erzeugt, siehe docs/KORREKTUREN.md BELEGWEG-03.

Aufruf:
    ... | python app/wartung/dateinamen_nachtragen.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services import beleg_vorschlag  # noqa: E402
from app.services import belege as belege_dienst  # noqa: E402


def nachtragen(db: Session, namen: dict[int, str]) -> int:
    """Liest betroffene Belege mit ihrem Namen neu. Gibt die Anzahl zurück."""
    zeilen = db.execute(
        text(
            "SELECT DISTINCT ON (h.beleg_id) h.beleg_id, h.mandant_id, h.paperless_id,"
            "       e.strukturiert->>'dateiname' AS name"
            "  FROM beleg_herkunft h"
            "  JOIN beleg_extraktion e ON e.beleg_id = h.beleg_id"
            " WHERE h.paperless_id IS NOT NULL"
            " ORDER BY h.beleg_id, e.lauf_nr DESC"
        )
    ).all()
    anzahl = 0
    for z in zeilen:
        neu = namen.get(z.paperless_id)
        if not neu or not (z.name or "").startswith("paperless-"):
            continue
        inhalt, _, _ = belege_dienst.abrufen(db, z.mandant_id, z.beleg_id)
        beleg_vorschlag._lesen_und_ablegen(
            db,
            mandant_id=z.mandant_id,
            beleg_id=z.beleg_id,
            inhalt=inhalt,
            dateiname=neu,
            benutzer_id=None,
        )
        db.commit()
        anzahl += 1
        print(f"Paperless {z.paperless_id}: Beleg {z.beleg_id} neu gelesen.", flush=True)
    return anzahl


def main() -> None:
    url = os.environ.get("DATABASE_URL_EIGENTUEMER") or os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL fehlt.")
    namen = {int(k): str(v) for k, v in json.load(sys.stdin).items()}
    db = sessionmaker(bind=create_engine(url, future=True), future=True)()
    try:
        print(f"{nachtragen(db, namen)} Belege umbenannt.")
    finally:
        db.close()


if __name__ == "__main__":
    main()

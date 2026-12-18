"""Pruefstand der Formular-Stammdaten — je Tabelle gesamt / geprueft / mit Fundstelle.

Anlass: COMMUNITY_AUSBAU, Kriterium R1 — jede Zahl, die auf einem Formular
landet (UStVA, Anlage EÜR, AVEÜR), stammt aus einer Primaerquelle oder gilt als
ungeprueft. Dieses Skript macht den Stand messbar. Es SCHREIBT NICHTS.

Drei Zahlen je Tabelle:

- gesamt         alle Zeilen
- geprueft       `verifiziert = TRUE` (setzt ausschliesslich Hakan)
- mit Fundstelle die Fundstellen-Spalte nennt eine nachpruefbare Quelle

Was als Fundstelle zaehlt, regelt `ist_echte_fundstelle`: Es muss eine Quelle
benennen (URL, Paragraf, DATEV-Art.-Nr., BGBl, BStBl, Datum) und darf kein Platzhalter sein.
Ein Dateiname („eur_2026.csv"), „ZU PRUEFEN" oder „Spec-Review" belegt nichts.
Die vierte Spalte „geprueft ohne Fundstelle" ist die gefaehrlichste Zahl:
Haken gesetzt, aber kein Beleg dahinter.

Aufruf (Datenbank aus DATABASE_URL oder backend/.env):
    python app/wartung/pruefstand.py
    python app/wartung/pruefstand.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import psycopg

# (Tabelle, Fundstellen-Spalte). Je Tabelle die Spalte, die dort schon stand
# (Migration 0050: afa_methode.fundstelle ist die einzige neue).
TABELLEN: tuple[tuple[str, str], ...] = (
    ("konto", "quelle"),
    ("eur_zeile", "fundstelle"),
    ("eur_mapping", "fundstelle"),
    ("steuerschluessel", "quelle"),
    ("kategorie", "quelle"),
    ("afa_grenze", "quelle"),
    ("afa_methode", "fundstelle"),
    ("afa_nutzungsdauer", "fundstelle"),
    ("abzugsregel", "fundstelle"),
    ("wertabgabe_art", "fundstelle"),
)

# Ein Name allein („BMF-Schreiben", „AfA-Tabelle AV") ist keine Fundstelle: Es
# braucht eine URL, einen Paragrafen, eine DATEV-Artikelnummer, eine Fundstelle
# im Bundesgesetz-/Bundessteuerblatt oder ein Datum („BMF v. 29.08.2025").
_ORTSANGABE = re.compile(
    r"https?://|§|Art\.-Nr\.|\bBGBl\b|\bBStBl\b|\b\d{1,2}\.\d{1,2}\.\d{4}\b",
    re.I,
)
_PLATZHALTER = re.compile(
    r"\.csv\b|\.md\b|zu\s+pr(?:ü|ue)fen|ungepr|unverifiziert|nicht\s+belegt", re.I
)


def ist_echte_fundstelle(text: str | None) -> bool:
    """True nur, wenn der Text eine Quelle benennt und kein Platzhalter ist."""
    if not text or not text.strip():
        return False
    if _PLATZHALTER.search(text):
        return False
    return bool(_ORTSANGABE.search(text))


def zaehle(verbindung: psycopg.Connection) -> list[dict]:
    """Zaehlt je Tabelle. Nur SELECT; Tabellen- und Spaltennamen sind Konstanten."""
    ergebnis = []
    for tabelle, spalte in TABELLEN:
        zeilen = verbindung.execute(
            f"SELECT verifiziert, {spalte} FROM {tabelle}"  # noqa: S608 (Konstanten)
        ).fetchall()
        mit = [v for v, f in zeilen if ist_echte_fundstelle(f)]
        ergebnis.append(
            {
                "tabelle": tabelle,
                "gesamt": len(zeilen),
                "geprueft": sum(1 for v, _ in zeilen if v),
                "mit_fundstelle": len(mit),
                "geprueft_ohne_fundstelle": sum(
                    1 for v, f in zeilen if v and not ist_echte_fundstelle(f)
                ),
            }
        )
    return ergebnis


def _url() -> str:
    url = os.environ.get("DATABASE_URL")
    env = Path(__file__).resolve().parents[2] / ".env"
    if not url and env.exists():
        for z in env.read_text(encoding="utf-8").splitlines():
            z = z.strip()
            if z.startswith("DATABASE_URL="):
                url = z.split("=", 1)[1].strip()
    if not url:
        raise SystemExit("DATABASE_URL fehlt.")
    return url.replace("postgresql+psycopg://", "postgresql://")


def tabelle_text(zahlen: list[dict]) -> str:
    kopf = ("Tabelle", "gesamt", "geprüft", "mit Fundstelle", "geprüft ohne Fundstelle")
    zeilen = [kopf] + [
        (
            z["tabelle"],
            str(z["gesamt"]),
            str(z["geprueft"]),
            str(z["mit_fundstelle"]),
            str(z["geprueft_ohne_fundstelle"]),
        )
        for z in zahlen
    ]
    breiten = [max(len(r[i]) for r in zeilen) for i in range(len(kopf))]
    return "\n".join(
        "  ".join(
            c.ljust(breiten[i]) if i == 0 else c.rjust(breiten[i])
            for i, c in enumerate(r)
        )
        for r in zeilen
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    args = p.parse_args(argv)
    with psycopg.connect(_url()) as verbindung:
        zahlen = zaehle(verbindung)
    print(json.dumps(zahlen, indent=2) if args.json else tabelle_text(zahlen))
    return 0


if __name__ == "__main__":
    sys.exit(main())

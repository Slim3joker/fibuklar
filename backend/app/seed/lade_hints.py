"""Laedt die Erklaer-Hints aus hints.csv in die Datenbank.

Loescht NICHT einfach alles und schreibt neu. Eine Regel, die bereits an einer
Buchung haengt, dokumentiert, welche Erklaerung der Nutzer damals gesehen hat —
sie zu loeschen wuerde genau diese Nachvollziehbarkeit vernichten. Der
Fremdschluessel steht deshalb auf ON DELETE RESTRICT (Migration 0007) und
wuerde es ohnehin verhindern: Der Loeschversuch loeste ein UPDATE auf
buchungsposition aus, und das blockiert der Unveraenderbarkeits-Trigger.

Vorgehen stattdessen:
  - unbenutzte Regeln werden entfernt
  - benutzte Regeln werden ueber gueltig_bis beendet, nicht geloescht
  - danach kommt der aktuelle Stand neu herein

Damit ist der Lader mehrfach ausfuehrbar, ohne Daten zu verlieren.
"""
import csv
import os
import sys
from pathlib import Path

import psycopg


def _url() -> str:
    pfad = Path(__file__).resolve().parents[2] / ".env"
    if pfad.exists():
        for zeile in pfad.read_text(encoding="utf-8").splitlines():
            zeile = zeile.strip()
            if zeile and not zeile.startswith("#") and "=" in zeile:
                k, v = zeile.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL fehlt.")
    return url.replace("postgresql+psycopg://", "postgresql://")


def main() -> None:
    csv_pfad = Path(__file__).parent / "hints.csv"
    zeilen = list(csv.DictReader(csv_pfad.open(encoding="utf-8")))

    with psycopg.connect(_url()) as c:
        # Benutzte Regeln beenden statt loeschen
        beendet = c.execute(
            """
            UPDATE hint_regel SET gueltig_bis = CURRENT_DATE - 1
             WHERE gueltig_bis IS NULL
               AND id IN (SELECT DISTINCT hint_regel_id FROM buchungsposition
                           WHERE hint_regel_id IS NOT NULL)
            """
        ).rowcount

        # Unbenutzte Regeln koennen weg
        ersetzt = c.execute(
            """
            DELETE FROM hint_regel
             WHERE id NOT IN (SELECT DISTINCT hint_regel_id FROM buchungsposition
                               WHERE hint_regel_id IS NOT NULL)
            """
        ).rowcount

        for r in zeilen:
            c.execute(
                """INSERT INTO hint_regel (match_steuerschluessel, match_konto_nr,
                       match_konto_praefix, match_kontext, prioritaet, hint_kurz,
                       hint_lang_md, paragraph_referenz, verifiziert, quelle)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    r["match_steuerschluessel"] or None,
                    r["match_konto_nr"] or None,
                    r["match_konto_praefix"] or None,
                    r["match_kontext"] or None,
                    int(r["prioritaet"]),
                    r["hint_kurz"],
                    (r["hint_lang_md"] or "").replace("\\n", "\n") or None,
                    r["paragraph_referenz"] or None,
                    r["verifiziert"] == "true",
                    r["quelle"] or None,
                ),
            )
        c.commit()
        aktiv = c.execute(
            "SELECT count(*) FROM hint_regel WHERE gueltig_bis IS NULL"
        ).fetchone()[0]

    print(
        f"{aktiv} Erklaer-Regeln aktiv "
        f"({ersetzt} ersetzt, {beendet} als historisch beendet)"
    )


if __name__ == "__main__":
    main()

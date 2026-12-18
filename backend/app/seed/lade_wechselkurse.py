"""Lädt die Umsatzsteuer-Umrechnungskurse des BMF (§ 16 Abs. 6 UStG) für das
Vorjahr und das laufende Jahr aus dem Datenportal des BMF.

Anders als die übrigen Lader liest dieser keine Datei aus dem Repository: Das
BMF schreibt die Übersicht jeden Monat fort. Eine abgeschriebene CSV wäre nach
vier Wochen veraltet. Die Zahlen kommen deshalb unverändert aus der offenen
Datei des BMF, jede Zeile mit dem BMF-Schreiben ihres Monats als Fundstelle.

Ist das Datenportal nicht erreichbar, meldet der Lader das und endet trotzdem
ohne Fehler: Ein Deploy soll daran nicht scheitern. Fehlende Monate holt der
Rechner beim ersten Bedarf selbst nach.

Aufruf:  python app/seed/lade_wechselkurse.py [jahr ...]
"""
import os
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services import wechselkurse as wk  # noqa: E402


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
        print("DATABASE_URL fehlt.", file=sys.stderr)
        raise SystemExit(1)
    return url


def main(jahre: list[int]) -> None:
    db = sessionmaker(bind=create_engine(_url(), future=True), future=True)()
    try:
        for jahr in jahre:
            try:
                anzahl = wk.bmf_laden(db, jahr)
            except wk.KursFehler as e:
                db.rollback()
                print(f"Umsatzsteuer-Umrechnungskurse {jahr}: nicht geladen — {e}")
                continue
            db.commit()
            print(f"Umsatzsteuer-Umrechnungskurse {jahr}: {anzahl} Monatskurse geladen (BMF-Datenportal).")
    finally:
        db.close()


if __name__ == "__main__":
    heute = date.today().year
    main([int(a) for a in sys.argv[1:]] or [heute - 1, heute])

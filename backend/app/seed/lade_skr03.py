"""Laedt den extrahierten SKR03-Kontenrahmen in die Datenbank.

Setzt `verifiziert` bewusst konservativ:
  true  — die Bezeichnung ist unauffaellig und das Konto stammt aus einem
          Bereich, den der Spec-Review bereits belegt hat, oder die Bezeichnung
          ist kurz und eindeutig.
  false — die Bezeichnung ist auffaellig lang oder enthaelt Hinweise auf
          angehaengten Text aus dem PDF-Layout. Die Anwendung kennzeichnet
          solche Konten und schlaegt sie nicht automatisch vor.

Aufruf:  python app/seed/lade_skr03.py
"""
import csv
import os
import re
import sys
from pathlib import Path

import psycopg

# Ab dieser Laenge ist eine Bezeichnung verdaechtig. Echte SKR03-Bezeichnungen
# koennen lang sein, aber jenseits davon haengt fast immer eine Gruppen-
# ueberschrift oder ein Folgekonto mit dran.
VERDAECHTIG_AB = 120

# Konten, deren Bedeutung im Spec-Review unabhaengig belegt wurde.
BELEGT = {
    "1200", "1571", "1576", "1577", "1771", "1776", "1787",
    "3125", "4650", "4654", "8125", "8300", "8315", "8320", "8337", "8400",
}

# Konten, die Zahlungsmittel fuehren: Kasse und Guthaben bei Kreditinstituten.
# Eine Buchung ueber eines davon ist eine Zahlung — die UStVA ordnet bei
# Ist-Besteuerung danach zu (§ 13 Abs. 1 Nr. 1b UStG, Migration 0035).
#
# Bewusst NICHT dabei:
#   1290/1295 — Finanzmittelanlagen und Verbindlichkeiten gegenueber
#               Kreditinstituten, kein Zahlungsverkehr.
#   1300–1357 — Wechsel und Wertpapiere.
#   1360      — Geldtransit: Geld zwischen zwei eigenen Konten. Ein Erloes
#               dagegen ist ungewoehnlich, und der Tag, an dem er gebucht
#               wird, muss nicht der Tag der Vereinnahmung sein.
#   1390      — „Verrechnungskonto Ist-Versteuerung": DATEVs Weg ueber offene
#               Posten, den FibuKlar nicht geht.
# Was fehlt, faellt auf: Die UStVA benennt jede Umsatzbuchung ohne Geldkonto.
GELDKONTEN = (
    "1000", "1010", "1020",                  # Kasse, Nebenkassen
    "1100", "1110", "1120", "1130",          # Postbank
    "1190", "1195",                          # LZB- und Bundesbankguthaben
    "1200", "1210", "1220", "1230", "1240", "1250",  # Bank
)


def geldkonten_setzen(conn) -> int:
    """Setzt `konto.geldkonto` fuer den Standard-Kontenrahmen.

    Getrennt vom INSERT, weil der mit ON CONFLICT DO NOTHING bestehende
    Konten nie wieder anfasst — eine Datenbank, die vor Migration 0035 geladen
    wurde, bekaeme das Kennzeichen sonst nie. In beide Richtungen gesetzt,
    damit ein aus der Liste gestrichenes Konto auch wirklich herausfaellt.
    """
    return conn.execute(
        "UPDATE konto SET geldkonto = (nummer = ANY(%s))"
        " WHERE mandant_id IS NULL AND geldkonto <> (nummer = ANY(%s))",
        (list(GELDKONTEN), list(GELDKONTEN)),
    ).rowcount


def _lade_env() -> str:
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


def ist_sauber(bezeichnung: str, nummer: str) -> bool:
    if nummer in BELEGT:
        return True
    if len(bezeichnung) > VERDAECHTIG_AB:
        return False
    # Eine eingebettete zweite Kontonummer heisst: Folgekonto verschmolzen
    if re.search(r"\b\d{4}\b", bezeichnung):
        return False
    return True


def main() -> None:
    url = _lade_env()
    csv_pfad = Path(__file__).parent / "skr03_konten.csv"
    if not csv_pfad.exists():
        sys.exit(f"{csv_pfad} fehlt — zuerst extrahiere_skr03.py laufen lassen.")

    zeilen = list(csv.DictReader(csv_pfad.open(encoding="utf-8")))
    geladen = sauber = 0

    with psycopg.connect(url) as conn:
        for r in zeilen:
            ok = ist_sauber(r["bezeichnung"], r["nummer"])
            conn.execute(
                """
                INSERT INTO konto (mandant_id, nummer, bezeichnung, art, herkunft,
                                   verifiziert, quelle, bereich_bis)
                VALUES (NULL, %s, %s, %s, 'SKR03_SEED', %s, %s, %s)
                ON CONFLICT (nummer) WHERE mandant_id IS NULL DO NOTHING
                """,
                (
                    r["nummer"],
                    r["bezeichnung"][:500],
                    r["art"],
                    ok,
                    r["quelle"],
                    r["bereich_bis"] or None,
                ),
            )
            geladen += 1
            sauber += 1 if ok else 0
        geaendert = geldkonten_setzen(conn)
        conn.commit()

        gesamt = conn.execute("SELECT count(*) FROM konto").fetchone()[0]
        offen = conn.execute("SELECT count(*) FROM konto WHERE NOT verifiziert").fetchone()[0]
        # Ein Tippfehler in GELDKONTEN setzte still nichts — das Konto
        # fehlte dann ohne Spur. Deshalb nachzaehlen.
        geld = conn.execute(
            "SELECT count(*) FROM konto WHERE mandant_id IS NULL AND geldkonto"
        ).fetchone()[0]
        if geld != len(GELDKONTEN):
            sys.exit(
                f"Geldkonten: {geld} gekennzeichnet, {len(GELDKONTEN)} erwartet — "
                "mindestens ein Eintrag in GELDKONTEN fehlt im Kontenrahmen."
            )

    print(f"Verarbeitet: {geladen} Zeilen")
    print(f"Geldkonten: {geld} (in diesem Lauf geändert: {geaendert})")
    print(f"In der Datenbank: {gesamt} Konten, davon {offen} noch zu pruefen")
    print(f"Als unauffaellig eingestuft: {sauber}")


if __name__ == "__main__":
    main()

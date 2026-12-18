"""Laedt die Abzugsregeln fuer Bewirtung und Geschenke (S6.14).

Jede Zeile verweist auf ein Konto fuer den abziehbaren und — ausser bei der
Mitarbeiterbewirtung — eines fuer den nicht abziehbaren Teil. Der Lader prueft,
dass es die Konten im Kontenrahmen gibt, und bricht sonst ab: Eine erfundene
Kontonummer faellt sonst erst beim ersten Geschenk auf.

Geladen wird ausnahmslos mit `verifiziert = FALSE`: Prozentsaetze, Freigrenzen,
Geltungszeitraeume und Konten sind nicht gegen Gesetz, DATEV und die amtliche
Anleitung geprueft.

Aufruf:  python app/seed/lade_abzugsregel.py
"""
import csv
import os
import sys
from pathlib import Path

import psycopg

CSV_DATEI = Path(__file__).parent / "abzugsregel.csv"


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
        print("DATABASE_URL fehlt.", file=sys.stderr)
        raise SystemExit(1)
    return url.replace("postgresql+psycopg://", "postgresql://")


def _leer(wert: str) -> str | None:
    wert = wert.strip()
    return wert or None


def lesen(pfad: Path = CSV_DATEI) -> list[dict]:
    regeln: list[dict] = []
    with pfad.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] != "REGEL":
                continue
            regel = {
                "art": z[1],
                "bezeichnung": z[2],
                "gueltig_ab": z[3],
                "gueltig_bis": _leer(z[4]),
                "abziehbar_prozent": _leer(z[5]),
                "freigrenze": _leer(z[6]),
                "konto_abziehbar": z[7],
                "konto_nicht_abziehbar": _leer(z[8]),
                "paragraph": z[9],
                "rechtsgrundlage": z[10],
                "fundstelle": z[11],
                "erlaeuterung": _leer(z[12]) if len(z) > 12 else None,
            }
            if regel["abziehbar_prozent"] is None and regel["freigrenze"] is None:
                raise SystemExit(
                    f"Regel {regel['art']} ab {regel['gueltig_ab']}: weder "
                    "Prozentsatz noch Freigrenze — so ist nichts zu rechnen."
                )
            regeln.append(regel)
    return regeln


def main() -> None:
    url = _lade_env()
    regeln = lesen()

    with psycopg.connect(url) as verbindung:
        with verbindung.cursor() as cur:
            genannt = set()
            for r in regeln:
                genannt.add(r["konto_abziehbar"])
                if r["konto_nicht_abziehbar"]:
                    genannt.add(r["konto_nicht_abziehbar"])
            cur.execute(
                "SELECT nummer FROM konto WHERE mandant_id IS NULL"
                "   AND nummer = ANY(%s)",
                (list(genannt),),
            )
            vorhanden = {r[0] for r in cur.fetchall()}
            fehlend = sorted(genannt - vorhanden)
            if fehlend:
                raise SystemExit(
                    "Diese Konten stehen in abzugsregel.csv, gibt es im "
                    f"Kontenrahmen aber nicht: {', '.join(fehlend)}"
                )

            cur.execute("DELETE FROM abzugsregel")
            for r in regeln:
                cur.execute(
                    """
                    INSERT INTO abzugsregel
                        (art, bezeichnung, gueltig_ab, gueltig_bis, abziehbar_prozent,
                         freigrenze, konto_abziehbar, konto_nicht_abziehbar, paragraph,
                         rechtsgrundlage, fundstelle, erlaeuterung, verifiziert)
                    VALUES (%(art)s, %(bezeichnung)s, %(gueltig_ab)s, %(gueltig_bis)s,
                            %(abziehbar_prozent)s, %(freigrenze)s, %(konto_abziehbar)s,
                            %(konto_nicht_abziehbar)s, %(paragraph)s,
                            %(rechtsgrundlage)s, %(fundstelle)s, %(erlaeuterung)s,
                            FALSE)
                    """,
                    r,
                )
        verbindung.commit()

    print(f"{len(regeln)} Abzugsregeln geladen — alle unverifiziert.")


if __name__ == "__main__":
    main()

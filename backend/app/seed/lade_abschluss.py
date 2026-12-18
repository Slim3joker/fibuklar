"""Laedt die Konfiguration der Abschlussbuchungen ohne Zahlungsfluss (S6.13).

Jede Zeile verweist auf ein Aufwands- und ein Gegenkonto. Der Lader prueft, dass
es beide im Kontenrahmen wirklich gibt, und bricht sonst ab — eine erfundene
Kontonummer faellt sonst erst beim ersten Buchen auf, also bei jemandem, der
gerade seinen Jahresabschluss macht.

Geladen wird ausnahmslos mit `verifiziert = FALSE`: Betraege, Konten und
Formularzeilen sind nicht gegen DATEV und das amtliche Formular geprueft.

Aufruf:  python app/seed/lade_abschluss.py
"""
import csv
import os
import sys
from pathlib import Path

import psycopg

CSV_DATEI = Path(__file__).parent / "abschluss_pauschale.csv"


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


def main() -> None:
    url = _lade_env()

    pauschalen: list[dict] = []
    with CSV_DATEI.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] != "PAUSCHALE":
                continue
            pauschalen.append(
                {
                    "art": z[1],
                    "bezeichnung": z[2],
                    "gueltig_ab": z[3],
                    "gueltig_bis": _leer(z[4]),
                    "betrag_pro_tag": _leer(z[5]),
                    "hoechstbetrag": _leer(z[6]),
                    "aufwandskonto": z[7],
                    "gegenkonto": z[8],
                    "eur_zeile": z[9],
                    "paragraph": z[10],
                    "rechtsgrundlage": z[11],
                    "fundstelle": z[12],
                    "erlaeuterung": _leer(z[13]) if len(z) > 13 else None,
                }
            )

    with psycopg.connect(url) as verbindung:
        with verbindung.cursor() as cur:
            # Erst pruefen, dann schreiben. Eine falsche Kontonummer soll hier
            # scheitern und nicht spaeter beim Buchen.
            genannt = set()
            for p in pauschalen:
                genannt |= {p["aufwandskonto"], p["gegenkonto"]}
            cur.execute(
                "SELECT nummer FROM konto WHERE mandant_id IS NULL"
                "   AND nummer = ANY(%s)",
                (list(genannt),),
            )
            vorhanden = {r[0] for r in cur.fetchall()}
            fehlend = sorted(genannt - vorhanden)
            if fehlend:
                raise SystemExit(
                    "Diese Konten stehen in abschluss_pauschale.csv, gibt es im "
                    f"Kontenrahmen aber nicht: {', '.join(fehlend)}"
                )

            cur.execute("DELETE FROM abschluss_pauschale")
            for p in pauschalen:
                cur.execute(
                    """
                    INSERT INTO abschluss_pauschale
                        (art, bezeichnung, gueltig_ab, gueltig_bis, betrag_pro_tag,
                         hoechstbetrag, aufwandskonto, gegenkonto, eur_zeile,
                         paragraph, rechtsgrundlage, fundstelle, erlaeuterung,
                         verifiziert)
                    VALUES (%(art)s, %(bezeichnung)s, %(gueltig_ab)s, %(gueltig_bis)s,
                            %(betrag_pro_tag)s, %(hoechstbetrag)s, %(aufwandskonto)s,
                            %(gegenkonto)s, %(eur_zeile)s, %(paragraph)s,
                            %(rechtsgrundlage)s, %(fundstelle)s, %(erlaeuterung)s,
                            FALSE)
                    """,
                    p,
                )
        verbindung.commit()

    print(
        f"{len(pauschalen)} Abschluss-Pauschalen geladen — alle unverifiziert."
    )


if __name__ == "__main__":
    main()

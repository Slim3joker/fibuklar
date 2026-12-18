"""Laedt Wertgrenzen, Abschreibungsmethoden und Nutzungsdauern.

Jede Zeile verweist auf Konten. Der Lader prueft, dass es die Konten im
Kontenrahmen wirklich gibt, und bricht sonst ab. Eine erfundene Kontonummer
faellt sonst erst beim ersten AfA-Lauf auf — also fruehestens am Jahresende,
und dann bei jemandem, der gerade seine Steuererklaerung machen will.

Aufruf:  python app/seed/lade_afa.py
"""
import csv
import os
import sys
from pathlib import Path

import psycopg

CSV_DATEI = Path(__file__).parent / "afa_stammdaten.csv"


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

    grenzen: list[tuple] = []
    methoden: list[dict] = []
    dauern: list[dict] = []

    with CSV_DATEI.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] == "GRENZE":
                grenzen.append((z[1], z[2], z[3], _leer(z[4]), z[5]))
            elif z[0] == "METHODE":
                methoden.append(
                    {
                        "schluessel": z[1],
                        "bezeichnung": z[2],
                        "pro_rata": z[3].strip() == "ja",
                        "dauer_jahre": int(z[4]) if _leer(z[4]) else None,
                        "aufwandskonto": z[5],
                        "anlagekonto": _leer(z[6]),
                        "verzeichnispflicht": z[7].strip() == "ja",
                        "reihenfolge": int(z[8]),
                        "rechtsgrundlage": z[9],
                        "erlaeuterung": _leer(z[10]) if len(z) > 10 else None,
                        # Optional, Spalte 12: Fundstelle der Pruefung (URL und
                        # Abschnitt). Leer = nicht belegt (Migration 0050).
                        "fundstelle": _leer(z[11]) if len(z) > 11 else None,
                    }
                )
            elif z[0] == "ND":
                dauern.append(
                    {
                        "stichwort": z[1],
                        "jahre": int(z[2]),
                        "anlagekonto": _leer(z[3]),
                        "aufwandskonto": _leer(z[4]),
                        "fundstelle": z[5],
                    }
                )

    with psycopg.connect(url) as verbindung:
        with verbindung.cursor() as cur:
            # Erst pruefen, dann schreiben. Eine falsche Kontonummer soll
            # hier scheitern und nicht spaeter im AfA-Lauf.
            genannt = {m["aufwandskonto"] for m in methoden}
            genannt |= {m["anlagekonto"] for m in methoden if m["anlagekonto"]}
            for d in dauern:
                genannt |= {k for k in (d["anlagekonto"], d["aufwandskonto"]) if k}

            cur.execute(
                "SELECT nummer FROM konto WHERE mandant_id IS NULL"
                "   AND nummer = ANY(%s)",
                (list(genannt),),
            )
            vorhanden = {r[0] for r in cur.fetchall()}
            fehlend = sorted(genannt - vorhanden)
            if fehlend:
                raise SystemExit(
                    "Diese Konten stehen in afa_stammdaten.csv, gibt es im "
                    f"Kontenrahmen aber nicht: {', '.join(fehlend)}"
                )

            cur.execute("DELETE FROM afa_grenze")
            for schluessel, betrag, ab, bis, grundlage in grenzen:
                cur.execute(
                    "INSERT INTO afa_grenze (schluessel, betrag, gueltig_ab,"
                    " gueltig_bis, rechtsgrundlage, verifiziert, quelle)"
                    " VALUES (%s, %s, %s, %s, %s, FALSE, 'afa_stammdaten.csv')",
                    (schluessel, betrag, ab, bis, grundlage),
                )

            for m in methoden:
                cur.execute(
                    """
                    INSERT INTO afa_methode
                        (schluessel, bezeichnung, erlaeuterung, pro_rata, dauer_jahre,
                         aufwandskonto, anlagekonto, verzeichnispflicht, reihenfolge,
                         rechtsgrundlage, verifiziert, fundstelle)
                    VALUES (%(schluessel)s, %(bezeichnung)s, %(erlaeuterung)s,
                            %(pro_rata)s, %(dauer_jahre)s, %(aufwandskonto)s,
                            %(anlagekonto)s, %(verzeichnispflicht)s, %(reihenfolge)s,
                            %(rechtsgrundlage)s, FALSE, %(fundstelle)s)
                    ON CONFLICT (schluessel) DO UPDATE SET
                        bezeichnung        = EXCLUDED.bezeichnung,
                        erlaeuterung       = EXCLUDED.erlaeuterung,
                        pro_rata           = EXCLUDED.pro_rata,
                        dauer_jahre        = EXCLUDED.dauer_jahre,
                        aufwandskonto      = EXCLUDED.aufwandskonto,
                        anlagekonto        = EXCLUDED.anlagekonto,
                        verzeichnispflicht = EXCLUDED.verzeichnispflicht,
                        reihenfolge        = EXCLUDED.reihenfolge,
                        rechtsgrundlage    = EXCLUDED.rechtsgrundlage,
                        fundstelle         = EXCLUDED.fundstelle
                    """,
                    m,
                )

            cur.execute("DELETE FROM afa_nutzungsdauer")
            for d in dauern:
                cur.execute(
                    "INSERT INTO afa_nutzungsdauer (stichwort, jahre, anlagekonto,"
                    " aufwandskonto, fundstelle, verifiziert)"
                    " VALUES (%(stichwort)s, %(jahre)s, %(anlagekonto)s,"
                    " %(aufwandskonto)s, %(fundstelle)s, FALSE)",
                    d,
                )
        verbindung.commit()

    print(
        f"{len(grenzen)} Wertgrenzen, {len(methoden)} Methoden, "
        f"{len(dauern)} Nutzungsdauern geladen — alle unverifiziert."
    )


if __name__ == "__main__":
    main()

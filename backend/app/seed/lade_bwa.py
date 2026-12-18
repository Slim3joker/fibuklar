"""Laedt die BWA-Gliederung und berichtigt die Erfolgswirksamkeit der Konten.

Zwei Aufgaben, die zusammengehoeren:

1. Die Gruppen und Kontenbereiche aus `bwa_gliederung.csv` einspielen und
   `konto.bwa_position` daraus setzen.

2. `konto.art` fuer die Klassen 2 und 3 berichtigen. Der SKR03-Extraktor
   ordnet die Art nach der ersten Ziffer zu, und das ist fuer eine
   Erfolgsrechnung zu grob: Klasse 3 (Wareneingang, 117 Konten) und Klasse 2
   (neutrale Aufwendungen und Ertraege, 231 Konten) landeten beide auf
   NEUTRAL. Der Wareneinsatz — die wichtigste Kostenposition eines Haendlers
   ueberhaupt — waere damit in jeder Auswertung schlicht nicht vorgekommen.

   Berichtigt wird nach Kontenbereichen, die aus dem geladenen Kontenrahmen
   abgelesen sind (siehe Kommentar bei BEREICHE_ART). Konten ausserhalb
   dieser Bereiche bleiben NEUTRAL — lieber nicht eingeordnet als falsch
   eingeordnet.

Aufruf:  python app/seed/lade_bwa.py
"""
import csv
import os
import sys
from pathlib import Path

import psycopg

CSV_DATEI = Path(__file__).parent / "bwa_gliederung.csv"

# Berichtigung der Kontenart. Abgelesen aus dem geladenen SKR03:
#
#   2000-2499  Aufwendungen (periodenfremd, Zinsen, Steuern vom Einkommen,
#              sonstige Aufwendungen, Forderungsverluste)
#   2500-2799  Ertraege (betriebsfremde und periodenfremde Ertraege,
#              Beteiligungs- und Zinsertraege, neutrale Ertraege)
#   2800-2999  Ruecklagen, Gewinnvortrag, kalkulatorische Kosten -> NEUTRAL,
#              das sind keine Aufwendungen im Sinne der Erfolgsrechnung
#   3000-3949  Einkauf und Wareneingang -> AUFWAND
#   3950-3969  Bestandsveraenderungen -> ERTRAG (koennen negativ werden,
#              das regelt Soll/Haben)
#   3970-3989  Bestaende -> AKTIV, das ist Vermoegen und kein Aufwand
#   3990-3999  Verrechnete Stoffkosten -> NEUTRAL (Gegenkonto)
BEREICHE_ART = [
    ("2000", "2499", "AUFWAND"),
    ("2500", "2799", "ERTRAG"),
    ("3000", "3949", "AUFWAND"),
    ("3950", "3969", "ERTRAG"),
    ("3970", "3989", "AKTIV"),
]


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
    # SQLAlchemy will den Treiber im Schema ("postgresql+psycopg://"),
    # psycopg selbst versteht ihn nicht.
    return url.replace("postgresql+psycopg://", "postgresql://")


def _lies_csv() -> tuple[list[dict], list[dict]]:
    gruppen: list[dict] = []
    bereiche: list[dict] = []
    with CSV_DATEI.open(encoding="utf-8") as f:
        for zeile in csv.reader(
            (z for z in f if z.strip() and not z.startswith("#")), delimiter=";"
        ):
            if not zeile or zeile[0] == "art":
                continue
            if zeile[0] == "GRUPPE":
                gruppen.append(
                    {
                        "schluessel": zeile[1],
                        "bezeichnung": zeile[2],
                        "art": zeile[3],
                        "stufe": zeile[4],
                        "reihenfolge": int(zeile[5]),
                        "erlaeuterung": (zeile[6] or None) if len(zeile) > 6 else None,
                    }
                )
            elif zeile[0] == "BEREICH":
                bereiche.append(
                    {
                        "gruppe": zeile[1],
                        "von": zeile[2],
                        "bis": zeile[3],
                        "verifiziert": len(zeile) > 4 and zeile[4].strip() == "ja",
                    }
                )
    return gruppen, bereiche


def _pruefe_ueberschneidung(bereiche: list[dict]) -> None:
    """Bricht ab, wenn sich zwei Bereiche ueberschneiden.

    Ohne diese Pruefung landet ein Konto in zwei Gruppen und die BWA zaehlt
    seinen Betrag doppelt. Das faellt beim Lesen nicht auf — die Kaskade
    sieht plausibel aus, nur das Ergebnis stimmt nicht. Deshalb hier, an der
    Stelle, an der die Zuordnung entsteht.
    """
    sortiert = sorted(bereiche, key=lambda b: (len(b["von"]), b["von"]))
    for links, rechts in zip(sortiert, sortiert[1:]):
        if len(links["von"]) != len(rechts["von"]):
            continue
        if rechts["von"] <= links["bis"]:
            raise SystemExit(
                f"Bereiche ueberschneiden sich: {links['gruppe']} "
                f"({links['von']}-{links['bis']}) und {rechts['gruppe']} "
                f"({rechts['von']}-{rechts['bis']}). "
                "Ein Konto wuerde doppelt gezaehlt."
            )


def main() -> None:
    url = _lade_env()
    gruppen, bereiche = _lies_csv()
    _pruefe_ueberschneidung(bereiche)

    with psycopg.connect(url) as verbindung:
        with verbindung.cursor() as cur:
            # Gruppen: einfuegen oder aktualisieren. Die Reihenfolge ist
            # eindeutig, deshalb erst leeren — sonst kollidiert eine
            # verschobene Gruppe mit ihrer eigenen alten Position.
            cur.execute("DELETE FROM bwa_bereich")
            cur.execute("UPDATE bwa_gruppe SET reihenfolge = -reihenfolge")
            for g in gruppen:
                cur.execute(
                    """
                    INSERT INTO bwa_gruppe
                        (schluessel, bezeichnung, art, stufe, reihenfolge,
                         erlaeuterung, verifiziert, quelle)
                    VALUES (%(schluessel)s, %(bezeichnung)s, %(art)s, %(stufe)s,
                            %(reihenfolge)s, %(erlaeuterung)s, FALSE,
                            'FibuKlar-Gliederung, aus dem SKR03-Kontenrahmen abgeleitet')
                    ON CONFLICT (schluessel) DO UPDATE SET
                        bezeichnung  = EXCLUDED.bezeichnung,
                        art          = EXCLUDED.art,
                        stufe        = EXCLUDED.stufe,
                        reihenfolge  = EXCLUDED.reihenfolge,
                        erlaeuterung = EXCLUDED.erlaeuterung
                    """,
                    g,
                )
            cur.execute("DELETE FROM bwa_gruppe WHERE reihenfolge < 0")

            for b in bereiche:
                cur.execute(
                    """
                    INSERT INTO bwa_bereich (gruppe, von, bis, verifiziert, quelle)
                    VALUES (%(gruppe)s, %(von)s, %(bis)s, %(verifiziert)s,
                            'aus dem SKR03-Kontenrahmen abgeleitet')
                    """,
                    b,
                )

            # Kontenart berichtigen — nur dort, wo sie nachweislich zu grob war.
            berichtigt = 0
            for von, bis, art in BEREICHE_ART:
                cur.execute(
                    """
                    UPDATE konto SET art = %s
                     WHERE length(nummer) = length(%s)
                       AND nummer BETWEEN %s AND %s
                       AND art <> %s
                    """,
                    (art, von, von, bis, art),
                )
                berichtigt += cur.rowcount

            # bwa_position aus den Bereichen setzen.
            cur.execute("UPDATE konto SET bwa_position = NULL")
            cur.execute(
                """
                UPDATE konto k SET bwa_position = b.gruppe
                  FROM bwa_bereich b
                 WHERE length(k.nummer) = length(b.von)
                   AND k.nummer BETWEEN b.von AND b.bis
                """
            )

            cur.execute(
                "SELECT count(*) FROM konto WHERE bwa_position IS NOT NULL"
            )
            zugeordnet = cur.fetchone()[0]
            cur.execute(
                "SELECT count(*) FROM konto"
                " WHERE art IN ('ERTRAG','AUFWAND') AND bwa_position IS NULL"
            )
            offen = cur.fetchone()[0]

        verbindung.commit()

    print(f"{len(gruppen)} Gruppen, {len(bereiche)} Bereiche geladen.")
    print(f"{berichtigt} Konten in ihrer Art berichtigt.")
    print(f"{zugeordnet} Konten einer BWA-Gruppe zugeordnet.")
    if offen:
        print(
            f"HINWEIS: {offen} Erfolgskonten haben noch keine Gruppe. "
            "Sie erscheinen in der Auswertung unter 'noch nicht zugeordnet' "
            "und gehen nicht verloren."
        )


if __name__ == "__main__":
    main()

"""Laedt die Kategorien in Alltagssprache.

Die Kategorien sind eine Anzeigeebene ueber dem Kontenrahmen: „Buerobedarf"
statt 4930. Dieser Lader prueft vor dem Schreiben, dass die Uebersetzung
ueberhaupt stimmen kann — geraten wird nichts, aber falsch zeigen kann sie
trotzdem:

1. **Das Konto muss im geladenen SKR03 existieren.** Eine Kategorie, die auf
   ein Konto zeigt, das es nicht gibt, faellt sonst erst beim Buchen auf — und
   dann mit „Konto 4931 gibt es im SKR03 nicht" statt mit einem Hinweis auf
   die Kategorie.
2. **Die Kontoart muss zur Richtung passen.** Eine Ausgabe auf ein
   Ertragskonto waere ein Vorzeichenfehler, der sich durch die ganze EUeR
   zieht: Der Betrag stuende auf der falschen Seite und der Gewinn waere um
   das Doppelte daneben.
3. **Ein Steuerschluessel darf nur bei Erloesen stehen** und muss hinterlegt
   sein. Bei Ausgaben steht der Steuersatz auf der Rechnung des Lieferanten,
   nicht an der Art der Ausgabe.
4. **Kein Konto in zwei Kategorien derselben Richtung.** Sonst haette der
   Nutzer zwei Eintraege zur Auswahl, die dasselbe tun, und keinen Anhalt,
   welchen er nehmen soll.

Alles wird als `verifiziert = false` geschrieben. Die Zuordnung ist eine
Entscheidung, keine belegte Tatsache — siehe Kopf der CSV.

Aufruf:  python app/seed/lade_kategorien.py
"""
from __future__ import annotations

import csv
import os
import sys
from collections import defaultdict
from pathlib import Path

import psycopg

# Welche Kontoart zu welcher Richtung passt. NEUTRAL sind die Bestandskonten —
# Bank und Kasse.
ERWARTETE_ART = {
    "AUSGABE": {"AUFWAND"},
    "EINNAHME": {"ERTRAG"},
    "ZAHLUNGSWEG": {"NEUTRAL"},
}

SPALTEN = [
    "schluessel", "bezeichnung", "erlaeuterung", "richtung", "konto_nr",
    "steuerschluessel_vorschlag", "suchbegriffe", "reihenfolge", "quelle",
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
        sys.exit("DATABASE_URL fehlt.")
    return url.replace("postgresql+psycopg://", "postgresql://")


def csv_lesen(pfad: Path) -> list[dict]:
    """Liest die Kategoriendatei und ueberspringt Kommentar- und Leerzeilen."""
    zeilen = [
        z
        for z in pfad.read_text(encoding="utf-8").splitlines()
        if z.strip() and not z.startswith("#")
    ]
    return [
        {k: (v or "").strip() for k, v in r.items() if k}
        for r in csv.DictReader(zeilen, delimiter=";")
    ]


def pruefe(
    zeilen: list[dict], konten: dict[str, str], schluessel: set[str]
) -> list[str]:
    """Alle Pruefungen auf einmal. Gibt die Beanstandungen zurueck."""
    beanstandungen: list[str] = []
    je_richtung: dict[tuple[str, str], list[str]] = defaultdict(list)

    for r in zeilen:
        name = r.get("schluessel") or "(ohne Schluessel)"
        richtung = r.get("richtung", "")
        konto = r.get("konto_nr", "")

        if richtung not in ERWARTETE_ART:
            beanstandungen.append(f"{name}: unbekannte Richtung {richtung!r}.")
            continue

        art = konten.get(konto)
        if art is None:
            beanstandungen.append(
                f"{name}: Konto {konto} gibt es im geladenen SKR03 nicht. "
                "Erst lade_skr03.py laufen lassen, oder die Nummer berichtigen."
            )
        elif art not in ERWARTETE_ART[richtung]:
            beanstandungen.append(
                f"{name}: Konto {konto} ist ein {art}-Konto, die Kategorie ist "
                f"aber als {richtung} angelegt. Der Betrag stünde auf der "
                "falschen Seite und der Gewinn wäre um das Doppelte daneben."
            )

        vorschlag = r.get("steuerschluessel_vorschlag") or ""
        if vorschlag and richtung != "EINNAHME":
            beanstandungen.append(
                f"{name}: Steuerschlüssel {vorschlag} an einer {richtung}. Bei "
                "Ausgaben steht der Steuersatz auf der Rechnung des Lieferanten, "
                "nicht an der Art der Ausgabe."
            )
        elif vorschlag and vorschlag not in schluessel:
            beanstandungen.append(
                f"{name}: Steuerschlüssel {vorschlag} ist nicht hinterlegt. "
                "Erst lade_steuerschluessel.py laufen lassen."
            )

        je_richtung[(richtung, konto)].append(name)

    for (richtung, konto), namen in sorted(je_richtung.items()):
        if len(namen) > 1:
            beanstandungen.append(
                f"Konto {konto} steht in mehreren {richtung}-Kategorien: "
                f"{', '.join(sorted(namen))}. Der Nutzer hätte zwei Einträge zur "
                "Auswahl, die dasselbe tun."
            )
    return beanstandungen


def main() -> None:
    url = _lade_env()
    pfad = Path(__file__).parent / "kategorien.csv"
    zeilen = csv_lesen(pfad)
    if not zeilen:
        sys.exit(f"{pfad} enthaelt keine Kategorien.")

    with psycopg.connect(url) as conn:
        konten = {
            z[0]: z[1]
            for z in conn.execute(
                "SELECT nummer, art FROM konto WHERE mandant_id IS NULL"
            ).fetchall()
        }
        schluessel = {
            z[0]
            for z in conn.execute("SELECT DISTINCT schluessel FROM steuerschluessel").fetchall()
        }

        beanstandungen = pruefe(zeilen, konten, schluessel)
        if beanstandungen:
            print("Nicht geladen. Die Kategorien passen nicht zum Kontenrahmen:\n")
            for b in beanstandungen:
                print(f"  - {b}")
            sys.exit(1)

        # Vollstaendig ersetzen: Die Kategorien sind eine Anzeigeebene ohne
        # Fremdschluessel von aussen. Ein Teilabgleich waere umstaendlicher und
        # wuerde entfernte Eintraege stehen lassen.
        conn.execute("DELETE FROM kategorie")
        for r in zeilen:
            conn.execute(
                """
                INSERT INTO kategorie (schluessel, bezeichnung, erlaeuterung,
                    richtung, konto_nr, steuerschluessel_vorschlag, suchbegriffe,
                    reihenfolge, verifiziert, quelle)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,FALSE,%s)
                """,
                (
                    r["schluessel"],
                    r["bezeichnung"],
                    r.get("erlaeuterung") or None,
                    r["richtung"],
                    r["konto_nr"],
                    r.get("steuerschluessel_vorschlag") or None,
                    r.get("suchbegriffe") or None,
                    int(r.get("reihenfolge") or 100),
                    r.get("quelle") or None,
                ),
            )
        conn.commit()

        je_richtung = conn.execute(
            "SELECT richtung, count(*) FROM kategorie GROUP BY richtung ORDER BY richtung"
        ).fetchall()

    print(f"{len(zeilen)} Kategorien geladen — alle unverifiziert.")
    for richtung, anzahl in je_richtung:
        print(f"  {richtung:<12} {anzahl}")
    print(
        "\nDie Zuordnung Kategorie -> Konto ist eine Entscheidung, keine belegte "
        "Tatsache.\nDie Oberflaeche kennzeichnet das."
    )


if __name__ == "__main__":
    main()

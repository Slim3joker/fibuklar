"""Laedt einen Formularjahrgang der Anlage EÜR.

Prueft dabei zweierlei, bevor irgendetwas geschrieben wird:

1. **Ueberschneidungsfreiheit.** Landet ein Konto in zwei Zeilen, zaehlt das
   Formular seinen Betrag doppelt — und die Summe sieht dabei plausibel aus.
   Geprueft wird je Quelle und Richtung: Dass dasselbe Umsatzsteuerkonto in
   Zeile 18 (Erstattung, Haben) und Zeile 58 (Zahlung, Soll) vorkommt, ist
   kein Fehler, sondern der Sinn der Sache.

2. **Vollstaendigkeit.** Erfolgskonten ohne Zuordnung erscheinen in keiner
   Zeile. Der Lader zaehlt sie und nennt sie beim Namen; die Auswertung
   fuehrt sie spaeter als eigenen Block.

3. **Lueckenlosigkeit zugesicherter Bereiche.** Der Ueberschneidungscheck
   verhindert, dass ein Konto DOPPELT zaehlt; dieser Check verhindert das
   Gegenstueck, dass ein Konto durch das Aufschneiden eines Bereichs STILL
   herausfaellt. Ein per LUECKENLOS zugesicherter Kontenbereich muss jedes
   Erfolgskonto entweder einer Zeile zuordnen (MAP) oder ausdruecklich als
   bewusste Luecke deklarieren (LUECKE) — sonst bricht der Lader ab. Bereiche
   ohne diese Zusicherung bleiben aussen vor.

Aufruf:  python app/seed/lade_eur.py [jahr]

Ohne Jahr werden ALLE Jahrgaenge geladen, fuer die es eine Datei
`eur_<jahr>.csv` gibt. So holt das Deploy-Skript einen neuen Formularjahrgang
mit, ohne dass jemand an einen zusaetzlichen Aufruf denken muss.
"""
from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

import psycopg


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


BESTEUERUNGSARTEN = ("KLEINUNTERNEHMER", "REGELBESTEUERUNG")


def _deckt(nr: str, bereiche: list[dict]) -> bool:
    """Liegt die Kontonummer in einem der Bereiche? Verglichen wird nur bei
    gleicher Stellenzahl — genau wie in der Auswertung, damit ein vierstelliges
    Konto nicht in einen dreistelligen Bereich rutscht."""
    return any(
        len(b["von_konto"]) == len(nr) and b["von_konto"] <= nr <= b["bis_konto"]
        for b in bereiche
    )


def _pruefe_ueberschneidung(mappings: list[dict]) -> None:
    """Bricht ab, wenn zwei Zuordnungen dasselbe Konto in dieselbe Richtung
    ziehen. Getrennt nach Quelle und Richtung — dieselbe Kontonummer in zwei
    Richtungen ist erlaubt und bei der Umsatzsteuer sogar noetig.

    Geprueft wird **je Besteuerungswelt**, nicht ueber alle Zuordnungen
    zusammen. Zeile 12 und Zeile 15 tragen absichtlich dieselben Erloeskonten;
    sie koennen sich nicht ueberschneiden, weil nie beide Filter zugleich
    zutreffen. Wuerde stumpf ueber alle Zeilen geprueft, liesse sich die
    Korrektur ueberhaupt nicht laden — und wuerde die Welt ignoriert, bliebe
    eine echte Dopplung innerhalb einer Welt unentdeckt.
    """
    for art in BESTEUERUNGSARTEN:
        gilt = [
            m
            for m in mappings
            if m.get("besteuerungsart_filter") in (None, art)
        ]
        nach_art: dict[tuple, list[dict]] = {}
        for m in gilt:
            nach_art.setdefault(
                (m["quelle"], m["richtung"], len(m["von_konto"])), []
            ).append(m)

        for (quelle, richtung, _), gruppe in nach_art.items():
            sortiert = sorted(gruppe, key=lambda m: m["von_konto"])
            for links, rechts in zip(sortiert, sortiert[1:]):
                if rechts["von_konto"] <= links["bis_konto"]:
                    raise SystemExit(
                        f"Zuordnungen ueberschneiden sich bei {art} ({quelle}"
                        f"{'/' + richtung if richtung else ''}): "
                        f"Zeile {links['zeile']} "
                        f"({links['von_konto']}-{links['bis_konto']}) "
                        f"und Zeile {rechts['zeile']} "
                        f"({rechts['von_konto']}-{rechts['bis_konto']}). "
                        "Ein Konto wuerde doppelt gezaehlt."
                    )


def _pruefe_luecken(
    erfolgskonten: list[str],
    mappings: list[dict],
    luecken: list[dict],
    lueckenlos: list[dict],
) -> None:
    """Bricht ab, wenn in einem als lueckenlos zugesicherten Kontenbereich ein
    Erfolgskonto weder einer Formularzeile zugeordnet noch als bewusste Luecke
    deklariert ist.

    Der Grund ist das Aufschneiden von Bereichen: 4200-4299 geht in Zeile 46,
    aber 4287/4288 sind in eigene Zeilen herausgeschnitten. Verschiebt sich
    dabei eine Bereichsgrenze um eine Stelle, fehlt ein Konto in JEDER Zeile —
    und die Summe sieht trotzdem plausibel aus. Genau das findet der
    Ueberschneidungscheck nicht, weil dort nichts doppelt zaehlt.

    Geprueft wird nur, was per LUECKENLOS ausdruecklich als vollstaendig
    behandelt zugesichert ist. Noch nicht gebaute Teile des Formulars (etwa
    ganze Kontenklassen) bleiben aussen vor und erscheinen wie bisher im Block
    der nicht zugeordneten Konten — eine sichtbare, aber keine harte Luecke.

    Eine LUECKE, die zugleich einer Zeile zugeordnet ist, ist ein Widerspruch
    und bricht ebenfalls ab: entweder das Konto zaehlt, oder es ist bewusst
    ausgelassen — beides zugleich ergibt keinen Sinn.
    """
    saldo = [m for m in mappings if m["quelle"] == "SALDO"]

    widerspruch = sorted(
        nr for nr in erfolgskonten if _deckt(nr, luecken) and _deckt(nr, saldo)
    )
    if widerspruch:
        raise SystemExit(
            "Als LUECKE deklariert und zugleich einer Zeile zugeordnet: "
            + ", ".join(widerspruch)
            + ". Entweder das Konto zaehlt (MAP) oder es ist bewusst "
            "ausgelassen (LUECKE) — nicht beides."
        )

    fehlend = sorted(
        nr
        for nr in erfolgskonten
        if _deckt(nr, lueckenlos)
        and not _deckt(nr, saldo)
        and not _deckt(nr, luecken)
    )
    if fehlend:
        raise SystemExit(
            "Erfolgskonten fallen in einem als lueckenlos zugesicherten "
            "Bereich durch jede Zeile: "
            + ", ".join(fehlend)
            + ". Entweder einer Formularzeile zuordnen (MAP) oder als bewusste "
            "Luecke deklarieren (LUECKE)."
        )


def _lies_datei(datei: Path) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Zerlegt eine eur_JAHR.csv in ihre vier Zeilenarten. Kommentar- und
    Leerzeilen fallen weg. Reine Struktur, keine Datenbank — damit sich sowohl
    der Lader als auch die Tests denselben Parser teilen."""
    zeilen: list[dict] = []
    mappings: list[dict] = []
    luecken: list[dict] = []
    lueckenlos: list[dict] = []
    with datei.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] == "ZEILE":
                zeilen.append(
                    {
                        "jahr": int(z[1]),
                        "zeile": z[2],
                        "bezeichnung": z[3],
                        "block": z[4],
                        "reihenfolge": int(z[5]),
                        "fundstelle": z[6],
                        "erlaeuterung": _leer(z[7]) if len(z) > 7 else None,
                        # Nummer UND Bezeichnung gegen den amtlichen Vordruck
                        # des Jahres geprueft. Sagt nichts ueber die
                        # Zuordnung der Konten — die bleibt unverifiziert.
                        "verifiziert": len(z) > 8 and z[8].strip().lower() == "ja",
                    }
                )
            elif z[0] == "MAP":
                mappings.append(
                    {
                        "jahr": int(z[1]),
                        "zeile": z[2],
                        "von_konto": z[3],
                        "bis_konto": z[4],
                        "quelle": z[5] or "SALDO",
                        "richtung": _leer(z[6]),
                        "vorzeichen": int(z[7]) if len(z) > 7 and _leer(z[7]) else 1,
                        "besteuerungsart_filter": _leer(z[8]) if len(z) > 8 else None,
                        # Spalte der Formularzeile (Migration 0034). Leer heisst
                        # ABZIEHBAR — so standen alle Zuordnungen vorher.
                        "spalte": (_leer(z[9]) if len(z) > 9 else None) or "ABZIEHBAR",
                        # Optional, Spalte 11: Fundstelle der Pruefung (URL und
                        # Abschnitt). Leer = nicht belegt, dann steht NULL in der
                        # Datenbank. Ein Dateiname waere eine Schein-Fundstelle
                        # (Entscheidung Hakan 06.12.2026, A1a).
                        "fundstelle": _leer(z[10]) if len(z) > 10 else None,
                    }
                )
            elif z[0] == "LUECKE":
                # LUECKE;jahr;von_konto;bis_konto;grund — bewusst keiner Zeile
                # zugeordnet. Kein "zeile"-Feld: eine Luecke gehoert in keine.
                luecken.append(
                    {
                        "jahr": int(z[1]),
                        "von_konto": z[2],
                        "bis_konto": z[3],
                        "grund": z[4] if len(z) > 4 else "",
                    }
                )
            elif z[0] == "LUECKENLOS":
                # LUECKENLOS;jahr;von_konto;bis_konto — Zusicherung: in diesem
                # Bereich muss jedes Erfolgskonto gemappt ODER LUECKE sein.
                lueckenlos.append(
                    {
                        "jahr": int(z[1]),
                        "von_konto": z[2],
                        "bis_konto": z[3],
                    }
                )
    return zeilen, mappings, luecken, lueckenlos


def jahrgaenge() -> list[int]:
    """Alle Formularjahrgaenge, fuer die eine Datei vorliegt, aufsteigend."""
    return sorted(
        int(p.stem.removeprefix("eur_"))
        for p in Path(__file__).parent.glob("eur_*.csv")
        if p.stem.removeprefix("eur_").isdigit()
    )


def main() -> None:
    url = _lade_env()
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        jahre = [int(sys.argv[1])]
    else:
        jahre = jahrgaenge()
    for jahr in jahre:
        _lade_jahrgang(url, jahr)


def _lade_jahrgang(url: str, jahr: int) -> None:
    datei = Path(__file__).parent / f"eur_{jahr}.csv"
    if not datei.exists():
        print(f"{datei.name} gibt es nicht.", file=sys.stderr)
        raise SystemExit(1)

    zeilen, mappings, luecken, lueckenlos = _lies_datei(datei)

    _pruefe_ueberschneidung(mappings)

    with psycopg.connect(url) as verbindung:
        with verbindung.cursor() as cur:
            # Vor dem Schreiben: die Lueckenpruefung braucht die tatsaechlichen
            # Kontenarten aus der Datenbank (lade_bwa berichtigt sie vorher).
            # Bei einem Verstoss bricht sie ab, bevor etwas geaendert wurde —
            # der Kontextmanager macht die Transaktion dann rueckgaengig.
            cur.execute(
                """
                SELECT nummer FROM konto
                 WHERE mandant_id IS NULL AND art IN ('ERTRAG', 'AUFWAND')
                """
            )
            erfolgskonten = [r[0] for r in cur.fetchall()]
            _pruefe_luecken(erfolgskonten, mappings, luecken, lueckenlos)

            # Der Jahrgang wird vollstaendig ersetzt. Andere Jahrgaenge
            # bleiben unberuehrt — das ist der ganze Grund, warum das Jahr
            # im Schluessel steht.
            cur.execute("DELETE FROM eur_zeile WHERE veranlagungszeitraum = %s", (jahr,))

            for z in zeilen:
                cur.execute(
                    """
                    INSERT INTO eur_zeile (veranlagungszeitraum, zeile, bezeichnung,
                        block, reihenfolge, erlaeuterung, fundstelle, verifiziert)
                    VALUES (%(jahr)s, %(zeile)s, %(bezeichnung)s, %(block)s,
                            %(reihenfolge)s, %(erlaeuterung)s, %(fundstelle)s,
                            %(verifiziert)s)
                    """,
                    z,
                )
            for m in mappings:
                cur.execute(
                    """
                    INSERT INTO eur_mapping (veranlagungszeitraum, zeile, von_konto,
                        bis_konto, quelle, richtung, vorzeichen, besteuerungsart_filter,
                        spalte, fundstelle, verifiziert)
                    VALUES (%(jahr)s, %(zeile)s, %(von_konto)s, %(bis_konto)s,
                            %(quelle)s, %(richtung)s, %(vorzeichen)s,
                            %(besteuerungsart_filter)s, %(spalte)s,
                            %(fundstelle)s, FALSE)
                    """,
                    # Die Fundstelle als Parameter, nicht im Textliteral: psycopg
                    # ersetzt jedes %(...)s, auch in Anfuehrungszeichen, und
                    # schrieb so bis 15.11.2026 den Platzhalter „eur_$1.csv".
                    # Aus der CSV-Spalte (A1a), sonst NULL.
                    m,
                )

            # Vollstaendigkeit: welche Erfolgskonten fallen durch? Aus derselben
            # Kontenliste wie oben, damit Pruefung und Meldung dasselbe sehen.
            saldo = [m for m in mappings if m["quelle"] == "SALDO"]
            ohne = [nr for nr in erfolgskonten if not _deckt(nr, saldo)]
            als_luecke = [nr for nr in ohne if _deckt(nr, luecken)]
        verbindung.commit()

    geprueft = sum(1 for z in zeilen if z["verifiziert"])
    print(
        f"Anlage EÜR {jahr}: {len(zeilen)} Formularzeilen "
        f"({geprueft} gegen den amtlichen Vordruck geprüft), "
        f"{len(mappings)} Zuordnungen (alle unverifiziert), "
        f"{len(luecken)} bewusste Luecken geladen."
    )
    if ohne:
        print(
            f"HINWEIS: {len(ohne)} Erfolgskonten sind keiner Zeile zugeordnet, "
            f"davon {len(als_luecke)} als bewusste Luecke deklariert. "
            "Sie erscheinen in der Auswertung als eigener Block und fehlen "
            "in den Summen — sichtbar, nicht verschwiegen."
        )


if __name__ == "__main__":
    main()

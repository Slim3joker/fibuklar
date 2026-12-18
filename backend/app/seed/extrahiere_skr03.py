"""Extrahiert den SKR03-Kontenrahmen aus der DATEV-PDF (Art.-Nr. 11174, gueltig 2026).

Warum ein Skript und keine abgetippte Liste:
Ein Kontenrahmen hat ueber tausend Eintraege. Jede von Hand uebernommene Nummer
ist eine Fehlerquelle, und ein falsches Konto zieht sich durch Seed-Daten,
Kontenblaetter und Umsatzsteuervoranmeldung. Das Skript ist reproduzierbar und
seine Ausgabe pruefbar.

Das Skript PRUEFT SICH SELBST: Am Ende werden Konten, deren Bedeutung aus dem
Spec-Review unabhaengig belegt ist (1771 Umsatzsteuer 7 %, 1776 Umsatzsteuer
19 %, 1571/1576 Vorsteuer), gegen das Extraktionsergebnis gehalten. Weicht eines
ab, bricht das Skript ab, statt eine stille Fehlextraktion in die Datenbank zu
lassen.

Aufruf:
    python app/seed/extrahiere_skr03.py "C:/Pfad/11174 SKR03 BilrUg.pdf"
"""
import csv
import re
import sys
from pathlib import Path

from pypdf import PdfReader

# Die PDF kennt mehrere Layoutvarianten. Vor der Kontonummer koennen bis zu drei
# Merker stehen (Automatik-, Steuer- und Programmkennzeichen), z. B. "U S 1576"
# oder "c 4229". Die Bezeichnung folgt entweder direkt ("1771 Umsatzsteuer 7 %")
# oder erst in einer der naechsten Zeilen, wenn das Konto einen Nummernbereich
# eroeffnet ("U AM 8400" / "-09" / "Erloese 19 % USt").
MERKER = r"(?:[A-Za-z]{1,3}(?:/[A-Za-z]{1,3})?\s+){0,4}"
KONTO_MIT_TEXT = re.compile(rf"^\s*{MERKER}(\d{{4}})\s+(\S.*)$")
KONTO_ALLEIN = re.compile(rf"^\s*{MERKER}(\d{{4}})\s*$")
BEREICH_ENDE = re.compile(r"^\s*-\s*(\d{2})\s*$")
# Zeilen, die reine Seiten-/Spaltenkopfzeilen sind
RAUSCH = re.compile(
    r"^\s*(Art\.-Nr\.|Seite \d+|Bilanz-|GuV-|Posten\d?\)|Programm-|verbindung\d?\)|"
    r"Abschluss-|zweck\d?\)|DATEV-Kontenrahmen|Standardkontenrahmen|Gültig für|"
    r"Eigenformular)",
    re.I,
)

# Kontenklassen des SKR03 (Prozessgliederungsprinzip)
KLASSE_ART = {
    "0": ("NEUTRAL", "Anlage- und Kapitalkonten"),
    "1": ("NEUTRAL", "Finanz- und Privatkonten"),
    "2": ("NEUTRAL", "Abgrenzungskonten"),
    "3": ("NEUTRAL", "Wareneingangs- und Bestandskonten"),
    "4": ("AUFWAND", "Betriebliche Aufwendungen"),
    "5": ("NEUTRAL", "frei / Sonstige"),
    "6": ("NEUTRAL", "frei / Sonstige"),
    "7": ("NEUTRAL", "Bestaende an Erzeugnissen"),
    "8": ("ERTRAG", "Erloeskonten"),
    "9": ("NEUTRAL", "Vortrags-, Kapital- und statistische Konten"),
}

# Unabhaengig belegte Konten aus dem Spec-Review vom 24.08.2026.
# Diese Erwartungen sind der Selbsttest der Extraktion.
ERWARTET = {
    "1571": "vorsteuer",
    "1576": "vorsteuer",
    "1771": "umsatzsteuer",
    "1776": "umsatzsteuer",
    "1200": "bank",
    "4650": "bewirtung",
    "8400": "erlöse",
}


def _fuege_zusammen(teile: list[str]) -> str:
    """Fuegt Fortsetzungszeilen zusammen und loest Silbentrennung auf.

    Unterscheidung: Endet eine Zeile direkt auf '-' ohne folgendes Leerzeichen,
    ist es eine Silbentrennung ('hinzuzu-' + 'rechnen'). Steht der Bindestrich
    dagegen mitten in der Zeile ('Miet- und Pachtnebenkosten'), bleibt er stehen.
    """
    ergebnis = ""
    for teil in teile:
        roh = teil.rstrip("\n")
        blank = roh.endswith(" ")
        stueck = roh.strip()
        if not stueck:
            continue
        if not ergebnis:
            ergebnis = stueck
        elif ergebnis.endswith("-") and not ergebnis.endswith("- ") and not blank_vorher(ergebnis):
            ergebnis = ergebnis[:-1] + stueck
        else:
            ergebnis = ergebnis + " " + stueck
        if blank and not stueck.endswith("-"):
            pass
    return re.sub(r"\s{2,}", " ", ergebnis).strip()


def blank_vorher(text: str) -> bool:
    """True, wenn vor dem abschliessenden Bindestrich ein Wortende steht
    ('Anlage- und' → echter Bindestrich, keine Trennung)."""
    return bool(re.search(r"\b(und|oder|bzw|sowie)\b\s*-$", text, re.I))


def extrahiere(pdf: Path) -> list[dict]:
    reader = PdfReader(str(pdf))
    konten: dict[str, list[str]] = {}
    bereich: dict[str, str] = {}
    reihenfolge: list[str] = []
    aktuell: str | None = None

    for seite in reader.pages:
        for zeile in (seite.extract_text() or "").splitlines():
            if RAUSCH.search(zeile) or not zeile.strip():
                continue

            treffer = KONTO_MIT_TEXT.match(zeile)
            if treffer:
                nummer, rest = treffer.group(1), treffer.group(2)
                if nummer not in konten:
                    konten[nummer] = []
                    reihenfolge.append(nummer)
                konten[nummer].append(rest)
                aktuell = nummer
                continue

            allein = KONTO_ALLEIN.match(zeile)
            if allein:
                nummer = allein.group(1)
                if nummer not in konten:
                    konten[nummer] = []
                    reihenfolge.append(nummer)
                aktuell = nummer
                continue

            ende = BEREICH_ENDE.match(zeile)
            if ende and aktuell:
                # "-09" nach "8400" heisst: der Bereich laeuft bis 8409
                bereich[aktuell] = aktuell[:2] + ende.group(1)
                continue

            if aktuell and not re.match(r"^\s*\d", zeile):
                konten[aktuell].append(zeile)

    ergebnis = []
    for nummer in reihenfolge:
        bez = _fuege_zusammen(konten[nummer])
        bez = re.sub(r"\s*\d\)\s*$", "", bez).strip(" .,")
        # "5000 -5999 Sonstige..." ist eine Bereichsgliederung, kein Einzelkonto
        if re.match(r"^-\d{3,4}", bez):
            continue
        if not bez or len(bez) < 3:
            continue
        art, klasse = KLASSE_ART.get(nummer[0], ("NEUTRAL", ""))
        ergebnis.append(
            {
                "nummer": nummer,
                "bezeichnung": bez,
                "art": art,
                "kontenklasse": klasse,
                "bereich_bis": bereich.get(nummer, ""),
                "herkunft": "SKR03_SEED",
                "quelle": "DATEV Art.-Nr. 11174, SKR03 BilRUG, gueltig 2026",
            }
        )
    return ergebnis


def selbsttest(konten: list[dict]) -> None:
    """Bricht ab, wenn belegte Konten nicht wie erwartet extrahiert wurden."""
    nach_nr = {k["nummer"]: k["bezeichnung"].lower() for k in konten}
    fehler = []
    for nummer, muss_enthalten in ERWARTET.items():
        if nummer not in nach_nr:
            fehler.append(f"  {nummer}: nicht extrahiert")
        elif muss_enthalten not in nach_nr[nummer]:
            fehler.append(f"  {nummer}: erwartet '{muss_enthalten}', gelesen '{nach_nr[nummer][:60]}'")
    if fehler:
        print("SELBSTTEST FEHLGESCHLAGEN — Extraktion nicht vertrauenswuerdig:")
        print("\n".join(fehler))
        sys.exit(1)
    print(f"Selbsttest bestanden: {len(ERWARTET)} belegte Konten stimmen ueberein.")


def main() -> None:
    pdf = Path(sys.argv[1] if len(sys.argv) > 1 else "")
    if not pdf.exists():
        print(f"PDF nicht gefunden: {pdf}")
        sys.exit(1)

    konten = extrahiere(pdf)
    print(f"Extrahiert: {len(konten)} Konten")
    je_klasse: dict[str, int] = {}
    for k in konten:
        je_klasse[k["nummer"][0]] = je_klasse.get(k["nummer"][0], 0) + 1
    print("Je Kontenklasse:", dict(sorted(je_klasse.items())))

    selbsttest(konten)

    ziel = Path(__file__).parent / "skr03_konten.csv"
    with open(ziel, "w", encoding="utf-8", newline="") as fh:
        schreiber = csv.DictWriter(
            fh, fieldnames=["nummer", "bezeichnung", "art", "kontenklasse", "bereich_bis", "herkunft", "quelle"]
        )
        schreiber.writeheader()
        schreiber.writerows(konten)
    print(f"Geschrieben: {ziel}")


if __name__ == "__main__":
    main()

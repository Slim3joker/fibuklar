"""CSV eines Kontoauszugs lesen — ohne Bankprofile.

Der Plan nennt unter B1 fünf Banken beim Namen. Deren Exportformate sind hier
**nicht** hinterlegt, und das ist eine bewusste Entscheidung: Ich habe keine
belegte Quelle für die Spaltennamen und Feldreihenfolgen dieser Institute, und
die Projektregel verbietet, so etwas aus dem Gedächtnis zu setzen. Ein
Bankprofil, das zu 90 % stimmt, ist schlimmer als keines — es ordnet die
zehnte Spalte still falsch zu.

Stattdessen: Die Datei wird gelesen, wie sie ist, und die Zuordnung von Spalte
zu Feld wird **vorgeschlagen und bestätigt**. Der Vorschlag stützt sich auf
deutsche Spaltenüberschriften, die in Kontoauszügen üblich sind — das ist
Sprachwissen, keine Formatbehauptung, und der Mensch sieht das Ergebnis, bevor
etwas gespeichert wird.

Drei Dinge, an denen ein Kontoauszug-Import sonst still danebenliegt:

**Die Kodierung.** Exporte kommen als UTF-8, als UTF-8 mit BOM oder als
Windows-1252. Rät man falsch, heisst der Empfänger „MÃ¼ller“ — und der
Verwendungszweck, nach dem später gesucht wird, ist unbrauchbar.

**Das Dezimaltrennzeichen.** „1.234,56“ und „1,234.56“ sind derselbe Betrag in
zwei Schreibweisen und ein Faktor 1000 auseinander, wenn man sich vertut.
Entschieden wird nach der Stellung der Zeichen, nicht nach Vermutung; bleibt
es mehrdeutig, wird die Zeile abgelehnt statt geraten.

**Das Vorzeichen.** Manche Auszüge führen den Betrag ohne Vorzeichen und
daneben eine Spalte „S“/„H“ oder „Soll“/„Haben“. Ohne sie wäre jede Ausgabe
eine Einnahme. Die Spalte lässt sich deshalb zuordnen — automatisch erkannt
wird sie nicht, dafür ist die Folge eines Irrtums zu gross.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

# Feldname -> Wortteile, die in einer Spaltenüberschrift dafür sprechen.
# Reihenfolge zählt: Der erste Treffer gewinnt, deshalb stehen die
# eindeutigeren Begriffe vorn.
VORSCHLAEGE: dict[str, tuple[str, ...]] = {
    "buchungstag": ("buchungstag", "buchungsdatum", "valuta", "wertstellung", "datum"),
    "betrag": ("betrag", "umsatz", "wert"),
    "waehrung": ("waehrung", "währung", "currency"),
    "verwendungszweck": (
        "verwendungszweck", "buchungstext", "vorgang", "beschreibung", "referenz"
    ),
    "gegenpartei": (
        "beguenstigter", "begünstigter", "zahlungspflichtiger", "auftraggeber",
        "empfaenger", "empfänger", "name", "gegenkonto", "kontoinhaber",
    ),
    "vorzeichen": ("soll/haben", "soll-haben", "haben-kennzeichen", "kennzeichen"),
}

PFLICHTFELDER = ("buchungstag", "betrag")

TRENNZEICHEN = (";", ",", "\t", "|")

# Reihenfolge nach Wahrscheinlichkeit im deutschsprachigen Raum.
KODIERUNGEN = ("utf-8-sig", "utf-8", "cp1252", "latin-1")

_SOLL = {"s", "soll", "-", "d", "debit"}
_HABEN = {"h", "haben", "+", "c", "credit"}


class BankCSVFehler(ValueError):
    pass


@dataclass
class Zeile:
    buchungstag: date
    betrag: Decimal
    waehrung: str
    verwendungszweck: str | None
    gegenpartei: str | None


@dataclass
class Analyse:
    """Was aus der Datei gelesen werden konnte, bevor etwas gespeichert wird."""

    kodierung: str
    trennzeichen: str
    spalten: list[str]
    zuordnung: dict[str, str | None]
    zeilen_gesamt: int
    beispiele: list[dict] = field(default_factory=list)
    fehler: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Erkennen
# ---------------------------------------------------------------------------
def dekodieren(inhalt: bytes) -> tuple[str, str]:
    """Gibt (Text, Kodierungsname) zurück.

    Der Reihe nach probiert statt geraten: UTF-8 schlägt bei Windows-1252-Bytes
    zuverlässig fehl, umgekehrt nicht — deshalb kommt UTF-8 zuerst. `latin-1`
    steht am Ende, weil es niemals scheitert und damit jede weitere Prüfung
    verhindern würde.
    """
    for name in KODIERUNGEN:
        try:
            return inhalt.decode(name), name
        except UnicodeDecodeError:
            continue
    raise BankCSVFehler("Die Datei lässt sich mit keiner gängigen Kodierung lesen.")


def trennzeichen_erkennen(text: str) -> str:
    """Das Zeichen, das in den ersten Zeilen am gleichmäßigsten vorkommt.

    Nicht einfach das häufigste: Ein Verwendungszweck voller Kommata würde
    sonst gewinnen. Eine Tabelle erkennt man daran, dass jede Zeile **gleich
    viele** Trenner hat.
    """
    zeilen = [z for z in text.splitlines() if z.strip()][:12]
    if not zeilen:
        raise BankCSVFehler("Die Datei ist leer.")

    bestes, beste_punkte = ";", -1.0
    for kandidat in TRENNZEICHEN:
        anzahlen = [z.count(kandidat) for z in zeilen]
        if min(anzahlen) == 0:
            continue
        # Gleichmäßigkeit vor Häufigkeit.
        gleichmaessig = len(set(anzahlen)) == 1
        punkte = min(anzahlen) + (10 if gleichmaessig else 0)
        if punkte > beste_punkte:
            bestes, beste_punkte = kandidat, punkte
    if beste_punkte < 0:
        raise BankCSVFehler(
            "In der Datei ist keine Tabellenstruktur erkennbar. Erwartet wird "
            "eine CSV-Datei mit Kopfzeile."
        )
    return bestes


# ---------------------------------------------------------------------------
# Bekannte Exportformate (nur belegte)
# ---------------------------------------------------------------------------
# Quelle: ein echter N26-Export (Kopfzeile unten). Gepraegt wird nur, was an einer echten Datei
# gesehen wurde, nicht aus dem Gedaechtnis: Die Kopfzeile muss die hier
# genannten Spalten vollstaendig enthalten, sonst greift die allgemeine
# Erkennung.
#
# Warum ein Profil und nicht nur englische Woerter: Die allgemeine Erkennung
# haette hier „Original Currency“ als Waehrung des Umsatzes genommen. Das ist
# die Waehrung des Kartenumsatzes im Ausland (z. B. USD bei Abos aus den USA). Der
# Betrag steht aber in „Amount (EUR)“ — ein USD-Umsatz waere als USD gebucht
# worden, mit dem Euro-Betrag. Deshalb bleibt die Waehrung hier leer und damit
# EUR; Originalbetrag, -waehrung und Kurs stehen im Export und werden nicht
# uebernommen.
#
# N26-Kopfzeile: "Booking Date","Value Date","Partner Name","Partner Iban",
# Type,"Payment Reference","Account Name","Amount (EUR)","Original Amount",
# "Original Currency","Exchange Rate"
N26_PFLICHTSPALTEN = (
    "Booking Date", "Partner Name", "Payment Reference", "Amount (EUR)",
    "Original Currency",
)


def _bekanntes_profil(spalten: list[str]) -> dict[str, str | None] | None:
    if all(s in spalten for s in N26_PFLICHTSPALTEN):
        return {
            "buchungstag": "Booking Date",
            "betrag": "Amount (EUR)",
            "waehrung": None,
            "verwendungszweck": "Payment Reference",
            "gegenpartei": "Partner Name",
            "vorzeichen": None,
        }
    return None


def zuordnung_vorschlagen(spalten: list[str]) -> dict[str, str | None]:
    """Ordnet Spaltenüberschriften den Feldern zu — als Vorschlag.

    Bewusst nur ein Vorschlag: Die Zuordnung entscheidet, ob ein Betrag als
    Einnahme oder Ausgabe zählt. So etwas wird bestätigt, nicht geraten.
    """
    bekannt = _bekanntes_profil(spalten)
    if bekannt is not None:
        return bekannt

    vorschlag: dict[str, str | None] = {feld: None for feld in VORSCHLAEGE}
    vergeben: set[str] = set()

    for feld, woerter in VORSCHLAEGE.items():
        for wort in woerter:
            for spalte in spalten:
                if spalte in vergeben:
                    continue
                normal = spalte.strip().lower().replace("_", " ")
                if wort in normal:
                    vorschlag[feld] = spalte
                    vergeben.add(spalte)
                    break
            if vorschlag[feld]:
                break
    return vorschlag


# ---------------------------------------------------------------------------
# Werte lesen
# ---------------------------------------------------------------------------
def betrag_lesen(roh: str) -> Decimal:
    """„1.234,56“, „1234.56“, „-1 234,56“ — aber niemals geraten.

    Die Entscheidung faellt an der Stellung der Zeichen: Das Zeichen, das
    weiter hinten steht, trennt die Nachkommastellen. Kommt nur eines vor und
    stehen danach genau drei Ziffern, ist es ein Tausendertrennzeichen —
    „1.234“ sind eintausendzweihundertvierunddreissig, nicht 1,234.
    """
    text = (roh or "").strip().replace(" ", "").replace(" ", "").replace("€", "")
    if not text:
        raise BankCSVFehler("leerer Betrag")

    negativ = text.startswith("-") or text.endswith("-")
    text = text.strip("+-")
    if not re.fullmatch(r"[0-9.,]+", text):
        raise BankCSVFehler(f"{roh!r} ist kein Betrag")

    letztes_komma = text.rfind(",")
    letzter_punkt = text.rfind(".")

    if letztes_komma >= 0 and letzter_punkt >= 0:
        # Beide vorhanden: das hintere trennt die Nachkommastellen.
        if letztes_komma > letzter_punkt:
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif letztes_komma >= 0:
        nachkomma = len(text) - letztes_komma - 1
        text = text.replace(",", "") if nachkomma == 3 else text.replace(",", ".")
    elif letzter_punkt >= 0:
        nachkomma = len(text) - letzter_punkt - 1
        if nachkomma == 3:
            text = text.replace(".", "")

    try:
        wert = Decimal(text)
    except InvalidOperation as fehler:
        raise BankCSVFehler(f"{roh!r} ist kein Betrag") from fehler
    return -wert if negativ else wert


DATUMSFORMATE = ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.")


def datum_lesen(roh: str, jahr_fallback: int | None = None) -> date:
    """Deutsche und ISO-Schreibweise. Ein zweistelliges Jahr wird nicht
    geraten — Python legt das Jahrhundert nach fester Regel fest."""
    text = (roh or "").strip()
    if not text:
        raise BankCSVFehler("leeres Datum")
    for format_ in DATUMSFORMATE:
        try:
            gelesen = datetime.strptime(text, format_)
        except ValueError:
            continue
        if format_ == "%d.%m.":
            if jahr_fallback is None:
                raise BankCSVFehler(f"{roh!r} enthält kein Jahr")
            return date(jahr_fallback, gelesen.month, gelesen.day)
        return gelesen.date()
    raise BankCSVFehler(f"{roh!r} ist kein Datum")


def _vorzeichen(roh: str | None) -> int:
    if roh is None:
        return 1
    wert = roh.strip().lower()
    if wert in _SOLL:
        return -1
    if wert in _HABEN:
        return 1
    raise BankCSVFehler(f"{roh!r} ist kein Soll-/Haben-Kennzeichen")


# ---------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------
def _leser(text: str, trenner: str) -> csv.DictReader:
    return csv.DictReader(io.StringIO(text), delimiter=trenner)


def analysieren(inhalt: bytes, *, beispiele: int = 5) -> Analyse:
    """Liest die Datei, ohne etwas zu speichern.

    Antwortet auf die Frage, die vor jedem Import steht: Was steht da
    eigentlich drin, und habe ich die Spalten richtig verstanden?
    """
    text, kodierung = dekodieren(inhalt)
    trenner = trennzeichen_erkennen(text)
    leser = _leser(text, trenner)
    spalten = [s for s in (leser.fieldnames or []) if s is not None]
    if not spalten:
        raise BankCSVFehler("Die Datei hat keine Kopfzeile.")

    zuordnung = zuordnung_vorschlagen(spalten)
    zeilen = list(leser)

    analyse = Analyse(
        kodierung=kodierung,
        trennzeichen=trenner,
        spalten=spalten,
        zuordnung=zuordnung,
        zeilen_gesamt=len(zeilen),
    )
    fehlend = [f for f in PFLICHTFELDER if not zuordnung.get(f)]
    if fehlend:
        analyse.fehler.append(
            "Diese Felder konnten keiner Spalte zugeordnet werden: "
            + ", ".join(fehlend)
            + ". Bitte von Hand zuordnen — ohne sie lässt sich kein Umsatz lesen."
        )
        return analyse

    for roh in zeilen[:beispiele]:
        try:
            z = zeile_lesen(roh, zuordnung)
            analyse.beispiele.append(
                {
                    "buchungstag": z.buchungstag.isoformat(),
                    "betrag": str(z.betrag),
                    "waehrung": z.waehrung,
                    "verwendungszweck": z.verwendungszweck,
                    "gegenpartei": z.gegenpartei,
                }
            )
        except BankCSVFehler as fehler:
            analyse.fehler.append(f"Beispielzeile nicht lesbar: {fehler}")
    return analyse


def zeile_lesen(roh: dict, zuordnung: dict[str, str | None]) -> Zeile:
    """Eine Zeile in die zugeordneten Felder übersetzen."""

    def hole(feld: str) -> str | None:
        spalte = zuordnung.get(feld)
        if not spalte:
            return None
        wert = roh.get(spalte)
        return wert.strip() if isinstance(wert, str) else wert

    tag = datum_lesen(hole("buchungstag") or "")
    betrag = betrag_lesen(hole("betrag") or "")
    betrag = betrag * _vorzeichen(hole("vorzeichen"))

    waehrung = (hole("waehrung") or "EUR").upper()[:3] or "EUR"
    return Zeile(
        buchungstag=tag,
        betrag=betrag,
        waehrung=waehrung,
        verwendungszweck=(hole("verwendungszweck") or None),
        gegenpartei=(hole("gegenpartei") or None),
    )


def alle_zeilen(
    inhalt: bytes, zuordnung: dict[str, str | None]
) -> tuple[list[Zeile], list[str], str, str]:
    """Liest die ganze Datei. Gibt (Zeilen, Fehler, Kodierung, Trennzeichen).

    Eine unlesbare Zeile bricht den Import nicht ab, sondern wird gemeldet.
    Wer 300 Umsätze einliest und an Zeile 174 scheitert, hätte sonst nichts.
    """
    fehlend = [f for f in PFLICHTFELDER if not zuordnung.get(f)]
    if fehlend:
        raise BankCSVFehler(
            "Ohne Zuordnung für " + ", ".join(fehlend) + " lässt sich nichts lesen."
        )

    text, kodierung = dekodieren(inhalt)
    trenner = trennzeichen_erkennen(text)

    zeilen: list[Zeile] = []
    fehler: list[str] = []
    for nr, roh in enumerate(_leser(text, trenner), start=2):  # Zeile 1 ist die Kopfzeile
        try:
            zeilen.append(zeile_lesen(roh, zuordnung))
        except BankCSVFehler as f:
            fehler.append(f"Zeile {nr}: {f}")
    return zeilen, fehler, kodierung, trenner

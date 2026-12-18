"""Aus dem gelesenen Text Felder machen — und sagen, wie sicher sie sind.

DIE REGEL, DIE ALLES TRAEGT

    Kein Wert ohne Fundstelle. Eine Regel darf Kandidaten AUSWAEHLEN,
    sie darf keinen Wert ERZEUGEN.

Jeder Wert, der hier herauskommt, ist ein woertlicher Ausschnitt des gelesenen
Textes, mit dem Textstueck, an dem er stand. Damit ist „geraten" kein Zustand,
den die Oberflaeche darstellen muesste — es ist ein Zustand, den dieser Code
nicht erzeugen kann.

Das ist keine Vorsicht um ihrer selbst willen. Aus einem Vorschlag wird eine
Buchung, und eine Buchung ist unveraenderbar. Ein Betrag, den die Maschine
still danebengreift und der Nutzer durchwinkt, ist nur noch per Storno zu
korrigieren.

VIER ZUSTAENDE, UND KEIN FUENFTER

    GELESEN         genau ein eindeutiger Kandidat -> wird vorbelegt
    MEHRDEUTIG      mehrere Kandidaten -> Feld bleibt LEER, die Maske fragt
    NICHT_GEFUNDEN  kein Kandidat -> Feld bleibt leer, Name in fehlende_felder
    NICHT_ANWENDBAR die Frage stellt sich nicht (z. B. Steuersatz bei
                    Reverse Charge)

`MEHRDEUTIG` ist der Zustand, den der E-Rechnungsweg nicht kennt und den
ausgelesener Text braucht: Auf einem Beleg stehen viele Zahlen.

WORAN SICH DIE REGELN AUSRICHTEN — gemessen, nicht vermutet

Am 09.09.2026 an 54 echten Belegen gemessen. Drei Befunde haben dieses Modul
geformt:

1. **Die Haelfte ist englisch.** Anthropic, ElevenLabs, Lovable, Google Cloud,
   kie-ai. Sie schreiben „Date of issue August 31, 2026" und „Total €106.18" —
   Punkt statt Komma, Monatsname statt Ziffern. Ein rein deutsches Regelwerk
   fand dort NICHTS, und das sagte nichts ueber die Belege.

2. **18 von 54 enthalten Dollarbetraege**, 6 ausschliesslich. Ein Betrag, der
   in einer fremden Waehrung steht, darf NICHT als Euro vorbelegt werden.

3. **Vier nennen woertlich „Tax to be paid on reverse charge basis".**
   `docs/EUR_MVP0.md` S6.4 hat das vorhergesagt: bei Anbietern wie diesen ist
   § 13b „der Normalfall, nicht der Randfall".

ZWEI FEHLER DES ERSTEN MESSDURCHGANGS, hier als Regel festgehalten

  * „19,00%" wurde als Betrag gelesen. Eine Zahl mit Prozentzeichen dahinter
    ist ein Satz. -> `_ist_prozent`
  * „total" traf auch „Sub**total**". -> Wortgrenzen in allen Mustern.

Und der wichtigste Einzelfund: Ein Etikett, das der Beleg SELBST als
Nettoangabe kennzeichnet („Total excluding tax", „Gesamtbetrag ohne MwSt."),
ist kein Bruttobetrag. Diese eine Regel hat in der Messung 21 von 54 Belegen
von „muss fragen" nach „sicher" bewegt — und sie ist gelesen, nicht geraten.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from app.services.bank_csv import BankCSVFehler, betrag_lesen

# ---------------------------------------------------------------------------
# Zustaende
# ---------------------------------------------------------------------------
GELESEN = "GELESEN"
MEHRDEUTIG = "MEHRDEUTIG"
NICHT_GEFUNDEN = "NICHT_GEFUNDEN"
NICHT_ANWENDBAR = "NICHT_ANWENDBAR"


@dataclass(frozen=True)
class Fund:
    """Ein Feld mit seinem Zustand und seiner Herkunft.

    `wert` ist immer eine ZEICHENKETTE, auch bei Betraegen. Der Weg nach
    aussen fuehrt durch JSON, und eine JSON-Zahl ist ein Gleitkommawert — die
    Projektregel verlangt `Decimal`. Wer rechnen will, nimmt `.als_decimal()`.
    """

    zustand: str
    wert: str | None = None
    roh: str | None = None
    fundstelle: str | None = None
    kandidaten: list[dict] = field(default_factory=list)

    @property
    def sicher(self) -> bool:
        return self.zustand == GELESEN

    def als_decimal(self) -> Decimal | None:
        return Decimal(self.wert) if self.wert is not None else None

    def als_json(self) -> dict:
        d: dict = {"zustand": self.zustand}
        for name, w in (("wert", self.wert), ("roh", self.roh),
                        ("fundstelle", self.fundstelle)):
            if w is not None:
                d[name] = w
        if self.kandidaten:
            d["kandidaten"] = self.kandidaten
        return d


@dataclass(frozen=True)
class Befund:
    belegdatum: Fund
    betrag_brutto: Fund
    waehrung: Fund
    steuersaetze: list[str]
    reverse_charge: bool
    reverse_charge_fundstelle: str | None
    fehlende_felder: list[str]

    def als_json(self) -> dict:
        return {
            "belegdatum": self.belegdatum.als_json(),
            "betrag_brutto": self.betrag_brutto.als_json(),
            "waehrung": self.waehrung.als_json(),
            "steuersaetze": list(self.steuersaetze),
            "reverse_charge": self.reverse_charge,
            "reverse_charge_fundstelle": self.reverse_charge_fundstelle,
        }


# ---------------------------------------------------------------------------
# Muster
# ---------------------------------------------------------------------------

# Wortgrenze ist nicht kosmetisch: ohne sie trifft "total" auch "Subtotal",
# und auf einer Rechnung mit Rabatt sind das zwei verschiedene Zahlen.
#
# NICHT dabei: das blosse "Betrag" oder "Amount". Beides sind
# Spaltenueberschriften. Ein frueherer Entwurf hatte "Bruttobetrag" drin und
# ist genau darueber gestolpert — "Nettobetrag Steuerbetrag Bruttobetrag" ist
# eine Kopfzeile, kein Etikett fuer die naechste Zahl.
BETRAG_SCHLUESSEL = re.compile(
    r"\b(gesamtbetrag|rechnungsbetrag|gesamtsumme|zahlbetrag|endbetrag"
    r"|zu\s+zahlen|gesamt\s+brutto"
    r"|total|amount\s+due|balance\s+due|grand\s+total)\b",
    re.IGNORECASE,
)

# Der wichtigste Einzelfund der Messung. Wenn der Beleg selbst danebenschreibt,
# dass es sich um einen Nettowert handelt, ist es keiner der gesuchten.
NETTO_VERNEINUNG = re.compile(
    r"(excluding\s+tax|excl\.?\s*(tax|vat)|ohne\s+(mwst|ust|steuer)"
    r"|netto|net\s+amount|zzgl)",
    re.IGNORECASE,
)

DATUM_SCHLUESSEL = re.compile(
    r"\b(rechnungsdatum|belegdatum|leistungsdatum|lieferdatum"
    r"|rechnung\s+vom|beleg\s+vom"
    r"|date\s+of\s+issue|invoice\s+date|issued\s+on)\b",
    re.IGNORECASE,
)

MONATE = {
    "januar": 1, "january": 1, "jan": 1,
    "februar": 2, "february": 2, "feb": 2,
    "märz": 3, "maerz": 3, "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mai": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6,
    "juli": 7, "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "oktober": 10, "october": 10, "okt": 10, "oct": 10,
    "november": 11, "nov": 11,
    "dezember": 12, "december": 12, "dez": 12, "dec": 12,
}
_MON = "|".join(sorted(MONATE, key=len, reverse=True))

# 31.08.2026 | 2026-08-31 | August 31, 2026 | 31. August 2026
#
# Ausdruecklich NICHT dabei: 03/04/2026. Das ist deutsch wie amerikanisch
# lesbar — der 3. April oder der 4. Maerz. Es zu deuten hiesse raten.
DATUM = re.compile(
    r"\b(?P<t1>\d{1,2})\.\s*(?P<m1>\d{1,2})\.\s*(?P<j1>\d{4})\b"
    r"|\b(?P<j2>\d{4})-(?P<m2>\d{2})-(?P<t2>\d{2})\b"
    rf"|\b(?P<mn3>{_MON})\.?\s+(?P<t3>\d{{1,2}}),?\s+(?P<j3>\d{{4}})\b"
    rf"|\b(?P<t4>\d{{1,2}})\.?\s+(?P<mn4>{_MON})\.?\s+(?P<j4>\d{{4}})\b",
    re.IGNORECASE,
)

# Genau zwei Nachkommastellen, beide Schreibweisen. Welches Zeichen trennt,
# entscheidet `bank_csv.betrag_lesen` an der Stellung — der Leser existiert
# im Projekt bereits und ist getestet. Ein zweiter waere die zweite Wahrheit.
ZAHL = re.compile(r"\b\d{1,3}(?:[.,]\d{3})*[.,]\d{2}\b|\b\d+[.,]\d{2}\b")

STEUERSATZ = re.compile(r"\b(\d{1,2})\s*(?:[.,]0+)?\s*%")

REVERSE_CHARGE = re.compile(
    r"(reverse\s*[-\s]?charge|§\s*13\s*b|13b\s+UStG"
    r"|Steuerschuldnerschaft\s+des\s+Leistungsempf)",
    re.IGNORECASE,
)

# Wie weit vor einem Wert darf sein Etikett stehen?
#
# GEMESSEN. pypdf setzt beim Auslesen jede Tabellenzelle auf eine eigene
# Zeile — aus "Gesamtbetrag    119,00" wird "Gesamtbetrag\n119,00". Eine
# Regel, die Etikett und Wert in DERSELBEN Zeile sucht, findet auf einer
# Rechnung nichts, und Rechnungen sind Tabellen. 30 Zeichen reichen fuer das
# Etikett und sind zu kurz, um ueber eine ganze Tabellenzeile zu greifen.
FENSTER = 30

# Eine Waehrung zaehlt nur, wenn eine ZAHL danebensteht.
#
# Gemessen: Bei einer CHECK24-Rechnung — durchgaengig in Euro — stand ein
# einzelnes Dollarzeichen im Text. Es kam aus einem eingebetteten Datenstrom,
# der beim Auslesen durchgeschlagen ist, und sah so aus:
#
#     \x80B^^^B\x80\x01P/B\x07$;0\x0fTC\x16o*/0}f]H
#
# Ohne diese Regel machte das die Waehrung mehrdeutig und degradierte einen
# richtig gelesenen Betrag zur Rueckfrage. Ein einzelnes Zeichen in einer
# Bytesuppe ist keine Waehrungsangabe.
_NAH = r"[ \t]{0,3}"
WAEHRUNGEN = (
    ("EUR", re.compile(rf"€{_NAH}\d|\d{_NAH}€|\d{_NAH}EUR\b|\bEUR{_NAH}\d")),
    ("USD", re.compile(rf"\${_NAH}\d|\d{_NAH}\$|\d{_NAH}USD\b|\bUSD{_NAH}\d")),
    ("GBP", re.compile(rf"£{_NAH}\d|\d{_NAH}£|\d{_NAH}GBP\b|\bGBP{_NAH}\d")),
    ("CHF", re.compile(rf"\d{_NAH}CHF\b|\bCHF{_NAH}\d")),
)


def _ist_prozent(text: str, ende: int) -> bool:
    """Eine Zahl, hinter der ein Prozentzeichen steht, ist ein Satz.

    Ein frueherer Entwurf hat aus "Bruttobetrag 19,00%" den Betrag 19,00
    gelesen. Das war der Steuersatz.
    """
    return text[ende : ende + 2].lstrip().startswith("%")


def _ausschnitt(text: str, von: int, bis: int) -> str:
    return " ".join(text[max(0, von) : bis].split())


# ---------------------------------------------------------------------------
# Die einzelnen Felder
# ---------------------------------------------------------------------------
def waehrung_finden(text: str) -> Fund:
    """Welche Waehrung nennt der Beleg?

    Genau eine -> GELESEN. Mehrere -> MEHRDEUTIG, und dann wird KEIN Betrag
    vorbelegt: Bei einer Rechnung, die $ und € nebeneinander fuehrt, ist ohne
    Deutung nicht zu sagen, welcher Betrag der geschuldete ist.

    18 der 54 gemessenen Belege enthielten Dollarbetraege. Das ist bei diesem
    Nutzer kein Randfall.
    """
    gefunden = [name for name, muster in WAEHRUNGEN if muster.search(text)]
    if len(gefunden) == 1:
        return Fund(zustand=GELESEN, wert=gefunden[0])
    if len(gefunden) > 1:
        return Fund(
            zustand=MEHRDEUTIG,
            kandidaten=[{"wert": w} for w in gefunden],
        )
    return Fund(zustand=NICHT_GEFUNDEN)


def betrag_finden(text: str) -> Fund:
    """Der Gesamtbetrag — nur mit Etikett, nie „die groesste Zahl".

    „Die groesste Zahl auf der Seite" ist die Regel, die bei einer
    Rabattzeile, einem Vorjahresvergleich oder dem gegebenen Bargeld still
    danebenliegt. Deshalb: Ohne Etikett kein Kandidat.
    """
    kandidaten: list[tuple[Decimal, str, str]] = []
    for treffer in ZAHL.finditer(text):
        if _ist_prozent(text, treffer.end()):
            continue
        davor = text[max(0, treffer.start() - FENSTER) : treffer.start()]
        if not BETRAG_SCHLUESSEL.search(davor):
            continue
        if NETTO_VERNEINUNG.search(davor):
            continue
        try:
            wert = betrag_lesen(treffer.group())
        except BankCSVFehler:
            continue
        if wert > 0:
            kandidaten.append(
                (
                    wert,
                    treffer.group(),
                    _ausschnitt(text, treffer.start() - FENSTER, treffer.end()),
                )
            )

    if not kandidaten:
        return Fund(zustand=NICHT_GEFUNDEN)

    werte = {k[0] for k in kandidaten}
    if len(werte) == 1:
        wert, roh, stelle = kandidaten[0]
        return Fund(zustand=GELESEN, wert=str(wert), roh=roh, fundstelle=stelle)

    # Mehrere verschiedene Werte: nicht den ersten nehmen, sondern fragen.
    gesehen: set[Decimal] = set()
    liste = []
    for wert, roh, stelle in kandidaten:
        if wert in gesehen:
            continue
        gesehen.add(wert)
        liste.append({"wert": str(wert), "roh": roh, "fundstelle": stelle})
    return Fund(zustand=MEHRDEUTIG, kandidaten=liste)


def _iso(t: re.Match) -> str | None:
    g = t.groupdict()
    try:
        if g.get("j1"):
            monat, tag = int(g["m1"]), int(g["t1"])
            jahr = g["j1"]
        elif g.get("j2"):
            return f"{g['j2']}-{g['m2']}-{g['t2']}"
        elif g.get("j3"):
            monat = MONATE.get(g["mn3"].lower().rstrip("."), 0)
            tag, jahr = int(g["t3"]), g["j3"]
        elif g.get("j4"):
            monat = MONATE.get(g["mn4"].lower().rstrip("."), 0)
            tag, jahr = int(g["t4"]), g["j4"]
        else:
            return None
    except (ValueError, TypeError):
        return None
    if not (1 <= monat <= 12 and 1 <= tag <= 31):
        return None
    return f"{jahr}-{monat:02d}-{tag:02d}"


def datum_finden(text: str) -> Fund:
    """Das Belegdatum.

    Erst mit Etikett. Nur wenn es gar kein etikettiertes Datum gibt und im
    ganzen Text genau EIN Datum steht, gilt dieses — mehr als eines ohne
    Etikett ist mehrdeutig.

    Nie stillschweigend auf heute zurueckfallen. Ein Belegdatum bestimmt bei
    der EUeR das Wirtschaftsjahr; „heute" waere dort eine erfundene Angabe mit
    steuerlicher Wirkung.
    """
    mit_etikett: list[tuple[str, str]] = []
    alle: dict[str, str] = {}
    for t in DATUM.finditer(text):
        iso = _iso(t)
        if not iso:
            continue
        stelle = _ausschnitt(text, t.start() - FENSTER, t.end())
        alle.setdefault(iso, stelle)
        davor = text[max(0, t.start() - FENSTER) : t.start()]
        if DATUM_SCHLUESSEL.search(davor):
            mit_etikett.append((iso, stelle))

    if mit_etikett:
        werte = {m[0] for m in mit_etikett}
        if len(werte) == 1:
            return Fund(
                zustand=GELESEN, wert=mit_etikett[0][0], fundstelle=mit_etikett[0][1]
            )
        gesehen: set[str] = set()
        liste = []
        for iso, stelle in mit_etikett:
            if iso in gesehen:
                continue
            gesehen.add(iso)
            liste.append({"wert": iso, "fundstelle": stelle})
        return Fund(zustand=MEHRDEUTIG, kandidaten=liste)

    if len(alle) == 1:
        iso, stelle = next(iter(alle.items()))
        return Fund(zustand=GELESEN, wert=iso, fundstelle=stelle)
    if alle:
        return Fund(
            zustand=MEHRDEUTIG,
            kandidaten=[{"wert": k, "fundstelle": v} for k, v in alle.items()],
        )
    return Fund(zustand=NICHT_GEFUNDEN)


def steuersaetze_finden(text: str) -> list[str]:
    """Welche Steuersaetze nennt der Beleg?

    Nur die, die es in Deutschland gibt. Ein Beleg, der „2,5 %" nennt, meint
    keinen deutschen Umsatzsteuersatz — die Zahl waere hier eine Einladung,
    einen Steuerschluessel zu erfinden.
    """
    erlaubt = {"0", "7", "19"}
    return sorted(
        {t.group(1) for t in STEUERSATZ.finditer(text) if t.group(1) in erlaubt},
        key=int,
    )


# ---------------------------------------------------------------------------
# Alles zusammen
# ---------------------------------------------------------------------------
def felder_finden(text: str) -> Befund:
    """Der einzige Einstieg. Deutet nichts, das nicht im Text steht."""
    waehrung = waehrung_finden(text)
    betrag = betrag_finden(text)
    datum = datum_finden(text)

    rc = REVERSE_CHARGE.search(text)
    rc_stelle = (
        _ausschnitt(text, rc.start() - 10, min(len(text), rc.end() + 60))
        if rc
        else None
    )

    # Eine fremde oder mehrdeutige Waehrung sperrt den Betrag.
    #
    # Der Betrag wandert in ein Euro-Feld. "106.18" aus einer Dollarrechnung
    # dort einzutragen waere keine Ungenauigkeit, sondern eine falsche Zahl —
    # und die Umrechnung ist nichts, was diese Datei raten darf (§ 16 Abs. 6
    # UStG verlangt einen bestimmten Kurs, und den kennt sie nicht).
    if betrag.sicher and waehrung.wert not in (None, "EUR"):
        betrag = Fund(
            zustand=MEHRDEUTIG,
            kandidaten=[
                {
                    "wert": betrag.wert,
                    "roh": betrag.roh,
                    "fundstelle": betrag.fundstelle,
                    "hinweis": (
                        f"Der Beleg rechnet in {waehrung.wert}. Der Betrag wird "
                        "nicht übernommen — die Umrechnung in Euro richtet sich "
                        "nach § 16 Abs. 6 UStG und wird hier nicht geraten."
                    ),
                }
            ],
        )
    elif betrag.sicher and waehrung.zustand == MEHRDEUTIG:
        betrag = Fund(
            zustand=MEHRDEUTIG,
            kandidaten=[
                {
                    "wert": betrag.wert,
                    "roh": betrag.roh,
                    "fundstelle": betrag.fundstelle,
                    "hinweis": (
                        "Der Beleg nennt mehrere Währungen. Welcher Betrag der "
                        "geschuldete ist, steht nicht eindeutig darin."
                    ),
                }
            ],
        )

    # Klarnamen, gleiche Machart wie erech_rechnung.fehlende_felder.
    fehlend = []
    if not datum.sicher:
        fehlend.append("Belegdatum")
    if not betrag.sicher:
        fehlend.append("Gesamtbetrag brutto")
    if waehrung.zustand == NICHT_GEFUNDEN:
        fehlend.append("Währung")

    return Befund(
        belegdatum=datum,
        betrag_brutto=betrag,
        waehrung=waehrung,
        steuersaetze=steuersaetze_finden(text),
        reverse_charge=bool(rc),
        reverse_charge_fundstelle=rc_stelle,
        fehlende_felder=fehlend,
    )

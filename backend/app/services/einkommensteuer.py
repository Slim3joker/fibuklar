"""Einkommensteuer — vom Gewinn zum zu versteuernden Einkommen.

Die Buchhaltung endet beim Gewinn. Die Einkommensteuer fängt dort erst an:
Der Gewinn ist EINE von sieben Einkunftsarten, und zwischen der Summe der
Einkünfte und der Zahl, auf die der Steuertarif angewendet wird, liegen drei
Zwischenstufen. Diese Aufstellung zeigt den Weg Zeile für Zeile.

**Woher die Zeilen stammen.** Nichts davon ist aus dem Gedächtnis gesetzt:

- Die sieben Einkunftsarten und die vier Stufen (Summe der Einkünfte →
  Gesamtbetrag der Einkünfte → Einkommen → zu versteuerndes Einkommen) stehen
  in § 2 Abs. 1 bis 5 EStG.
- Reihenfolge, Vorzeichen und Wortlaut der Zeilen 2 bis 17 folgen dem Schema
  in R 2 Abs. 1 der Einkommensteuer-Richtlinien, abgerufen am 11.10.2026 aus
  dem Amtlichen Einkommensteuer-Handbuch des BMF (Ausgaben 2024 und 2025,
  Schema in beiden gleich):
  https://esth.bundesfinanzministerium.de/esth/2025/A-Einkommensteuergesetz/II-Einkommen-2-24b/1-Sachliche-Voraussetzungen-fuer-die-Best.-2-2a/Paragraf-2/inhalt.html
- Zeile 13 (§ 15 Abs. 1 AStG) steht im Schema, wird aber nach der amtlichen
  Fußnote seit dem Veranlagungszeitraum 2013 nicht mehr hinzugerechnet. Sie
  bleibt sichtbar, damit die Nummern zum Schema passen, und nimmt keinen
  Betrag an.

**Was aus der Buchhaltung kommt und was nicht.** Aus der Buchhaltung kommt
genau eine Zahl: der Überschuss der Anlage EÜR. Ob er zu den Einkünften aus
Gewerbebetrieb, aus selbständiger Arbeit oder aus Land- und Forstwirtschaft
gehört, weiß die Buchhaltung nicht — der Mandant trägt keine Einkunftsart.
Das wird gefragt und nicht geraten. Alle übrigen Zeilen sind Eingaben.

**Was diese Aufstellung NICHT tut:**

- Sie enthält keine Betragsgrenze und keinen Prozentsatz. Ob ein Abzug
  zusteht und wie hoch er ist, steht in der genannten Vorschrift; eingetragen
  wird der fertige Betrag. Höchstbeträge kommen erst als jahresbezogene,
  geprüfte Stammdaten herein (SPEC § 2, „Betragsgrenzen") — nicht als
  Konstanten in diesem Modul.
- Sie rechnet nur die TARIFLICHE Einkommensteuer (§ 32a EStG, Formel in
  `est_tarif.py`, Zahlen je Jahr aus der Tabelle `est_tarif`) — nach dem
  Grundtarif oder, bei Zusammenveranlagung, nach dem Splitting-Verfahren —
  und darauf den Solidaritätszuschlag (§§ 3, 4 SolzG, Tabelle `est_solz`).
  Nicht die in § 32a Abs. 1 vorbehaltenen Sondervorschriften, keine
  Steuerermäßigungen, keine Kirchensteuer. Was das Finanzamt festsetzt, kann
  deshalb abweichen. Ist für ein Jahr kein Tarif hinterlegt, endet die
  Aufstellung beim zu versteuernden Einkommen und sagt das.
- Zusammenveranlagung heißt hier: EINE Aufstellung für beide Ehegatten
  (§ 26b EStG), in die die Beträge beider gehören. Zwei Spalten gibt es nicht.
- Sie speichert nichts. Die Eingaben sind private Verhältnisse (Lohn,
  Mieten, Kinder) und haben in der Buchhaltung keinen Platz, solange nicht
  entschieden ist, wie sie zu schützen sind.
- Sie ist rein rechnerisch. Negative Einkünfte werden mit positiven
  verrechnet, ohne Verrechnungsbeschränkungen einzelner Vorschriften zu
  prüfen; eine negative Zwischensumme wird ausgewiesen und nicht gedeutet.

Die Erläuterungen sind abstrakt gehalten und kennen keine Stammdaten des
Mandanten (SPEC § 2, StBerG): Sie beschreiben die Zeile, nicht den Fall.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import est_tarif
from app.services import eur as eur_dienst

NULL = Decimal("0.00")
CENT = Decimal("0.01")
GROESSTER_BETRAG = Decimal("9999999999999.99")

QUELLE = (
    "§ 2 Abs. 1 bis 5 EStG; R 2 Abs. 1 EStR "
    "(Amtliches Einkommensteuer-Handbuch 2025)"
)


# Grundtarif oder Splitting-Verfahren (Zusammenveranlagung, § 26b EStG).
VERANLAGUNGEN = ("EINZEL", "ZUSAMMEN")

_HINWEIS_GRUNDTARIF = (
    "Berechnet ist die tarifliche Einkommensteuer nach dem Grundtarif "
    "(§ 32a Abs. 1 EStG)."
)
_HINWEIS_SPLITTING = (
    "Berechnet ist die tarifliche Einkommensteuer nach dem Splitting-Verfahren "
    "(§ 32a Abs. 5 EStG): das Zweifache der Steuer auf die Hälfte des "
    "gemeinsamen zu versteuernden Einkommens. Bei Zusammenveranlagung gehören "
    "die Einkünfte und Abzüge beider Ehegatten in diese eine Aufstellung "
    "(§ 26b EStG)."
)
_HINWEIS_NICHT_ENTHALTEN = (
    "Nicht berücksichtigt sind die in § 32a Abs. 1 EStG vorbehaltenen "
    "Sondervorschriften (§§ 32b, 32d, 34, 34a, 34b und 34c EStG), "
    "Steuerermäßigungen und Anrechnungen (§ 2 Abs. 6 EStG) sowie die "
    "Kirchensteuer. Die festzusetzende Steuer kann deshalb abweichen."
)
_HINWEIS_SOLZ = (
    "Der Solidaritätszuschlag ist auf die hier berechnete tarifliche "
    "Einkommensteuer gerechnet (§§ 3 und 4 SolzG). Maßgeblich ist nach § 3 "
    "Abs. 2 SolzG die Einkommensteuer, die sich mit den Freibeträgen für "
    "Kinder ergäbe — auch dann, wenn sie wegen des Kindergelds nicht abgezogen "
    "werden. Sind Kinder zu berücksichtigen und die Freibeträge in Zeile 15 "
    "nicht eingetragen, ist der Zuschlag hier zu hoch ausgewiesen."
)


class EinkommensteuerFehler(ValueError):
    """Eine Eingabe, mit der sich nicht rechnen lässt."""


@dataclass(frozen=True)
class Einkunftsart:
    """Eine der sieben Einkunftsarten — § 2 Abs. 1 Satz 1 Nr. 1 bis 7 EStG."""

    schluessel: str
    nr: int
    bezeichnung: str
    fundstelle: str
    # Gewinneinkunftsart (§ 2 Abs. 2 Satz 1 Nr. 1 EStG): Nur dorthin kann der
    # Überschuss der Anlage EÜR gehören.
    gewinn: bool
    erlaeuterung: str


EINKUNFTSARTEN: tuple[Einkunftsart, ...] = (
    Einkunftsart(
        "LAND_FORST", 1, "Einkünfte aus Land- und Forstwirtschaft", "§ 13 EStG",
        True,
        "Gewinn aus Land- und Forstwirtschaft.",
    ),
    Einkunftsart(
        "GEWERBE", 2, "Einkünfte aus Gewerbebetrieb", "§ 15 EStG",
        True,
        "Gewinn aus einem gewerblichen Unternehmen, zum Beispiel Handel, "
        "Handwerk oder Online-Shop.",
    ),
    Einkunftsart(
        "SELBSTAENDIG", 3, "Einkünfte aus selbständiger Arbeit", "§ 18 EStG",
        True,
        "Gewinn aus freiberuflicher oder anderer selbständiger Arbeit.",
    ),
    Einkunftsart(
        "NICHTSELBSTAENDIG", 4, "Einkünfte aus nichtselbständiger Arbeit",
        "§ 19 EStG",
        False,
        "Arbeitslohn abzüglich Werbungskosten (§ 2 Abs. 2 Satz 1 Nr. 2 EStG).",
    ),
    Einkunftsart(
        "KAPITAL", 5, "Einkünfte aus Kapitalvermögen", "§ 20 EStG",
        False,
        "Kapitalerträge abzüglich Sparer-Pauschbetrag (§ 20 Abs. 9 EStG). "
        "Erträge, die mit der Abgeltungsteuer besteuert sind, gehören nicht "
        "hierher (§ 2 Abs. 5b EStG).",
    ),
    Einkunftsart(
        "VERMIETUNG", 6, "Einkünfte aus Vermietung und Verpachtung", "§ 21 EStG",
        False,
        "Mieteinnahmen abzüglich Werbungskosten (§ 2 Abs. 2 Satz 1 Nr. 2 EStG).",
    ),
    Einkunftsart(
        "SONSTIGE", 7, "Sonstige Einkünfte", "§ 22 EStG",
        False,
        "Was dazugehört, zählt § 22 EStG auf — zum Beispiel Renten und "
        "private Veräußerungsgeschäfte.",
    ),
)

_ART = {a.schluessel: a for a in EINKUNFTSARTEN}
GEWINNEINKUNFTSARTEN = tuple(a.schluessel for a in EINKUNFTSARTEN if a.gewinn)


@dataclass(frozen=True)
class Schemazeile:
    """Eine Zeile des Schemas in R 2 Abs. 1 EStR, ab Zeile 2.

    `vorzeichen` ist das des Schemas: „–" mindert, „+" erhöht, „=" ist eine
    Zwischensumme. `eingabe` ist False, wo kein Betrag angenommen wird.
    """

    nr: int
    vorzeichen: str
    schluessel: str
    bezeichnung: str
    fundstelle: str
    block: str
    erlaeuterung: str
    eingabe: bool = True


SCHEMA: tuple[Schemazeile, ...] = (
    Schemazeile(
        2, "=", "SUMME_DER_EINKUENFTE", "Summe der Einkünfte", "§ 2 Abs. 3 EStG",
        "EINKUENFTE",
        "Alle sieben Einkunftsarten zusammen. Verluste aus einer Art mindern "
        "hier die Überschüsse der anderen.",
        eingabe=False,
    ),
    Schemazeile(
        3, "–", "ALTERSENTLASTUNGSBETRAG", "Altersentlastungsbetrag", "§ 24a EStG",
        "GESAMTBETRAG",
        "Ein Abzug für ältere Steuerpflichtige. Voraussetzung und Höhe stehen "
        "in § 24a EStG.",
    ),
    Schemazeile(
        4, "–", "ENTLASTUNGSBETRAG_ALLEINERZIEHENDE",
        "Entlastungsbetrag für Alleinerziehende", "§ 24b EStG",
        "GESAMTBETRAG",
        "Für allein stehende Steuerpflichtige, zu deren Haushalt mindestens "
        "ein Kind gehört, für das ihnen Kindergeld oder ein Freibetrag "
        "zusteht.",
    ),
    Schemazeile(
        5, "–", "FREIBETRAG_LAND_FORST", "Freibetrag für Land- und Forstwirte",
        "§ 13 Abs. 3 EStG",
        "GESAMTBETRAG",
        "Einkünfte aus Land- und Forstwirtschaft zählen erst oberhalb eines "
        "Freibetrags, und nur bis zu einer Grenze der Summe der Einkünfte. "
        "Beide Beträge stehen in § 13 Abs. 3 EStG.",
    ),
    Schemazeile(
        6, "+", "HINZURECHNUNGSBETRAG", "Hinzurechnungsbetrag",
        "§ 52 Abs. 2 Satz 3 EStG, § 8 Abs. 5 Satz 2 AIG",
        "GESAMTBETRAG",
        "Betrifft früher abgezogene Verluste ausländischer Betriebsstätten.",
    ),
    Schemazeile(
        7, "=", "GESAMTBETRAG_DER_EINKUENFTE", "Gesamtbetrag der Einkünfte",
        "§ 2 Abs. 3 EStG",
        "GESAMTBETRAG",
        "Die Summe der Einkünfte nach den Abzügen, die an der Person und nicht "
        "an einer Ausgabe hängen.",
        eingabe=False,
    ),
    Schemazeile(
        8, "–", "VERLUSTABZUG", "Verlustabzug", "§ 10d EStG",
        "EINKOMMEN",
        "Verluste aus anderen Jahren (Verlustrücktrag und Verlustvortrag). "
        "Sie werden vor den Sonderausgaben und den außergewöhnlichen "
        "Belastungen abgezogen.",
    ),
    Schemazeile(
        9, "–", "SONDERAUSGABEN", "Sonderausgaben", "§§ 10, 10a, 10b, 10c EStG",
        "EINKOMMEN",
        "Private Ausgaben, die das Gesetz zum Abzug zulässt — zum Beispiel "
        "Beiträge zur Kranken-, Pflege- und Rentenversicherung, Spenden und "
        "Kirchensteuer. Für viele gelten Höchstbeträge.",
    ),
    Schemazeile(
        10, "–", "AUSSERGEWOEHNLICHE_BELASTUNGEN", "Außergewöhnliche Belastungen",
        "§§ 33 bis 33b EStG",
        "EINKOMMEN",
        "Zwangsläufige Aufwendungen, die über das Übliche hinausgehen — zum "
        "Beispiel Krankheitskosten, Unterhalt oder die Pauschbeträge bei "
        "Behinderung.",
    ),
    Schemazeile(
        11, "–", "STEUERBEGUENSTIGUNG_WOHNEN",
        "Steuerbegünstigung der zu Wohnzwecken genutzten Wohnungen, Gebäude "
        "und Baudenkmale sowie der schutzwürdigen Kulturgüter",
        "§§ 10e bis 10i EStG, § 52 Abs. 21 Satz 6 EStG i. d. F. vom 16.4.1997, "
        "§ 7 FördG",
        "EINKOMMEN",
        "Abzugsbeträge für selbst genutzte Baudenkmale, Gebäude in "
        "Sanierungsgebieten und schutzwürdige Kulturgüter.",
    ),
    Schemazeile(
        12, "+", "ERSTATTUNGSUEBERHAENGE", "Erstattungsüberhänge",
        "§ 10 Abs. 4b Satz 3 EStG",
        "EINKOMMEN",
        "Wird bei bestimmten Sonderausgaben mehr erstattet als im selben Jahr "
        "gezahlt, erhöht der Überhang das Einkommen.",
    ),
    Schemazeile(
        13, "+", "ZUZURECHNENDES_EINKOMMEN_ASTG",
        "Zuzurechnendes Einkommen", "§ 15 Abs. 1 AStG",
        "EINKOMMEN",
        "Steht im Schema, entfällt aber seit dem Veranlagungszeitraum 2013: "
        "Die Hinzurechnung geschieht seither schon bei den Einkünften.",
        eingabe=False,
    ),
    Schemazeile(
        14, "=", "EINKOMMEN", "Einkommen", "§ 2 Abs. 4 EStG",
        "EINKOMMEN",
        "Der Gesamtbetrag der Einkünfte nach Sonderausgaben und "
        "außergewöhnlichen Belastungen.",
        eingabe=False,
    ),
    Schemazeile(
        15, "–", "FREIBETRAEGE_FUER_KINDER", "Freibeträge für Kinder",
        "§§ 31, 32 Abs. 6 EStG",
        "ZVE",
        "Das Existenzminimum eines Kindes wird entweder durch diese "
        "Freibeträge oder durch das Kindergeld freigestellt, nicht durch "
        "beides. Werden die Freibeträge abgezogen, erhöht der Anspruch auf "
        "Kindergeld die Steuer wieder (§ 31 Satz 4 EStG).",
    ),
    Schemazeile(
        16, "–", "HAERTEAUSGLEICH", "Härteausgleich",
        "§ 46 Abs. 3 EStG, § 70 EStDV",
        "ZVE",
        "Betrifft Arbeitnehmer mit geringen Einkünften, von denen keine "
        "Lohnsteuer einbehalten wurde. Die Grenze steht in § 46 Abs. 3 EStG.",
    ),
    Schemazeile(
        17, "=", "ZU_VERSTEUERNDES_EINKOMMEN", "Zu versteuerndes Einkommen",
        "§ 2 Abs. 5 EStG",
        "ZVE",
        "Die Bemessungsgrundlage für die tarifliche Einkommensteuer.",
        eingabe=False,
    ),
)

# Was eingegeben werden darf: die Einkunftsarten und die Schemazeilen mit
# `eingabe`. Die Einkunftsart, in die der Gewinn läuft, fällt je Aufruf weg.
_EINGABE_SCHEMA = {z.schluessel: z for z in SCHEMA if z.eingabe}


@dataclass
class Zeile:
    """Eine Zeile der fertigen Aufstellung."""

    # Nummer im Schema R 2 Abs. 1 EStR; die Einkunftsarten tragen die Nummer
    # aus § 2 Abs. 1 Satz 1 EStG.
    nr: int
    art: str  # EINKUNFTSART | ABZUG | HINZURECHNUNG | SUMME | ENTFAELLT
    vorzeichen: str
    schluessel: str
    bezeichnung: str
    fundstelle: str
    block: str
    erlaeuterung: str
    betrag: Decimal
    eingabe: bool
    aus_buchhaltung: bool = False
    # Aus Teilbeträgen gerechnet statt eingetragen — die Einkünfte aus
    # nichtselbständiger Arbeit (Arbeitslohn minus Werbungskosten oder
    # Arbeitnehmer-Pauschbetrag, § 9a EStG).
    gerechnet: bool = False


@dataclass
class Ermittlung:
    veranlagungszeitraum: int
    gewinn_einkunftsart: str
    gewinn: Decimal
    zeilen: list[Zeile]
    summe_der_einkuenfte: Decimal
    gesamtbetrag_der_einkuenfte: Decimal
    einkommen: Decimal
    zu_versteuerndes_einkommen: Decimal
    hinweise: list[str] = field(default_factory=list)
    quelle: str = QUELLE
    # Tarifliche Einkommensteuer nach dem Grundtarif; None, wenn für das Jahr
    # kein Tarif hinterlegt ist.
    steuer: est_tarif.Steuerbetrag | None = None
    tarif: est_tarif.Tarif | None = None
    veranlagung: str = "EINZEL"
    # Solidaritätszuschlag auf die tarifliche Einkommensteuer; None, wenn für
    # das Jahr kein Tarif oder keine Zuschlagswerte hinterlegt sind.
    zuschlag: est_tarif.Zuschlag | None = None
    solz: est_tarif.Solz | None = None
    # Je Person (bei Zusammenveranlagung bis zu zwei) der Weg vom Arbeitslohn
    # zu den Einkünften; None, wenn die Zeile als fertiger Betrag kam.
    arbeitslohn: list[est_tarif.Arbeitslohn] | None = None
    an_pauschbetrag: est_tarif.AnPauschbetrag | None = None


def _pruefe_veranlagung(veranlagung: str) -> None:
    if veranlagung not in VERANLAGUNGEN:
        raise EinkommensteuerFehler(
            "Die Veranlagung ist entweder die Einzelveranlagung oder die "
            "Zusammenveranlagung von Ehegatten (§ 26 EStG)."
        )


def _pruefe_eingaben(
    gewinn_einkunftsart: str, eingaben: dict[str, Decimal]
) -> dict[str, Decimal]:
    if gewinn_einkunftsart not in GEWINNEINKUNFTSARTEN:
        raise EinkommensteuerFehler(
            "Der Gewinn gehört zu den Einkünften aus Gewerbebetrieb, aus "
            "selbständiger Arbeit oder aus Land- und Forstwirtschaft "
            "(§ 2 Abs. 2 Satz 1 Nr. 1 EStG). Bitte eine davon wählen."
        )
    sauber: dict[str, Decimal] = {}
    for schluessel, betrag in eingaben.items():
        if schluessel == gewinn_einkunftsart:
            raise EinkommensteuerFehler(
                f"„{_ART[schluessel].bezeichnung}“ kommt aus der Buchhaltung "
                "und nimmt keine Eingabe an."
            )
        if schluessel not in _ART and schluessel not in _EINGABE_SCHEMA:
            raise EinkommensteuerFehler(
                f"„{schluessel}“ ist keine Zeile, in die ein Betrag gehört."
            )
        # Dieselbe Obergrenze wie NUMERIC(15,2). Darüber rechnet Decimal nicht
        # mehr centgenau, und eine Eingabe ist es ohnehin nicht.
        if not betrag.is_finite() or abs(betrag) > GROESSTER_BETRAG:
            raise EinkommensteuerFehler(
                f"„{schluessel}“: Das ist kein gültiger Betrag."
            )
        if betrag != betrag.quantize(CENT):
            raise EinkommensteuerFehler(
                f"„{schluessel}“: Beträge haben höchstens zwei Nachkommastellen."
            )
        # Einkünfte dürfen negativ sein (Verlust). Abzüge und Hinzurechnungen
        # tragen ihr Vorzeichen in der Zeile — ein Minus davor wäre doppelt.
        if schluessel in _EINGABE_SCHEMA and betrag < 0:
            raise EinkommensteuerFehler(
                f"„{_EINGABE_SCHEMA[schluessel].bezeichnung}“: Der Betrag wird "
                "ohne Vorzeichen eingetragen; die Zeile zieht ihn selbst ab "
                "oder rechnet ihn hinzu."
            )
        sauber[schluessel] = betrag.quantize(CENT)
    return sauber


ARBEITSLOHN_FELDER = ("einnahmen", "werbungskosten", "gewerkschaft")


def _pruefe_arbeitslohn(
    arbeitslohn: list[dict[str, Decimal]] | None,
    *,
    splitting: bool,
    eingaben: dict[str, Decimal],
) -> list[dict[str, Decimal]] | None:
    """Je Person Arbeitslohn, Werbungskosten und Gewerkschaftsbeiträge.

    Eine Person bei Einzelveranlagung, bis zu zwei bei Zusammenveranlagung:
    Jeder Ehegatte hat seinen eigenen Arbeitnehmer-Pauschbetrag.
    """
    if arbeitslohn is None:
        return None
    if "NICHTSELBSTAENDIG" in eingaben:
        raise EinkommensteuerFehler(
            "Die Einkünfte aus nichtselbständiger Arbeit werden aus Arbeitslohn "
            "und Werbungskosten gerechnet und nicht zusätzlich als fertiger "
            "Betrag angenommen."
        )
    grenze = 2 if splitting else 1
    if len(arbeitslohn) > grenze:
        raise EinkommensteuerFehler(
            "Bei Zusammenveranlagung gibt es den Arbeitslohn für bis zu zwei "
            "Personen, bei Einzelveranlagung für eine."
        )
    sauber: list[dict[str, Decimal]] = []
    for person in arbeitslohn:
        unbekannt = set(person) - set(ARBEITSLOHN_FELDER)
        if unbekannt:
            raise EinkommensteuerFehler(
                f"„{sorted(unbekannt)[0]}“ gehört nicht zum Arbeitslohn."
            )
        zeile: dict[str, Decimal] = {}
        for feld in ARBEITSLOHN_FELDER:
            wert = person.get(feld, NULL)
            if not wert.is_finite() or abs(wert) > GROESSTER_BETRAG:
                raise EinkommensteuerFehler(f"Arbeitslohn, {feld}: kein gültiger Betrag.")
            if wert != wert.quantize(CENT):
                raise EinkommensteuerFehler(
                    f"Arbeitslohn, {feld}: Beträge haben höchstens zwei Nachkommastellen."
                )
            if wert < 0:
                raise EinkommensteuerFehler(
                    f"Arbeitslohn, {feld}: Der Betrag wird ohne Vorzeichen eingetragen."
                )
            zeile[feld] = wert.quantize(CENT)
        sauber.append(zeile)
    return sauber


def rechnen(
    *,
    jahr: int,
    gewinn: Decimal,
    gewinn_einkunftsart: str,
    eingaben: dict[str, Decimal] | None = None,
    tarif: est_tarif.Tarif | None = None,
    solz: est_tarif.Solz | None = None,
    veranlagung: str = "EINZEL",
    arbeitslohn: list[dict[str, Decimal]] | None = None,
    an_pauschbetrag: est_tarif.AnPauschbetrag | None = None,
) -> Ermittlung:
    """Das Schema R 2 Abs. 1 EStR, ohne Datenbank.

    Getrennt von `ermitteln`, damit die Rechnung selbst prüfbar ist: Hier
    steckt keine Buchhaltung drin, nur Addition in der Reihenfolge des
    Schemas.
    """
    eingaben = _pruefe_eingaben(gewinn_einkunftsart, eingaben or {})
    _pruefe_veranlagung(veranlagung)
    splitting = veranlagung == "ZUSAMMEN"
    personen = _pruefe_arbeitslohn(arbeitslohn, splitting=splitting, eingaben=eingaben)
    lohn = (
        None
        if personen is None
        else [
            est_tarif.arbeitslohn(
                an_pauschbetrag, p["einnahmen"], p["werbungskosten"], p["gewerkschaft"]
            )
            for p in personen
        ]
    )
    gewinn = gewinn.quantize(CENT)

    zeilen: list[Zeile] = []
    laufend = NULL
    for art in EINKUNFTSARTEN:
        aus_buchhaltung = art.schluessel == gewinn_einkunftsart
        gerechnet = art.schluessel == "NICHTSELBSTAENDIG" and lohn is not None
        if aus_buchhaltung:
            betrag = gewinn
        elif gerechnet:
            betrag = sum((person.einkuenfte for person in lohn), NULL)
        else:
            betrag = eingaben.get(art.schluessel, NULL)
        laufend += betrag
        zeilen.append(
            Zeile(
                nr=art.nr,
                art="EINKUNFTSART",
                vorzeichen="",
                schluessel=art.schluessel,
                bezeichnung=art.bezeichnung,
                fundstelle=art.fundstelle,
                block="EINKUENFTE",
                erlaeuterung=art.erlaeuterung,
                betrag=betrag,
                eingabe=not (aus_buchhaltung or gerechnet),
                aus_buchhaltung=aus_buchhaltung,
                gerechnet=gerechnet,
            )
        )

    stufen: dict[str, Decimal] = {}
    for z in SCHEMA:
        if z.vorzeichen == "=":
            stufen[z.schluessel] = laufend
            betrag, art_ = laufend, "SUMME"
        elif not z.eingabe:
            betrag, art_ = NULL, "ENTFAELLT"
        else:
            betrag = eingaben.get(z.schluessel, NULL)
            if z.vorzeichen == "+":
                laufend += betrag
                art_ = "HINZURECHNUNG"
            else:
                laufend -= betrag
                art_ = "ABZUG"
        zeilen.append(
            Zeile(
                nr=z.nr,
                art=art_,
                vorzeichen=z.vorzeichen,
                schluessel=z.schluessel,
                bezeichnung=z.bezeichnung,
                fundstelle=z.fundstelle,
                block=z.block,
                erlaeuterung=z.erlaeuterung,
                betrag=betrag,
                eingabe=z.eingabe,
            )
        )

    hinweise = [
        "Die Zeilen folgen § 2 EStG und dem Schema in R 2 Abs. 1 der "
        "Einkommensteuer-Richtlinien (Amtliches Einkommensteuer-Handbuch 2025).",
        "Aus der Buchhaltung kommt nur der Gewinn. Alle anderen Beträge sind "
        "Eingaben; ob ein Abzug zusteht und wie hoch er sein darf, prüft diese "
        "Aufstellung nicht. Voraussetzungen und Höchstbeträge stehen in der "
        "Vorschrift, die an der Zeile genannt ist.",
        (_HINWEIS_SPLITTING if splitting else _HINWEIS_GRUNDTARIF)
        + " "
        + _HINWEIS_NICHT_ENTHALTEN
        if tarif
        else f"Für {jahr} ist kein Einkommensteuertarif hinterlegt. Die "
        "Aufstellung endet deshalb beim zu versteuernden Einkommen, der "
        "Bemessungsgrundlage für die tarifliche Einkommensteuer "
        "(§ 2 Abs. 5 EStG).",
        "Die Eingaben werden nicht gespeichert. Übermittelt wird nichts.",
        "Gerechnet wird rein rechnerisch: Verluste einer Einkunftsart mindern "
        "die Überschüsse der anderen, ohne dass Verrechnungsbeschränkungen "
        "einzelner Vorschriften geprüft werden.",
    ]
    negativ = [
        z.bezeichnung
        for z in zeilen
        if z.art == "SUMME" and z.betrag < 0
    ]
    if negativ:
        hinweise.insert(
            0,
            "Negative Zwischensumme (" + ", ".join(negativ) + "): Die "
            "Aufstellung rechnet mit dem negativen Betrag weiter. Wie ein "
            "Verlust in andere Jahre übertragen wird, regelt § 10d EStG — "
            "Abzüge, die in diesem Jahr ins Leere gehen, überträgt er nicht.",
        )

    zve = stufen["ZU_VERSTEUERNDES_EINKOMMEN"]
    steuer = est_tarif.steuer(tarif, zve, splitting=splitting) if tarif else None
    zuschlag = None
    if steuer and solz:
        zuschlag = est_tarif.solidaritaetszuschlag(
            solz, steuer.betrag, splitting=splitting
        )
        hinweise.append(_HINWEIS_SOLZ)
        if not solz.verifiziert:
            hinweise.insert(
                0,
                f"Die Werte zum Solidaritätszuschlag für {jahr} sind NICHT gegen "
                "den Gesetzestext geprüft.",
            )
    elif steuer:
        hinweise.append(
            f"Für {jahr} sind keine Werte zum Solidaritätszuschlag hinterlegt; "
            "er ist deshalb nicht ausgewiesen."
        )
    if tarif and gewinn_einkunftsart == "GEWERBE":
        hinweise.append(
            "Bei Einkünften aus Gewerbebetrieb ermäßigt sich die tarifliche "
            "Einkommensteuer, soweit Gewerbesteuer festgesetzt ist (§ 35 EStG). "
            "Diese Ermäßigung ist hier nicht abgezogen."
        )
    if lohn is not None and an_pauschbetrag is None:
        hinweise.insert(
            0,
            f"Für {jahr} ist kein Arbeitnehmer-Pauschbetrag hinterlegt. Vom "
            "Arbeitslohn sind nur die eingetragenen Werbungskosten abgezogen.",
        )
    elif lohn is not None and not an_pauschbetrag.verifiziert:
        hinweise.insert(
            0,
            f"Der Arbeitnehmer-Pauschbetrag für {jahr} ist NICHT gegen den "
            "Gesetzestext geprüft.",
        )
    if tarif and not tarif.verifiziert:
        hinweise.insert(
            0,
            f"Die Tarifwerte für {jahr} sind NICHT gegen den Gesetzestext "
            "geprüft. Die berechnete Steuer ist ohne Gewähr, bis die Zeile in "
            "est_tarif.csv ein Prüfdatum trägt.",
        )
    return Ermittlung(
        veranlagungszeitraum=jahr,
        gewinn_einkunftsart=gewinn_einkunftsart,
        gewinn=gewinn,
        zeilen=zeilen,
        summe_der_einkuenfte=stufen["SUMME_DER_EINKUENFTE"],
        gesamtbetrag_der_einkuenfte=stufen["GESAMTBETRAG_DER_EINKUENFTE"],
        einkommen=stufen["EINKOMMEN"],
        zu_versteuerndes_einkommen=zve,
        hinweise=hinweise,
        steuer=steuer,
        tarif=tarif,
        veranlagung=veranlagung,
        zuschlag=zuschlag,
        solz=solz,
        arbeitslohn=lohn,
        an_pauschbetrag=an_pauschbetrag,
    )


def an_pauschbetrag_laden(db: Session, jahr: int) -> est_tarif.AnPauschbetrag | None:
    """Der Arbeitnehmer-Pauschbetrag des Jahres aus `est_an_pauschbetrag` —
    oder None. Kein Rückgriff auf ein anderes Jahr."""
    z = db.execute(
        text(
            "SELECT veranlagungszeitraum, betrag, gewerkschaft_daneben,"
            "       rechtsgrundlage, fundstelle, verifiziert"
            "  FROM est_an_pauschbetrag WHERE veranlagungszeitraum = :j"
        ),
        {"j": jahr},
    ).mappings().first()
    return est_tarif.AnPauschbetrag(**z) if z else None


def solz_laden(db: Session, jahr: int) -> est_tarif.Solz | None:
    """Die Zuschlagszeile des Jahres aus `est_solz` — oder None. Kein
    Rückgriff auf ein anderes Jahr, wie beim Tarif."""
    z = db.execute(
        text(
            "SELECT veranlagungszeitraum, freigrenze_einzel, freigrenze_splitting,"
            "       zuschlagsatz, milderungssatz, rechtsgrundlage, fundstelle,"
            "       verifiziert"
            "  FROM est_solz WHERE veranlagungszeitraum = :j"
        ),
        {"j": jahr},
    ).mappings().first()
    return est_tarif.Solz(**z) if z else None


def tarif_laden(db: Session, jahr: int) -> est_tarif.Tarif | None:
    """Die Tarifzeile des Jahres aus `est_tarif` — oder None, wenn keine da ist.

    Kein Rückgriff auf das Vorjahr: Ein Tarif gilt für genau einen
    Veranlagungszeitraum, und ein geratener wäre eine falsche Steuer mit
    richtigem Rechenweg.
    """
    z = db.execute(
        text(
            "SELECT veranlagungszeitraum, grundfreibetrag,"
            "       zone2_bis, zone2_faktor, zone2_summand,"
            "       zone3_bis, zone3_faktor, zone3_summand, zone3_sockel,"
            "       zone4_bis, zone4_satz, zone4_abzug, zone5_satz, zone5_abzug,"
            "       rechtsgrundlage, fundstelle, verifiziert"
            "  FROM est_tarif WHERE veranlagungszeitraum = :j"
        ),
        {"j": jahr},
    ).mappings().first()
    return est_tarif.Tarif(**z) if z else None


def ermitteln(
    db: Session,
    *,
    mandant_id: UUID,
    jahr: int,
    gewinn_einkunftsart: str,
    eingaben: dict[str, Decimal] | None = None,
    veranlagung: str = "EINZEL",
    arbeitslohn: list[dict[str, Decimal]] | None = None,
) -> Ermittlung:
    """Holt den Gewinn aus der Anlage EÜR und rechnet das Schema durch."""
    # Erst die Eingaben, dann die Buchhaltung: Eine falsche Einkunftsart soll
    # nicht hinter „kein Wirtschaftsjahr angelegt" verschwinden.
    geprueft = _pruefe_eingaben(gewinn_einkunftsart, eingaben or {})
    _pruefe_veranlagung(veranlagung)
    _pruefe_arbeitslohn(
        arbeitslohn, splitting=veranlagung == "ZUSAMMEN", eingaben=geprueft
    )
    try:
        anlage = eur_dienst.berechnen(db, mandant_id=mandant_id, jahr=jahr)
    except ValueError as fehler:
        raise EinkommensteuerFehler(str(fehler)) from fehler

    ergebnis = rechnen(
        jahr=jahr,
        gewinn=anlage.gewinn,
        gewinn_einkunftsart=gewinn_einkunftsart,
        eingaben=eingaben,
        tarif=tarif_laden(db, jahr),
        solz=solz_laden(db, jahr),
        veranlagung=veranlagung,
        arbeitslohn=arbeitslohn,
        an_pauschbetrag=an_pauschbetrag_laden(db, jahr),
    )

    # Der Gewinn ist nur so gut wie die Anlage EÜR, aus der er stammt. Ihre
    # Vorbehalte gehören deshalb nach oben und nicht auf eine andere Seite.
    vorbehalte = [
        f"Der Gewinn stammt aus der Anlage EÜR {jahr} dieser Buchhaltung. Er "
        "ist der Ausgangspunkt für die Erklärung, nicht ihr Ergebnis: "
        "Investitionsabzugsbeträge und von Hand ungekürzt gebuchte, nicht "
        "abziehbare Betriebsausgaben sind darin nicht berücksichtigt.",
    ]
    if anlage.nicht_zugeordnet:
        vorbehalte.append(
            f"{len(anlage.nicht_zugeordnet)} Konten mit Bewegung sind in der "
            "Anlage EÜR keiner Formularzeile zugeordnet und fehlen im Gewinn."
        )
    if not anlage.kontrolle.get("stimmt", True):
        vorbehalte.append(
            "Die Kontrollrechnung der Anlage EÜR geht nicht auf. Der Gewinn "
            "ist zu prüfen, bevor mit ihm weitergerechnet wird."
        )
    ergebnis.hinweise[1:1] = vorbehalte
    return ergebnis

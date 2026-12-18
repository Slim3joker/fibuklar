"""Auswertungen als PDF ausgeben — ein Weg fuer alle.

Die User Story von Sprint 7 lautet: „App gibt mir ein PDF, aus dem ich Zeile
fuer Zeile in ELSTER uebertragen kann." Ausgeliefert wurden bisher JSON und
eine HTML-Tabelle. An dieser Ausgabe haengen drei Planpunkte — S5.6
(Auswertungen), S5.5.5 (Anlage AVEUeR, nach § 4 Abs. 3 S. 5 EStG
Pflichtanlage) und S6.13 (Pflicht-Eigenbeleg der Abschlussbuchungen). Deshalb
steht hier ein **Dokumentmodell** und kein Bericht: Wer den zweiten Bericht
baut, soll nichts am Layout machen muessen.

Warum ReportLab und nicht WeasyPrint, wie der Plan es vorsieht: siehe
`docs/KORREKTUREN.md`, Eintrag PDF-01. Kurz — WeasyPrint braucht Pango, Cairo
und GDK-Pixbuf im Docker-Abbild; das Abbild haelt sich ausdruecklich schlank,
und ein Bericht aus Zahlen in Tabellen braucht keine CSS-Layoutmaschine.

**Was dieses Modul erzwingt, und zwar zentral:**

*Der Vorbehalt steht im Dokument, nicht im Kleingedruckten.* Ein PDF sieht
amtlich aus. Genau deshalb ist es der gefaehrlichste Ort fuer eine unbelegte
Zahl: Wer eine Bildschirmtabelle mit einem Warnhinweis sieht, liest den
Hinweis; wer ein PDF ausdruckt, sieht nur noch das Papier. Traegt eine
Auswertung ungeprueftes Material, bekommt sie einen abgesetzten Kasten
zwischen Kopf und erster Tabelle — nicht wegzuklicken und nicht zu uebersehen.

*Betraege werden hier formatiert, nicht gerechnet.* Die Dienste liefern
cent-genaue Zeichenketten; dieses Modul macht daraus deutsche Schreibweise.
Gerundet wird ausdruecklich kaufmaennisch, damit auch hier nicht Pythons
Voreinstellung ROUND_HALF_EVEN durchschlaegt.

*Keine Datei von aussen.* Gesetzt wird in Helvetica, einer der 14
Standardschriften, die jeder PDF-Betrachter mitbringt. Damit enthaelt das
Abbild keine Schriftdateien, das Dokument keine eingebetteten Fremdinhalte und
der Betrieb keinen Abruf bei einem Schriftanbieter (DSGVO, SECURITY.md § 7).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

CENT = Decimal("0.01")

# Aufzaehlungszeichen. NICHT der Bullet U+2022: Die Standardschriften
# kennen ihn in dieser Kodierung nicht, im PDF stuende dann ein Kaestchen.
PUNKT = "–"

SCHRIFT = "Helvetica"
SCHRIFT_FETT = "Helvetica-Bold"

# Gedeckte Farben. Ein Bericht, der bunt ist, sieht nach Werbung aus; einer,
# der grau ist, nach Beleg.
TINTE = colors.HexColor("#1c1917")
GEDAEMPFT = colors.HexColor("#57534e")
LINIE = colors.HexColor("#d6d3d1")
VORBEHALT_RAND = colors.HexColor("#b45309")
VORBEHALT_FLAECHE = colors.HexColor("#fffbeb")


@dataclass(frozen=True)
class Spalte:
    """Eine Tabellenspalte. `anteil` ist der Anteil an der nutzbaren Breite."""

    titel: str
    anteil: float
    rechts: bool = False


@dataclass(frozen=True)
class Tabelle:
    """Ein Block aus Kopfzeile und Datenzeilen.

    `fett` enthaelt die Indizes der Datenzeilen, die als Summe gesetzt werden.
    Eine Summenzeile muss sich von einer Position unterscheiden — sonst
    addiert der Leser sie versehentlich mit.
    """

    spalten: list[Spalte]
    zeilen: list[list[str]]
    titel: str | None = None
    fett: set[int] = field(default_factory=set)
    trennlinie_vor: set[int] = field(default_factory=set)


@dataclass(frozen=True)
class Auswertung:
    """Ein Bericht, unabhaengig davon, welcher.

    `unverifiziert_wegen` ist der Kern: Steht dort etwas, erscheint der
    Vorbehaltskasten. Leer heisst, dass jede Zahl im Dokument belegt ist.
    """

    titel: str
    mandant: str
    zeitraum: str
    kopfangaben: list[tuple[str, str]] = field(default_factory=list)
    tabellen: list[Tabelle] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)
    unverifiziert_wegen: list[str] = field(default_factory=list)
    quer: bool = False


# ---------------------------------------------------------------------------
# Zahlen
# ---------------------------------------------------------------------------
def betrag(wert: str | Decimal | int | None) -> str:
    """Deutsche Schreibweise: 1.234,56 — leer bleibt leer.

    Kaufmaennisch gerundet, nicht nach Pythons Voreinstellung. Der Unterschied
    betraegt einen Cent und faellt genau dann auf, wenn eine Summe im PDF
    nicht zur Summe auf dem Bildschirm passt.
    """
    if wert is None or wert == "":
        return ""
    try:
        zahl = Decimal(str(wert)).quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return str(wert)

    vorzeichen = "-" if zahl < 0 else ""
    ganz, _, nachkomma = f"{abs(zahl):.2f}".partition(".")
    stellen = []
    while len(ganz) > 3:
        stellen.insert(0, ganz[-3:])
        ganz = ganz[:-3]
    stellen.insert(0, ganz)
    return f"{vorzeichen}{'.'.join(stellen)},{nachkomma}"


def datum(iso: str | None) -> str:
    """2026-03-15 wird 15.03.2026. Ein ISO-Datum liest in Deutschland niemand."""
    if not iso:
        return ""
    teile = iso.split("-")
    if len(teile) != 3:
        return iso
    return f"{teile[2]}.{teile[1]}.{teile[0]}"


# ---------------------------------------------------------------------------
# Absatzformate
# ---------------------------------------------------------------------------
_TITEL = ParagraphStyle(
    "titel", fontName=SCHRIFT_FETT, fontSize=15, leading=19, textColor=TINTE,
    spaceAfter=1 * mm,
)
_UNTERTITEL = ParagraphStyle(
    "untertitel", fontName=SCHRIFT, fontSize=9.5, leading=13, textColor=GEDAEMPFT,
)
_TABELLENTITEL = ParagraphStyle(
    "tabellentitel", fontName=SCHRIFT_FETT, fontSize=10.5, leading=14, textColor=TINTE,
    spaceBefore=5 * mm, spaceAfter=1.5 * mm,
    # Haelt die Ueberschrift beim Tabellenanfang, ohne die ganze Tabelle
    # zusammenzubinden — eine Saldenliste ist laenger als eine Seite.
    keepWithNext=1,
)
_HINWEIS = ParagraphStyle(
    "hinweis", fontName=SCHRIFT, fontSize=8.5, leading=11.5, textColor=GEDAEMPFT,
    alignment=TA_LEFT, spaceAfter=1.2 * mm,
)
_VORBEHALT = ParagraphStyle(
    "vorbehalt", fontName=SCHRIFT, fontSize=9, leading=12.5,
    textColor=colors.HexColor("#78350f"),
)
_VORBEHALT_KOPF = ParagraphStyle(
    "vorbehaltkopf", parent=_VORBEHALT, fontName=SCHRIFT_FETT, spaceAfter=1.5 * mm,
)
_ZELLE = ParagraphStyle(
    "zelle", fontName=SCHRIFT, fontSize=8.5, leading=11, textColor=TINTE,
)
_ZELLE_FETT = ParagraphStyle("zellefett", parent=_ZELLE, fontName=SCHRIFT_FETT)


def _escape(text: str) -> str:
    """Platypus liest Absaetze als Mini-HTML. Ein Kontoname mit `&` bricht es."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


class _Rahmen(BaseDocTemplate):
    """Seitenaufbau. Kopf- und Fusszeile zeichnet `_Leinwand`."""

    def __init__(self, puffer, auswertung: Auswertung):
        seite = landscape(A4) if auswertung.quer else A4
        super().__init__(
            puffer,
            pagesize=seite,
            leftMargin=18 * mm,
            rightMargin=18 * mm,
            topMargin=16 * mm,
            bottomMargin=18 * mm,
            title=f"{auswertung.titel} — {auswertung.mandant}",
            author="FibuKlar",
            subject=auswertung.zeitraum,
        )
        rahmen = Frame(
            self.leftMargin, self.bottomMargin, self.width, self.height, id="inhalt"
        )
        self.addPageTemplates([PageTemplate(id="standard", frames=[rahmen])])


def _kopf_und_fuss(
    leinwand, a: Auswertung, erstellt_am: datetime, seite: int, gesamt: int
) -> None:
    """Zeichnet Kopf- und Fusszeile einer fertigen Seite.

    Die Seitenzahl steht als „Seite 3 von 7" da und nicht nur als „3". Bei
    einem Beleg muss erkennbar sein, ob eine Seite fehlt — das ist der Grund,
    warum Behoerden auf dieser Form bestehen. Die Gesamtzahl kennt man erst,
    wenn der Satz durch ist; deshalb wird hier im zweiten Durchgang gezeichnet
    und nicht waehrend des Umbruchs.
    """
    leinwand.saveState()
    breite, hoehe = leinwand._pagesize

    if seite > 1:
        leinwand.setFont(SCHRIFT, 8)
        leinwand.setFillColor(GEDAEMPFT)
        leinwand.drawString(
            18 * mm, hoehe - 11 * mm, f"{a.titel} · {a.mandant}"
        )
        leinwand.setStrokeColor(LINIE)
        leinwand.line(18 * mm, hoehe - 13 * mm, breite - 18 * mm, hoehe - 13 * mm)

    leinwand.setStrokeColor(LINIE)
    leinwand.line(18 * mm, 13 * mm, breite - 18 * mm, 13 * mm)
    leinwand.setFont(SCHRIFT, 7.5)
    leinwand.setFillColor(GEDAEMPFT)
    leinwand.drawString(
        18 * mm, 9 * mm,
        f"Erstellt am {erstellt_am.strftime('%d.%m.%Y um %H:%M')} mit FibuKlar. "
        "Keine Steuerberatung.",
    )
    leinwand.drawRightString(breite - 18 * mm, 9 * mm, f"Seite {seite} von {gesamt}")
    leinwand.restoreState()


def _leinwand_mit_seitenzahl(a: Auswertung, erstellt_am: datetime):
    """Erzeugt die Leinwandklasse fuer den zweistufigen Satz.

    ReportLab kennt die Gesamtseitenzahl erst am Ende. Der uebliche Weg ist,
    die Seiten zwischenzuhalten und Kopf und Fuss beim Speichern nachzutragen.
    Ein Ersetzen im fertigen PDF waere kein Weg: Die Inhaltsstroeme sind
    komprimiert, und eine geaenderte Laenge zerlegt die Querverweistabelle.
    """

    class _Leinwand(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._seiten: list[dict] = []

        def showPage(self):
            self._seiten.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            gesamt = len(self._seiten)
            for nr, zustand in enumerate(self._seiten, start=1):
                self.__dict__.update(zustand)
                _kopf_und_fuss(self, a, erstellt_am, nr, gesamt)
                super().showPage()
            super().save()

    return _Leinwand


def _vorbehaltskasten(gruende: list[str], breite: float) -> Table:
    inhalt = [
        Paragraph("Diese Auswertung enthält ungeprüfte Angaben", _VORBEHALT_KOPF)
    ]
    for grund in gruende:
        inhalt.append(Paragraph(f"{PUNKT} {_escape(grund)}", _VORBEHALT))
    inhalt.append(
        Paragraph(
            "Vor der Verwendung gegenüber dem Finanzamt gegen die amtliche Quelle "
            "prüfen. Ein Ausdruck sieht verbindlich aus, auch wenn er es nicht ist.",
            _VORBEHALT,
        )
    )
    kasten = Table([[inhalt]], colWidths=[breite])
    kasten.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), VORBEHALT_FLAECHE),
                ("BOX", (0, 0), (-1, -1), 0.9, VORBEHALT_RAND),
                ("LEFTPADDING", (0, 0), (-1, -1), 5 * mm),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5 * mm),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5 * mm),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5 * mm),
            ]
        )
    )
    return kasten


def _tabelle_bauen(t: Tabelle, breite: float) -> list:
    spaltenbreiten = [breite * s.anteil for s in t.spalten]

    kopf = [
        Paragraph(f"<b>{_escape(s.titel)}</b>", _ZELLE) for s in t.spalten
    ]
    daten = [kopf]
    for zeile in t.zeilen:
        stil_index = len(daten) - 1
        stil = _ZELLE_FETT if stil_index in t.fett else _ZELLE
        daten.append([Paragraph(_escape(z), stil) for z in zeile])

    tabelle = Table(
        daten,
        colWidths=spaltenbreiten,
        repeatRows=1,  # Kopfzeile auf jeder Folgeseite wiederholen
        hAlign="LEFT",
    )

    befehle = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, TINTE),
        ("LINEBELOW", (0, 1), (-1, -2), 0.25, LINIE),
        ("TOPPADDING", (0, 0), (-1, -1), 1.6 * mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.6 * mm),
        ("LEFTPADDING", (0, 0), (-1, -1), 1.5 * mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 1.5 * mm),
    ]
    for i, s in enumerate(t.spalten):
        if s.rechts:
            befehle.append(("ALIGN", (i, 0), (i, -1), "RIGHT"))
    for i in sorted(t.fett):
        befehle.append(("LINEABOVE", (0, i + 1), (-1, i + 1), 0.6, TINTE))
    for i in sorted(t.trennlinie_vor):
        befehle.append(("LINEABOVE", (0, i + 1), (-1, i + 1), 0.25, LINIE))
    tabelle.setStyle(TableStyle(befehle))

    bausteine: list = []
    if t.titel:
        # Ueberschrift und die ersten Zeilen bleiben zusammen; eine
        # Ueberschrift allein am Seitenende ist eine verlorene Zeile.
        bausteine.append(Paragraph(_escape(t.titel), _TABELLENTITEL))
    bausteine.append(tabelle)
    return bausteine


def rendern(a: Auswertung, *, erstellt_am: datetime | None = None) -> bytes:
    """Baut das PDF und gibt es als Bytes zurueck."""
    erstellt_am = erstellt_am or datetime.now()
    puffer = BytesIO()
    dokument = _Rahmen(puffer, a)
    breite = dokument.width

    fluss: list = [
        Paragraph(_escape(a.titel), _TITEL),
        Paragraph(f"{_escape(a.mandant)} · {_escape(a.zeitraum)}", _UNTERTITEL),
    ]
    if a.kopfangaben:
        fluss.append(Spacer(1, 2 * mm))
        angaben = Table(
            [[Paragraph(f"<b>{_escape(k)}</b>", _ZELLE), Paragraph(_escape(v), _ZELLE)]
             for k, v in a.kopfangaben],
            colWidths=[breite * 0.28, breite * 0.72],
            hAlign="LEFT",
        )
        angaben.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 0.6 * mm),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6 * mm),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )
        fluss.append(angaben)

    if a.unverifiziert_wegen:
        fluss.append(Spacer(1, 4 * mm))
        fluss.append(_vorbehaltskasten(a.unverifiziert_wegen, breite))

    for t in a.tabellen:
        fluss.append(Spacer(1, 2 * mm))
        fluss.extend(_tabelle_bauen(t, breite))

    if a.hinweise:
        fluss.append(Spacer(1, 6 * mm))
        fluss.append(Paragraph("<b>Hinweise</b>", _TABELLENTITEL))
        for h in a.hinweise:
            fluss.append(Paragraph(f"{PUNKT} {_escape(h)}", _HINWEIS))

    dokument.build(fluss, canvasmaker=_leinwand_mit_seitenzahl(a, erstellt_am))
    return puffer.getvalue()

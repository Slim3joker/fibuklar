"""Den Text aus einem Beleg holen — ohne ihn zu deuten.

Diese Datei hat genau eine Aufgabe: aus den Bytes einer Datei den enthaltenen
Text machen. Was der Text bedeutet, entscheidet `beleg_felder.py`. Die
Trennung ist Absicht — die eine Seite kennt Dateiformate, die andere
Rechnungen, und keine muss von der jeweils anderen wissen.

WARUM ZUERST DIE TEXTEBENE UND ERST DANN OCR

Gemessen am 09.09.2026 an 54 echten Belegen aus Hakans Postfach: **54 von 54
tragen eine Textebene.** Es sind Rechnungen, die per E-Mail kamen — erzeugte
PDFs, kein Papier. Bei ihnen steht der Text bereits in der Datei; ihn durch
eine Bilderkennung zu schicken waere langsamer und ungenauer als ihn
abzulesen.

Die Messung sagt ausdruecklich NICHT, dass nie OCR gebraucht wird. Die
Stichprobe kam aus einem Postfach und enthielt deshalb null Fotos und null
Scans. Fuer die faellt hier `NICHTS_GEFUNDEN` heraus, und der Aufrufer sagt
dem Nutzer ehrlich, dass nichts gelesen werden konnte.

Seit 06.10.2026 tritt dafuer die Texterkennung daneben (`beleg_ocr.py`,
Tesseract): Ein Bild oder eine PDF ohne Textebene geht dorthin, und die
Lesart traegt dann `quelle = 'OCR'` samt Konfidenz. Die Textebene bleibt der
erste Weg — abgelesener Text ist genauer als erkannter.

WARUM SYNCHRON

`extract_text()` ueber eine Rechnung kostet Zehntelsekunden. Der Belegupload
rechnet in derselben Anfrage schon SHA-256 ueber bis zu 20 MB und legt die
Datei in MinIO ab. Ein Arbeitsprozess mit Warteschlange braeuchte Broker und
Worker — zwei Dienste, die `docs/KORREKTUREN.md` unter ARCH-07 ausdruecklich
von der Liste gestrichen hat. Der gekaufte Nutzen waere Nebenlaeufigkeit fuer
jemanden, der ein paar Belege am Tag hochlaedt.

Und der Fall, der langsam waere — der 20-seitige Scan — ist hier gar kein
Zeitproblem: `extract_text()` liefert dort fast nichts, und zwar schnell.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, replace
from decimal import Decimal

from pypdf import PdfReader

from app.services import beleg_ocr

# Ab wie vielen Zeichen je Seite gilt eine Seite als "hat Textebene"?
#
# GEWAEHLT, nicht hergeleitet — und das gehoert dazugesagt. Eine reine
# Bildseite liefert null bis wenige Zeichen; die 54 gemessenen Belege lagen
# zwischen 419 und 3744 Zeichen je Seite. Der Wert trennt die beiden Gruppen
# mit weitem Abstand, ist aber keine Naturkonstante.
TEXTEBENE_MINDESTZEICHEN = 80

# Mehr Seiten liest niemand von Hand nach. Begrenzt ist das LESEN, nicht das
# Aufbewahren — der Beleg wird vollstaendig archiviert.
SEITEN_GRENZE = 30


@dataclass(frozen=True)
class Lesung:
    """Was beim Lesen herauskam — auch wenn nichts herauskam.

    `status` unterscheidet drei Faelle, die nicht dasselbe sind:

      GELESEN          Text gefunden.
      NICHTS_GEFUNDEN  Die Datei liess sich oeffnen, enthaelt aber keine
                       Textebene. Ein Scan oder ein Foto.
      FEHLGESCHLAGEN   Die Datei liess sich nicht oeffnen.

    Ohne die Unterscheidung waere "gelesen, es stand nichts drin" nicht von
    "nie gelesen" zu trennen — und genau das ist der Unterschied, den eine
    Pruefer:in sehen will. Die Werte sind dieselben wie in
    `beleg_extraktion.status`.
    """

    status: str
    text: str
    seiten: int
    zeichen_je_seite: int
    werkzeug: str
    begruendung: str | None = None
    # Woher der Text stammt: abgelesen (TEXTEBENE) oder erkannt (OCR). Die
    # Werte sind die aus `beleg_extraktion.quelle`.
    quelle: str = "TEXTEBENE"
    # Nur bei OCR. Beim Ablesen gibt es keine Konfidenz, und eine erfundene
    # Zahl waere schlechter als keine (CHECK in Migration 0021).
    konfidenz: Decimal | None = None

    @property
    def hat_textebene(self) -> bool:
        """Es gibt Text zum Auswerten — abgelesen oder erkannt."""
        return self.status == "GELESEN"


def werkzeug_fassung() -> str:
    """Welche Fassung gelesen hat — kommt so in `beleg_extraktion.werkzeug`.

    Ohne diese Angabe laesst sich nach einer Verbesserung nicht erklaeren,
    warum zwei Laeufe ueber denselben Beleg verschiedene Werte liefern.
    """
    try:
        from importlib.metadata import version

        return f"pypdf {version('pypdf')}"
    except Exception:  # noqa: BLE001
        return "pypdf (Fassung unbekannt)"


def _mit_texterkennung(ohne: Lesung, bilder_holen) -> Lesung:
    """Versucht die Texterkennung, wo das Ablesen nichts ergab.

    Gibt `ohne` zurueck, ergaenzt um den Grund, wenn auch die Erkennung
    nichts liefert. Wirft nicht — siehe `text_lesen`.
    """
    if not beleg_ocr.verfuegbar():
        return replace(
            ohne,
            begruendung=(ohne.begruendung or "")
            + " Die Texterkennung ist auf diesem Rechner nicht installiert.",
        )
    werkzeug = beleg_ocr.werkzeug_fassung()
    try:
        bilder = bilder_holen()
        if not bilder:
            return replace(
                ohne,
                begruendung=(ohne.begruendung or "")
                + " Darin war auch kein Seitenbild, das sich erkennen ließe.",
            )
        erkennung = beleg_ocr.erkennen(bilder)
    except Exception as fehler:  # noqa: BLE001
        return Lesung(
            status="FEHLGESCHLAGEN",
            text="",
            seiten=ohne.seiten,
            zeichen_je_seite=0,
            werkzeug=werkzeug,
            begruendung=f"Die Texterkennung scheiterte: {fehler}",
            quelle="OCR",
        )

    je_seite = len(erkennung.text) // max(erkennung.seiten, 1)
    if len(erkennung.text.strip()) < beleg_ocr.MINDESTZEICHEN:
        return Lesung(
            status="NICHTS_GEFUNDEN",
            text="",
            seiten=ohne.seiten or erkennung.seiten,
            zeichen_je_seite=je_seite,
            werkzeug=werkzeug,
            begruendung=(
                "Die Texterkennung hat auf diesem Beleg nichts Lesbares "
                "gefunden. Er ist archiviert, ausgelesen wurde nichts."
            ),
            quelle="OCR",
            konfidenz=erkennung.konfidenz,
        )
    return Lesung(
        status="GELESEN",
        text=erkennung.text,
        seiten=ohne.seiten or erkennung.seiten,
        zeichen_je_seite=je_seite,
        werkzeug=werkzeug,
        begruendung=(
            "Per Texterkennung gelesen, nicht abgelesen — einzelne Ziffern "
            "können falsch erkannt sein. Bitte mit dem Beleg vergleichen."
        ),
        quelle="OCR",
        konfidenz=erkennung.konfidenz,
    )


def text_lesen(inhalt: bytes) -> Lesung:
    """Liest den Text eines Belegs: die Textebene einer PDF, sonst per
    Texterkennung. Wirft nicht — ein Misserfolg ist ein Ergebnis.

    Das ist kein bequemer Fang. Der Aufruf steht in derselben Transaktion wie
    das Anlegen des Belegs; wuerde er durchschlagen, koennte eine kaputte PDF
    die Archivierung verhindern. Der Beleg gehoert ins Archiv, ob eine
    Maschine ihn versteht oder nicht — die Aufbewahrungspflicht nach
    § 147 Abs. 1 Nr. 4 AO haengt nicht an seiner Lesbarkeit.
    """
    werkzeug = werkzeug_fassung()

    if not inhalt.startswith(b"%PDF-"):
        ohne = Lesung(
            status="NICHTS_GEFUNDEN",
            text="",
            seiten=0,
            zeichen_je_seite=0,
            werkzeug=werkzeug,
            begruendung="Diese Datei ist keine PDF und trägt keine Textebene.",
        )
        if beleg_ocr.ist_bild(inhalt):
            return _mit_texterkennung(ohne, lambda: [inhalt])
        return ohne

    try:
        leser = PdfReader(io.BytesIO(inhalt))
        seiten_gesamt = len(leser.pages)
        gelesen = leser.pages[:SEITEN_GRENZE]
        text = "\n".join((s.extract_text() or "") for s in gelesen)
        # NUL-Bytes entfernen. Gemessen an echten Anthropic-Rechnungen: pypdf
        # liefert aus deren Schrift-Kodierung \x00 zwischen den Zeichen
        # ("7X3KQ9ZP\x000005"). PostgreSQL speichert kein NUL in einem
        # Textfeld und keines in JSONB — ohne diese Zeile scheitert nicht nur
        # die Lesart, sondern die ganze Transaktion, und mit ihr die
        # Archivierung des Belegs. Das Byte trägt keine Bedeutung; es zu
        # entfernen ist kein Erfinden, sondern das Weglassen von Müll.
        text = text.replace("\x00", "")
    except Exception as fehler:  # noqa: BLE001
        return Lesung(
            status="FEHLGESCHLAGEN",
            text="",
            seiten=0,
            zeichen_je_seite=0,
            werkzeug=werkzeug,
            begruendung=f"Die PDF ließ sich nicht öffnen: {fehler}",
        )

    je_seite = len(text) // max(len(gelesen), 1)
    if je_seite < TEXTEBENE_MINDESTZEICHEN:
        ohne = Lesung(
            status="NICHTS_GEFUNDEN",
            text=text,
            seiten=seiten_gesamt,
            zeichen_je_seite=je_seite,
            werkzeug=werkzeug,
            begruendung=(
                f"In dieser PDF ist keine Textebene enthalten "
                f"({je_seite} Zeichen je Seite). Sie ist eingescannt oder "
                "abfotografiert. Der Beleg ist archiviert, ausgelesen wurde "
                "nichts."
            ),
        )
        return _mit_texterkennung(ohne, lambda: beleg_ocr.bilder_aus_pdf(inhalt))

    return Lesung(
        status="GELESEN",
        text=text,
        seiten=seiten_gesamt,
        zeichen_je_seite=je_seite,
        werkzeug=werkzeug,
        begruendung=(
            f"Nur die ersten {SEITEN_GRENZE} von {seiten_gesamt} Seiten gelesen."
            if seiten_gesamt > SEITEN_GRENZE
            else None
        ),
    )

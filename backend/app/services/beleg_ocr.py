"""Texterkennung fuer Belege ohne Textebene — Fotos und Scans.

`beleg_lesen.py` liest die Textebene einer PDF ab. Wo keine ist (ein Foto vom
Kassenbon, eine eingescannte Rechnung), tritt diese Datei daneben: Sie gibt
das Bild an Tesseract und liefert den erkannten Text samt Konfidenz.

WARUM TESSERACT UND KEIN SPRACHMODELL

Entschieden am 06.10.2026 (KORREKTUREN.md, OCR-01): Tesseract laeuft im
Backend-Abbild mit, braucht keinen zweiten Dienst und verlaesst den Rechner
nicht. Es erkennt Zeichen und deutet nichts — was ein Betrag ist, entscheidet
weiter `beleg_felder.py`, mit Fundstelle. Ein Bildmodell wuerde auch dort
antworten, wo nichts steht.

WARUM EIN UNTERPROZESS

Aufgerufen wird das Programm `tesseract` selbst, nicht eine Python-Huelle.
Die Huelle taete dasselbe und waere eine weitere Abhaengigkeit. Fehlt das
Programm (Entwicklungsrechner), ist das kein Fehler, sondern ein Ergebnis:
Der Beleg bleibt archiviert und gilt als nicht gelesen.

WAS ERKANNT WIRD, IST NICHT GELESEN

Tesseract verwechselt 3 und 8, 1 und 7. Die Lesart traegt deshalb
`quelle = 'OCR'` und die mittlere Konfidenz, und die Oberflaeche sagt bei
jedem so gewonnenen Wert dazu, dass er mit dem Beleg zu vergleichen ist.
"""
from __future__ import annotations

import io
import shutil
import subprocess
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

from pypdf import PdfReader

# Deutsch zuerst, Englisch dazu: Viele Rechnungen kommen von Anbietern, die
# englisch abrechnen. Benutzt wird, was davon installiert ist.
SPRACHEN = ("deu", "eng")

# Ein Beleg hat selten mehr als ein paar Seiten; jede kostet Sekunden. Begrenzt
# ist das LESEN, nicht das Aufbewahren.
SEITEN_GRENZE = 5
ZEIT_GRENZE_SEKUNDEN = 60

# Darunter gilt ein Bild als „nichts erkannt". GEWAEHLT, nicht hergeleitet:
# Ein leerer Scan liefert null bis ein paar Zeichen Rauschen, der kuerzeste
# Kassenbon ein Vielfaches davon.
MINDESTZEICHEN = 20

_BILD_ANFAENGE = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")


class OCRFehlt(RuntimeError):
    """Tesseract ist auf diesem Rechner nicht installiert."""


@dataclass(frozen=True)
class Erkennung:
    text: str
    # Mittlere Wortkonfidenz in Prozent, None wenn kein Wort erkannt wurde.
    konfidenz: Decimal | None
    seiten: int


def ist_bild(inhalt: bytes) -> bool:
    return inhalt.startswith(_BILD_ANFAENGE)


def _programm() -> str | None:
    return shutil.which("tesseract")


def verfuegbar() -> bool:
    return _programm() is not None


@lru_cache(maxsize=1)
def werkzeug_fassung() -> str:
    """Kommt so in `beleg_extraktion.werkzeug`."""
    programm = _programm()
    if not programm:
        return "tesseract (nicht installiert)"
    try:
        aus = subprocess.run(
            [programm, "--version"], capture_output=True, timeout=10, check=False
        )
        erste = (aus.stdout or aus.stderr).decode("utf-8", "replace").splitlines()[0]
        return erste.strip() or "tesseract (Fassung unbekannt)"
    except Exception:  # noqa: BLE001
        return "tesseract (Fassung unbekannt)"


@lru_cache(maxsize=1)
def sprachen() -> str:
    """Die gewuenschten Sprachen, soweit ihre Sprachdaten vorhanden sind.

    Fehlt `deu`, bricht Tesseract sonst mit einem Fehler ab, statt mit dem
    Vorhandenen zu lesen. Ohne jede Uebereinstimmung bleibt Englisch — das
    bringt jede Installation mit.
    """
    programm = _programm()
    if not programm:
        return "eng"
    try:
        aus = subprocess.run(
            [programm, "--list-langs"], capture_output=True, timeout=10, check=False
        )
        vorhanden = set((aus.stdout or aus.stderr).decode("utf-8", "replace").split())
    except Exception:  # noqa: BLE001
        vorhanden = set()
    return "+".join(s for s in SPRACHEN if s in vorhanden) or "eng"


def _tsv_auswerten(tsv: str) -> tuple[str, list[Decimal]]:
    """Macht aus der Wortliste von Tesseract Zeilen — und sammelt die
    Konfidenzen.

    Spalten: level, page_num, block_num, par_num, line_num, word_num, left,
    top, width, height, conf, text. Woerter derselben Zeile teilen sich
    Block, Absatz und Zeilennummer.
    """
    zeilen: list[str] = []
    aktuell: list[str] = []
    schluessel: tuple | None = None
    konfidenzen: list[Decimal] = []
    for roh in tsv.splitlines()[1:]:
        spalten = roh.split("\t")
        if len(spalten) < 12:
            continue
        wort = spalten[11].strip()
        if not wort:
            continue
        try:
            konfidenz = Decimal(spalten[10])
        except Exception:  # noqa: BLE001
            continue
        if konfidenz < 0:
            continue
        ort = (spalten[1], spalten[2], spalten[3], spalten[4])
        if ort != schluessel:
            if aktuell:
                zeilen.append(" ".join(aktuell))
            aktuell, schluessel = [], ort
        aktuell.append(wort)
        konfidenzen.append(konfidenz)
    if aktuell:
        zeilen.append(" ".join(aktuell))
    return "\n".join(zeilen), konfidenzen


def _bild_erkennen(bild: bytes) -> tuple[str, list[Decimal]]:
    programm = _programm()
    if not programm:
        raise OCRFehlt("Tesseract ist nicht installiert.")
    aus = subprocess.run(
        [programm, "stdin", "stdout", "-l", sprachen(), "tsv"],
        input=bild,
        capture_output=True,
        timeout=ZEIT_GRENZE_SEKUNDEN,
        check=False,
    )
    if aus.returncode != 0:
        meldung = aus.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(meldung[-1] if meldung else "Tesseract meldete einen Fehler.")
    return _tsv_auswerten(aus.stdout.decode("utf-8", "replace"))


def bilder_aus_pdf(inhalt: bytes) -> list[bytes]:
    """Die eingebetteten Seitenbilder einer eingescannten PDF.

    Ein Scan ist eine PDF, deren Seiten je ein Bild tragen. Dieses Bild wird
    herausgenommen, statt die Seite neu zu zeichnen — dafuer braeuchte es
    einen PDF-Renderer im Abbild. Je Seite das groesste Bild; Logos und
    Stempel sind kleiner als die Seite selbst.
    """
    bilder: list[bytes] = []
    leser = PdfReader(io.BytesIO(inhalt))
    for seite in leser.pages[:SEITEN_GRENZE]:
        groesstes: bytes | None = None
        for bild in seite.images:
            daten = bild.data
            if groesstes is None or len(daten) > len(groesstes):
                groesstes = daten
        if groesstes:
            bilder.append(groesstes)
    return bilder


def erkennen(bilder: list[bytes]) -> Erkennung:
    """Erkennt den Text mehrerer Seitenbilder. Wirft `OCRFehlt`, wenn das
    Programm fehlt; jeder andere Fehler kommt als Ausnahme hoch und wird vom
    Aufrufer zu einer Lesart mit Begruendung."""
    texte: list[str] = []
    konfidenzen: list[Decimal] = []
    for bild in bilder[:SEITEN_GRENZE]:
        text, k = _bild_erkennen(bild)
        texte.append(text)
        konfidenzen.extend(k)
    mittel = (
        (sum(konfidenzen) / len(konfidenzen)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if konfidenzen
        else None
    )
    # NUL kann PostgreSQL nicht speichern — dieselbe Vorsicht wie beim Ablesen
    # der Textebene.
    return Erkennung(
        text="\n".join(texte).replace("\x00", ""),
        konfidenz=mittel,
        seiten=len(bilder),
    )

"""Tests der Texterkennung — Fotos und Scans.

Tesseract selbst wird hier durch eine Attrappe ersetzt: Geprueft wird, was
FibuKlar aus seiner Antwort macht, und das soll auf jedem Rechner dasselbe
sein. Ein einziger Test ruft das echte Programm auf und wird uebersprungen,
wo es fehlt.
"""
from __future__ import annotations

import io
from decimal import Decimal

import pytest

from app.services import beleg_felder, beleg_lesen, beleg_ocr

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40

BON = (
    "Musterbaecker GmbH\nUSt-IdNr. DE811907980\nRechnungsdatum: 14.03.2026\n"
    "Umsatzsteuer 7 % 7,00 EUR\nGesamtbetrag 107,00 EUR"
)


@pytest.fixture()
def tesseract(monkeypatch):
    """Tut so, als waere Tesseract da, und laesst den Test die Antwort setzen."""

    def setzen(text: str = BON, konfidenz: str = "91.5", fehler: Exception | None = None):
        def erkennen(_bild: bytes):
            if fehler:
                raise fehler
            return text, [Decimal(konfidenz)] if text else []

        monkeypatch.setattr(beleg_ocr, "verfuegbar", lambda: True)
        monkeypatch.setattr(beleg_ocr, "werkzeug_fassung", lambda: "tesseract Attrappe")
        monkeypatch.setattr(beleg_ocr, "_bild_erkennen", erkennen)

    return setzen


def test_ein_foto_wird_per_texterkennung_gelesen(tesseract):
    tesseract()
    lesung = beleg_lesen.text_lesen(PNG)

    assert lesung.status == "GELESEN"
    assert lesung.quelle == "OCR"
    assert lesung.konfidenz == Decimal("91.50")
    assert lesung.werkzeug == "tesseract Attrappe"
    # Der Vorbehalt gehoert zur Lesart: Erkannt ist nicht abgelesen.
    assert "vergleichen" in (lesung.begruendung or "")

    befund = beleg_felder.felder_finden(lesung.text)
    assert befund.betrag_brutto.wert == "107.00"
    assert befund.belegdatum.wert == "2026-03-14"
    assert befund.steuersaetze == ["7"]


def test_ohne_tesseract_bleibt_das_foto_ungelesen_und_sagt_warum(monkeypatch):
    monkeypatch.setattr(beleg_ocr, "verfuegbar", lambda: False)
    lesung = beleg_lesen.text_lesen(PNG)

    assert lesung.status == "NICHTS_GEFUNDEN"
    assert lesung.quelle == "TEXTEBENE"
    assert lesung.konfidenz is None
    assert "nicht installiert" in (lesung.begruendung or "")


def test_ein_fehler_der_texterkennung_ist_ein_ergebnis_kein_absturz(tesseract):
    """Der Beleg gehoert ins Archiv, ob eine Maschine ihn versteht oder nicht."""
    tesseract(fehler=RuntimeError("Bild nicht lesbar"))
    lesung = beleg_lesen.text_lesen(PNG)

    assert lesung.status == "FEHLGESCHLAGEN"
    assert lesung.quelle == "OCR"
    assert "Bild nicht lesbar" in (lesung.begruendung or "")


def test_ein_leeres_bild_heisst_nichts_gefunden(tesseract):
    tesseract(text="  . ")
    lesung = beleg_lesen.text_lesen(PNG)

    assert lesung.status == "NICHTS_GEFUNDEN"
    assert lesung.quelle == "OCR"
    assert lesung.text == ""


def test_eine_pdf_mit_textebene_geht_nicht_durch_die_texterkennung(tesseract, monkeypatch):
    """Abgelesener Text ist genauer als erkannter — die Textebene geht vor."""
    tesseract(fehler=AssertionError("Texterkennung darf hier nicht laufen"))

    class _Seite:
        def extract_text(self):
            return "Rechnung " * 40

    class _Leser:
        def __init__(self, _):
            self.pages = [_Seite()]

    monkeypatch.setattr(beleg_lesen, "PdfReader", _Leser)
    lesung = beleg_lesen.text_lesen(b"%PDF-1.7\n")

    assert lesung.status == "GELESEN"
    assert lesung.quelle == "TEXTEBENE"
    assert lesung.konfidenz is None


def test_eine_eingescannte_pdf_geht_durch_die_texterkennung(tesseract, monkeypatch):
    tesseract()

    class _Seite:
        def extract_text(self):
            return ""

    class _Leser:
        def __init__(self, _):
            self.pages = [_Seite()]

    monkeypatch.setattr(beleg_lesen, "PdfReader", _Leser)
    monkeypatch.setattr(beleg_ocr, "bilder_aus_pdf", lambda _inhalt: [PNG])
    lesung = beleg_lesen.text_lesen(b"%PDF-1.7\n")

    assert lesung.status == "GELESEN"
    assert lesung.quelle == "OCR"
    assert lesung.seiten == 1


def test_die_wortliste_wird_zu_zeilen_und_die_konfidenz_gemittelt():
    kopf = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    tsv = "\n".join(
        [
            kopf,
            "4\t1\t1\t1\t1\t0\t0\t0\t0\t0\t-1\t",
            "5\t1\t1\t1\t1\t1\t0\t0\t0\t0\t90\tGesamtbetrag",
            "5\t1\t1\t1\t1\t2\t0\t0\t0\t0\t80\t107,00",
            "5\t1\t1\t1\t2\t1\t0\t0\t0\t0\t70\tEUR",
        ]
    )
    text, konfidenzen = beleg_ocr._tsv_auswerten(tsv)

    assert text == "Gesamtbetrag 107,00\nEUR"
    assert konfidenzen == [Decimal("90"), Decimal("80"), Decimal("70")]


@pytest.mark.skipif(not beleg_ocr.verfuegbar(), reason="Tesseract nicht installiert")
def test_das_echte_tesseract_liest_einen_gezeichneten_bon():
    """Die Attrappe prueft die Verdrahtung; dieser Test prueft, dass der
    Aufruf des echten Programms stimmt (Parameter, Ein- und Ausgabe)."""
    pil = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont

    try:
        schrift = ImageFont.truetype("DejaVuSans.ttf", 40)
    except OSError:
        try:
            schrift = ImageFont.truetype("arial.ttf", 40)
        except OSError:
            pytest.skip("Keine Schrift zum Zeichnen des Probebelegs vorhanden")

    bild = pil.new("RGB", (1200, 400), "white")
    stift = ImageDraw.Draw(bild)
    for i, zeile in enumerate(
        ["Rechnungsdatum: 14.03.2026", "Umsatzsteuer 7 % 7,00 EUR", "Gesamtbetrag 107,00 EUR"]
    ):
        stift.text((60, 50 + i * 90), zeile, fill="black", font=schrift)
    puffer = io.BytesIO()
    bild.save(puffer, "PNG")

    lesung = beleg_lesen.text_lesen(puffer.getvalue())
    assert lesung.status == "GELESEN", lesung.begruendung
    assert lesung.quelle == "OCR"
    assert lesung.konfidenz is not None
    befund = beleg_felder.felder_finden(lesung.text)
    assert befund.betrag_brutto.wert == "107.00"
    assert befund.belegdatum.wert == "2026-03-14"

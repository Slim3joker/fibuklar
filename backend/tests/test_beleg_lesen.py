"""Tests des Beleg-Lesers.

Der Anlass fuer die wichtigste Zeile hier war ein Live-Fehler: pypdf liefert
aus der Schrift-Kodierung echter Anthropic-Rechnungen NUL-Bytes zwischen den
Zeichen ("7X3KQ9ZP\\x000005"). PostgreSQL speichert kein NUL in einem Textfeld
und keines in JSONB. Ohne die Bereinigung scheiterte nicht nur die Lesart,
sondern die ganze Transaktion — und mit ihr die Archivierung des Belegs.

Getestet wird das mit einem Ersatz-Leser, der NUL liefert. So laeuft die
Bereinigungszeile in `text_lesen` echt, ohne dass eine echte Rechnung mit
Wohnanschrift ins Repository muss.
"""
from __future__ import annotations

import pytest

from app.services import beleg_lesen


@pytest.fixture(autouse=True)
def ohne_texterkennung(monkeypatch):
    """Diese Tests pruefen das Ablesen der Textebene. Ob auf dem Rechner
    Tesseract installiert ist, darf ihr Ergebnis nicht aendern — die
    Texterkennung hat eigene Tests (test_beleg_ocr.py)."""
    from app.services import beleg_ocr

    monkeypatch.setattr(beleg_ocr, "verfuegbar", lambda: False)


class _SeiteMitText:
    def __init__(self, text: str):
        self._text = text

    def extract_text(self) -> str:
        return self._text


class _FakeReader:
    """Ein PdfReader-Ersatz mit vorgegebenen Seiten."""

    seiten_texte: list[str] = []

    def __init__(self, _datenstrom):
        self.pages = [_SeiteMitText(t) for t in type(self).seiten_texte]


@pytest.fixture()
def fake_pdf(monkeypatch):
    """Ersetzt PdfReader durch _FakeReader; der Test setzt die Seitentexte."""
    def setzen(*texte: str):
        _FakeReader.seiten_texte = list(texte)
        monkeypatch.setattr(beleg_lesen, "PdfReader", _FakeReader)
        # Muss mit %PDF- beginnen, sonst greift die Formatpruefung davor.
        return b"%PDF-1.7\nvorgetaeuscht\n"

    return setzen


def test_nul_bytes_werden_entfernt(fake_pdf):
    """Der eigentliche Regressionsschutz.

    Der Text muss danach speicherbar sein — also kein einziges NUL mehr
    enthalten. Der sichtbare Inhalt bleibt, nur das Fuellbyte faellt weg.
    """
    inhalt = fake_pdf(
        "Invoice number 7X3KQ9ZP\x000005\n" + "Rechnungsbetrag 106,18 EUR\n" * 4
    )
    lesung = beleg_lesen.text_lesen(inhalt)

    assert lesung.status == "GELESEN"
    assert "\x00" not in lesung.text
    assert "7X3KQ9ZP0005" in lesung.text, "der sichtbare Inhalt bleibt erhalten"


def test_gewoehnlicher_text_bleibt_unveraendert(fake_pdf):
    inhalt = fake_pdf("Rechnungsdatum 31.08.2026\n" + "Gesamtbetrag 119,00 EUR\n" * 4)
    lesung = beleg_lesen.text_lesen(inhalt)
    assert lesung.status == "GELESEN"
    assert "31.08.2026" in lesung.text


def test_zu_wenig_text_heisst_nichts_gefunden(fake_pdf):
    """Ein Scan ohne Textebene liefert nur ein paar Zeichen je Seite."""
    lesung = beleg_lesen.text_lesen(fake_pdf("x"))
    assert lesung.status == "NICHTS_GEFUNDEN"
    assert lesung.begruendung


def test_keine_pdf_wird_nicht_gelesen():
    """Ein Bild ist keine PDF. Ohne Texterkennung wird es archiviert, aber
    nicht ausgelesen — und die Begruendung sagt das."""
    lesung = beleg_lesen.text_lesen(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)
    assert lesung.status == "NICHTS_GEFUNDEN"
    assert "keine PDF" in (lesung.begruendung or "")


def test_kaputte_pdf_ist_ein_ergebnis_kein_absturz(fake_pdf, monkeypatch):
    """Wirft der Leser, ist das FEHLGESCHLAGEN mit Begruendung — nicht eine
    Ausnahme, die den Upload mitreisst."""

    class _Kaputt:
        def __init__(self, _):
            raise ValueError("Querverweistabelle beschädigt")

    monkeypatch.setattr(beleg_lesen, "PdfReader", _Kaputt)
    lesung = beleg_lesen.text_lesen(b"%PDF-1.7\nkaputt")
    assert lesung.status == "FEHLGESCHLAGEN"
    assert "beschädigt" in (lesung.begruendung or "")


def test_das_werkzeug_wird_benannt(fake_pdf):
    """`werkzeug` landet in beleg_extraktion und macht spaetere Laeufe
    erklaerbar."""
    lesung = beleg_lesen.text_lesen(fake_pdf("Gesamtbetrag 10,00 EUR\n" * 6))
    assert lesung.werkzeug.startswith("pypdf")

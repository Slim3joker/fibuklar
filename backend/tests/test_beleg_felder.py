"""Tests der Belegerkennung.

DER WICHTIGSTE TEST STEHT GANZ UNTEN

`test_kein_wert_ohne_fundstelle_im_text` prueft mit hypothesis, dass JEDER
ausgegebene Rohwert woertlich im gelesenen Text vorkommt. Damit ist die Regel
„nichts erfinden" keine Zusage im Docstring mehr, sondern eine Testzeile, die
rot wird.

WORAN SICH DIE BEISPIELE AUSRICHTEN

Sie sind den 54 echten Belegen nachgebaut, die am 09.09.2026 gemessen wurden —
aber sie sind NACHGEBAUT und nicht kopiert. Echte Rechnungen sind
Geschaeftsdaten und gehoeren nicht ins Repository.

Die Formen stammen aus der Messung:

  Anthropic/ElevenLabs   englisch, "Date of issue August 31, 2026",
                         "Total €106.18", Punkt als Dezimaltrenner
  Lovable                "€25.00" und "Total excluding tax €21.01" —
                         zwei verschiedene Zahlen, der Beleg sagt selbst welche
  MediaMarkt             "Nettobetrag Steuerbetrag Bruttobetrag" als
                         KOPFZEILE, darunter "19,00%"
  Gruenhorn              "Gesamtbetrag € ohne MwSt. 51,17"

Jede dieser Formen hat einen frueheren Entwurf zu Fall gebracht.
"""
from __future__ import annotations

import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.services import beleg_felder as f

# ---------------------------------------------------------------------------
# Nachgebaute Belege — die Zeilenform kommt von pypdf, das jede Tabellenzelle
# auf eine eigene Zeile setzt.
# ---------------------------------------------------------------------------
ENGLISCH_EUR = """Invoice
Invoice number 7X3KQ9ZP 0005
Date of issue August 31, 2026
Date due August 31, 2026
Bill to
Musterfirma
Description Qty Unit price Tax Amount
Max plan
1 €180.00 0% €180.00
Subtotal €106.18
Total €106.18
Amount due €106.18
Tax to be paid on reverse charge basis
"""

ENGLISCH_USD = """Invoice
Date of issue March 2, 2026
Description Amount
Creator plan $11.00
Subtotal $11.00
Total excluding tax $11.00
Total $11.00
Amount due $11.00
"""

ENGLISCH_NETTO_ANDERS = """Invoice
Date of issue June 3, 2026
Starter plan €25.00
Subtotal €25.00
Total excluding tax €21.01
Total €25.00
Amount due €25.00
"""

DEUTSCH_EINFACH = """Rechnung
Rechnungsdatum 28.05.2026
Pos Bezeichnung Satz Betrag
1 Kraftstoff 19 % 59,83
Gesamtbetrag
71,20
"""

DEUTSCH_KOPFZEILE = """TAX INVOICE
Rechnungsdatum 25.08.2026
Nettobetrag
Steuerbetrag
Bruttobetrag
19,00%
28,56 EUR
5,42
"""

DEUTSCH_OHNE_MWST = """Rechnung A-447-26116659
Rechnungsdatum 16.06.2026
Gesamtbetrag € ohne MwSt.
140,08
Gesamtbetrag
166,70
"""


# ---------------------------------------------------------------------------
# Betrag
# ---------------------------------------------------------------------------
def test_deutscher_beleg_mit_etikett():
    b = f.betrag_finden(DEUTSCH_EINFACH)
    assert b.zustand == f.GELESEN
    assert b.wert == "71.20"
    assert "Gesamtbetrag" in b.fundstelle


def test_englischer_beleg_mit_punkt_als_dezimaltrenner():
    """Der Fall, an dem ein rein deutsches Regelwerk nichts fand."""
    b = f.betrag_finden(ENGLISCH_EUR)
    assert b.zustand == f.GELESEN
    assert b.wert == "106.18"


def test_der_beleg_sagt_selbst_welche_zahl_netto_ist():
    """Der wichtigste Einzelfund der Messung.

    "Total excluding tax €21.01" neben "Total €25.00" — zwei verschiedene
    Zahlen, und der Beleg schreibt daneben, welche welche ist. Das zu lesen
    ist kein Raten. Diese eine Regel hat in der Messung 21 von 54 Belegen von
    "muss fragen" nach "sicher" bewegt.
    """
    b = f.betrag_finden(ENGLISCH_NETTO_ANDERS)
    assert b.zustand == f.GELESEN
    assert b.wert == "25.00", "der Nettowert 21.01 darf nicht gewinnen"


def test_spaltenueberschrift_ist_kein_etikett():
    """"Nettobetrag Steuerbetrag Bruttobetrag" ist eine KOPFZEILE.

    Ein frueherer Entwurf hatte "bruttobetrag" als Schluesselwort und las
    daraufhin die 19,00 direkt darunter — den Steuersatz. Hier darf nichts
    herauskommen; das Feld bleibt leer und der Nutzer traegt es ein.
    """
    b = f.betrag_finden(DEUTSCH_KOPFZEILE)
    assert b.zustand == f.NICHT_GEFUNDEN


def test_prozentzahl_ist_kein_betrag():
    b = f.betrag_finden("Gesamtbetrag\n19,00%\n")
    assert b.zustand == f.NICHT_GEFUNDEN


def test_subtotal_ist_nicht_total():
    """Ohne Wortgrenze traefe "total" auch "Subtotal" — bei einer Rechnung
    mit Rabatt sind das zwei verschiedene Zahlen."""
    b = f.betrag_finden("Subtotal\n90,00\nTotal\n107,10\n")
    assert b.zustand == f.GELESEN
    assert b.wert == "107.10"


def test_zwei_verschiedene_summen_werden_zur_frage():
    b = f.betrag_finden("Gesamtbetrag\n50,00\nRechnungsbetrag\n60,00\n")
    assert b.zustand == f.MEHRDEUTIG
    assert {k["wert"] for k in b.kandidaten} == {"50.00", "60.00"}


def test_ohne_etikett_kein_betrag():
    """"Die groesste Zahl auf der Seite" ist die Regel, die bei einer
    Rabattzeile oder einem Vorjahresvergleich still danebenliegt."""
    b = f.betrag_finden("Umsatz Vorjahr\n9999,00\nLeistung\n50,00\n")
    assert b.zustand == f.NICHT_GEFUNDEN


# ---------------------------------------------------------------------------
# Datum
# ---------------------------------------------------------------------------
def test_deutsches_datum_mit_etikett():
    d = f.datum_finden(DEUTSCH_EINFACH)
    assert d.zustand == f.GELESEN
    assert d.wert == "2026-05-28"


def test_englischer_monatsname():
    d = f.datum_finden(ENGLISCH_EUR)
    assert d.zustand == f.GELESEN
    assert d.wert == "2026-08-31"


@pytest.mark.parametrize(
    "text,erwartet",
    [
        ("Rechnungsdatum 01.02.2026", "2026-02-01"),
        ("Belegdatum 2026-02-01", "2026-02-01"),
        ("Date of issue February 1, 2026", "2026-02-01"),
        ("Rechnungsdatum 1. Februar 2026", "2026-02-01"),
    ],
)
def test_die_vier_schreibweisen(text, erwartet):
    assert f.datum_finden(text).wert == erwartet


def test_mehrdeutige_schreibweise_wird_nicht_gedeutet():
    """03/04/2026 ist deutsch wie amerikanisch lesbar. Es zu deuten hiesse
    raten — also wird es gar nicht erst als Datum erkannt."""
    d = f.datum_finden("Rechnungsdatum 03/04/2026")
    assert d.zustand == f.NICHT_GEFUNDEN


def test_kein_stiller_rueckfall_auf_heute():
    """Ein Belegdatum bestimmt bei der EUeR das Wirtschaftsjahr. "Heute"
    waere dort eine erfundene Angabe mit steuerlicher Wirkung."""
    d = f.datum_finden("Vielen Dank für Ihren Einkauf.")
    assert d.zustand == f.NICHT_GEFUNDEN
    assert d.wert is None


def test_zwei_etikettierte_daten_werden_zur_frage():
    d = f.datum_finden("Rechnungsdatum 01.02.2026\nLeistungsdatum 15.03.2026")
    assert d.zustand == f.MEHRDEUTIG


# ---------------------------------------------------------------------------
# Waehrung — 18 von 54 gemessenen Belegen fuehrten Dollar
# ---------------------------------------------------------------------------
def test_fremdwaehrung_sperrt_den_betrag():
    """Der Betrag wandert in ein Euro-Feld. "11.00" aus einer Dollarrechnung
    dort einzutragen waere keine Ungenauigkeit, sondern eine falsche Zahl."""
    b = f.felder_finden(ENGLISCH_USD)
    assert b.waehrung.wert == "USD"
    assert b.betrag_brutto.zustand == f.MEHRDEUTIG
    assert "16 Abs. 6" in b.betrag_brutto.kandidaten[0]["hinweis"]
    assert "Gesamtbetrag brutto" in b.fehlende_felder


def test_euro_laesst_den_betrag_durch():
    b = f.felder_finden(ENGLISCH_EUR)
    assert b.waehrung.wert == "EUR"
    assert b.betrag_brutto.zustand == f.GELESEN


def test_ein_dollarzeichen_im_bytemuell_ist_keine_waehrung():
    """Gemessen an einer echten CHECK24-Rechnung.

    Sie ist durchgaengig in Euro, aber beim Auslesen schlug ein eingebetteter
    Datenstrom in den Text durch und brachte ein Dollarzeichen mit. Ohne die
    Bindung an eine benachbarte Zahl machte das die Waehrung mehrdeutig — und
    degradierte einen richtig gelesenen Betrag zur Rueckfrage.
    """
    muell = "Gesamtbetrag 571,00 EUR\nKundennr \x80B^^^B\x80\x01P/B\x07$;0\x0fTC\x16o*/0}f]H"
    assert f.waehrung_finden(muell).wert == "EUR"


def test_echte_doppelwaehrung_bleibt_mehrdeutig():
    """Die Gegenprobe. ElevenLabs rechnet in Dollar und weist die deutsche
    Umsatzsteuer zusaetzlich in Euro aus — hier ist wirklich nicht ohne
    Deutung zu sagen, welcher Betrag der geschuldete ist."""
    echt = "VAT - Germany 19% on $11.00 $2.09 €1.77\nTotal $13.09 USD due"
    assert f.waehrung_finden(echt).zustand == f.MEHRDEUTIG


# ---------------------------------------------------------------------------
# Reverse Charge — vier der 54 nannten es woertlich
# ---------------------------------------------------------------------------
def test_reverse_charge_wird_erkannt():
    b = f.felder_finden(ENGLISCH_EUR)
    assert b.reverse_charge is True
    assert "reverse charge" in (b.reverse_charge_fundstelle or "").lower()


def test_ohne_hinweis_kein_reverse_charge():
    assert f.felder_finden(DEUTSCH_EINFACH).reverse_charge is False


@pytest.mark.parametrize(
    "text",
    [
        "Tax to be paid on reverse charge basis",
        "Reverse-Charge-Verfahren",
        "Steuerschuldnerschaft des Leistungsempfängers",
        "Umkehr der Steuerschuld nach § 13b UStG",
    ],
)
def test_die_schreibweisen_des_hinweises(text):
    assert f.felder_finden(text).reverse_charge is True


# ---------------------------------------------------------------------------
# Steuersaetze
# ---------------------------------------------------------------------------
def test_nur_deutsche_steuersaetze():
    """Ein Beleg, der 2,5 % nennt, meint keinen deutschen Umsatzsteuersatz.
    Die Zahl zu uebernehmen waere eine Einladung, einen Steuerschluessel zu
    erfinden."""
    assert f.steuersaetze_finden("19 % und 7 % und 2,5 % und 21 %") == ["7", "19"]


# ---------------------------------------------------------------------------
# Der Waechter
# ---------------------------------------------------------------------------
@settings(max_examples=200, deadline=None)
@given(
    st.text(
        alphabet=st.characters(
            min_codepoint=32, max_codepoint=250, blacklist_categories=("Cs",)
        ),
        max_size=600,
    )
)
def test_kein_wert_ohne_fundstelle_im_text(text):
    """Die Regel „nichts erfinden" als Testzeile.

    Jeder Rohwert, den die Erkennung ausgibt, muss WOERTLICH im gelesenen Text
    vorkommen. Eine Regel darf Kandidaten auswaehlen; einen Wert erzeugen darf
    sie nicht.

    Beim Datum wird die Fundstelle geprueft und nicht der Wert: Der Wert ist
    die ISO-Form (2026-08-31), im Text stand vielleicht "August 31, 2026" —
    eine Umschreibung derselben Angabe, keine neue. Die Fundstelle ist der
    Beweis, dass es sie gab.
    """
    befund = f.felder_finden(text)

    if befund.betrag_brutto.roh is not None:
        assert befund.betrag_brutto.roh in text
    for k in befund.betrag_brutto.kandidaten:
        if "roh" in k:
            assert k["roh"] in text

    for fund in (befund.belegdatum, befund.betrag_brutto):
        if fund.fundstelle:
            # Die Fundstelle ist normalisiert (Mehrfach-Leerraum zusammen-
            # gezogen), deshalb Wort fuer Wort geprueft.
            for wort in fund.fundstelle.split():
                assert wort in text

    if befund.waehrung.wert:
        assert befund.waehrung.zustand == f.GELESEN


def test_nichts_gefunden_ist_der_normalfall_bei_unsinn():
    """Die Gegenprobe zum Waechter: Auf beliebigem Text soll die Erkennung
    NICHTS behaupten, nicht irgendetwas."""
    befund = f.felder_finden("Lorem ipsum dolor sit amet, consetetur.")
    assert befund.belegdatum.zustand == f.NICHT_GEFUNDEN
    assert befund.betrag_brutto.zustand == f.NICHT_GEFUNDEN
    assert set(befund.fehlende_felder) == {
        "Belegdatum",
        "Gesamtbetrag brutto",
        "Währung",
    }


def test_betraege_sind_zeichenketten_keine_gleitkommazahlen():
    """Der Weg nach aussen fuehrt durch JSON, und eine JSON-Zahl ist ein
    Gleitkommawert. Die Projektregel verlangt Decimal."""
    b = f.felder_finden(DEUTSCH_EINFACH)
    roh = b.als_json()
    assert isinstance(roh["betrag_brutto"]["wert"], str)
    assert b.betrag_brutto.als_decimal() is not None
    assert str(b.betrag_brutto.als_decimal()) == "71.20"

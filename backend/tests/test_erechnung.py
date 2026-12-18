"""Tests des E-Rechnungs-Parsers.

Diese Tests laufen gegen ECHTE Dateien aus der KoSIT-Testsuite und dem
mustangproject-Repository, nicht gegen selbstgebaute. Der Unterschied ist
nicht akademisch: Der erste Lauf gegen echte Dateien hat sofort einen Fehler
aufgedeckt, den eine selbstgeschriebene Testdatei nie gezeigt hätte — ein
XPath-Ausdruck suchte vom Dokumentanfang statt relativ zum Positionsknoten,
sodass jede Rechnungszeile die Daten der ersten zurückgab.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.services.erechnung import (
    ERechnungFehler,
    lesen,
    profil_bewerten,
    summen_pruefen,
    syntax_erkennen,
)

BEISPIELE = Path(__file__).parent / "beispiele"


def _laden(name: str) -> bytes:
    pfad = BEISPIELE / name
    if not pfad.exists():
        pytest.skip(f"Beispieldatei {name} nicht vorhanden")
    return pfad.read_bytes()


# ---------------------------------------------------------------------------
# Syntaxerkennung
# ---------------------------------------------------------------------------
def test_erkennt_cii():
    assert syntax_erkennen(_laden("kosit-cii.xml")) == "CII"


def test_erkennt_ubl():
    assert syntax_erkennen(_laden("kosit-ubl.xml")) == "UBL"


def test_fremdes_xml_wird_abgelehnt():
    with pytest.raises(ERechnungFehler, match="Unbekanntes Wurzelelement"):
        syntax_erkennen(b"<?xml version='1.0'?><etwasAnderes/>")


def test_kaputtes_xml_wird_abgelehnt():
    with pytest.raises(ERechnungFehler, match="kein gültiges XML"):
        syntax_erkennen(b"<offen>ohne Ende")


# ---------------------------------------------------------------------------
# Echte XRechnung, CII-Syntax
# ---------------------------------------------------------------------------
def test_kosit_cii_kopfdaten():
    r = lesen(_laden("kosit-cii.xml"))
    assert r.syntax == "CII"
    assert r.profil_name == "XRechnung"
    assert r.ist_erechnung is True
    assert r.rechnungsnummer == "123456XX"
    assert r.rechnungsdatum.isoformat() == "2016-04-04"
    assert r.typ_code == "380"
    assert r.richtungsfaktor == 1
    assert r.verkaeufer_ustid == "DE 123456789"
    assert r.kaeufer_referenz == "04011000-12345-03"


def test_kosit_cii_betraege():
    r = lesen(_laden("kosit-cii.xml"))
    assert r.betrag_netto == Decimal("314.86")
    assert r.betrag_ust == Decimal("22.04")
    assert r.betrag_brutto == Decimal("336.9")
    assert summen_pruefen(r) == [], "Die Summen der Beispielrechnung müssen aufgehen"


def test_kosit_cii_positionen_sind_verschieden():
    """Der Fehler, den erst die echte Datei zeigte: Jede Position gab die Daten
    der ersten zurück, weil der XPath vom Dokumentanfang suchte."""
    r = lesen(_laden("kosit-cii.xml"))
    assert len(r.positionen) == 2
    bezeichnungen = [p.bezeichnung for p in r.positionen]
    assert len(set(bezeichnungen)) == 2, f"Positionen sind identisch: {bezeichnungen}"
    betraege = [p.zeilenbetrag for p in r.positionen]
    assert betraege == [Decimal("288.79"), Decimal("26.07")]


def test_kosit_cii_steueraufteilung():
    r = lesen(_laden("kosit-cii.xml"))
    assert len(r.steueraufteilung) == 1
    s = r.steueraufteilung[0]
    assert s.kategorie == "S"
    assert s.satz == Decimal("7")
    assert s.steuerbetrag == Decimal("22.04")


# ---------------------------------------------------------------------------
# Dieselbe Rechnung in UBL-Syntax
# ---------------------------------------------------------------------------
def test_ubl_liefert_dieselben_werte_wie_cii():
    """Die KoSIT-Testsuite enthält denselben Geschäftsfall in beiden Syntaxen.
    Ein Parser, der nur eine davon richtig liest, ist unbrauchbar."""
    cii = lesen(_laden("kosit-cii.xml"))
    ubl = lesen(_laden("kosit-ubl.xml"))

    assert ubl.syntax == "UBL"
    assert ubl.rechnungsnummer == cii.rechnungsnummer
    assert ubl.rechnungsdatum == cii.rechnungsdatum
    assert ubl.betrag_netto == cii.betrag_netto
    assert ubl.betrag_ust == cii.betrag_ust
    assert ubl.betrag_brutto == cii.betrag_brutto
    assert ubl.kaeufer_referenz == cii.kaeufer_referenz
    assert len(ubl.positionen) == len(cii.positionen)


def test_ubl_rechnungsnummer_ist_nicht_die_erstbeste_id():
    """In UBL heißen Positions-IDs und Partei-IDs ebenfalls cbc:ID. Wer das
    erstbeste nimmt, liest eine Positionsnummer als Rechnungsnummer."""
    r = lesen(_laden("kosit-ubl.xml"))
    assert r.rechnungsnummer == "123456XX"
    assert r.rechnungsnummer not in ("1", "2")


# ---------------------------------------------------------------------------
# ZUGFeRD/Factur-X mit mehreren Steuersätzen
# ---------------------------------------------------------------------------
def test_facturx_mehrere_steuersaetze():
    r = lesen(_laden("mustang-facturx.xml"))
    assert r.profil_name == "EN 16931 (COMFORT)"
    assert r.ist_erechnung is True
    saetze = sorted(s.satz for s in r.steueraufteilung)
    assert saetze == [Decimal("7.00"), Decimal("19.00")], (
        "Beide Steuersätze müssen erkannt werden — genau dafür ist die Buchung "
        "kopf- und positionsbasiert aufgebaut"
    )
    assert summen_pruefen(r) == []


def test_facturx_positionen_vollstaendig():
    r = lesen(_laden("mustang-facturx.xml"))
    assert len(r.positionen) == 3
    assert [p.position_nr for p in r.positionen] == [1, 2, 3]
    assert len({p.bezeichnung for p in r.positionen}) == 3
    # Die Einheiten stehen als Attribut, nicht als Text
    assert r.positionen[0].einheit == "HUR"
    assert r.positionen[1].einheit == "H87"


def test_facturx_faelligkeit():
    r = lesen(_laden("mustang-facturx.xml"))
    assert r.faellig_am is not None
    assert r.faellig_am.isoformat() == "2020-12-12"


# ---------------------------------------------------------------------------
# Profilbewertung — welche Datei ist überhaupt eine E-Rechnung?
# ---------------------------------------------------------------------------
def test_minimum_ist_keine_erechnung():
    name, gueltig, begruendung = profil_bewerten("urn:factur-x.eu:1p0:minimum")
    assert name == "MINIMUM"
    assert gueltig is False
    assert "§ 14 UStG" in begruendung


def test_basic_wl_ist_keine_erechnung():
    _, gueltig, _ = profil_bewerten("urn:factur-x.eu:1p0:basicwl")
    assert gueltig is False


def test_basic_ist_eine_erechnung():
    _, gueltig, _ = profil_bewerten(
        "urn:cen.eu:en16931:2017#compliant#urn:factur-x.eu:1p0:basic"
    )
    assert gueltig is True


def test_xrechnung_wird_ueber_praefix_erkannt():
    """Die XRechnung-Kennung ändert sich mit jeder Version. Auf das Präfix zu
    prüfen erspart, jede einzeln nachzupflegen."""
    for urn in (
        "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0",
        "urn:cen.eu:en16931:2017#compliant#urn:xoev-de:kosit:standard:xrechnung_2.3",
    ):
        name, gueltig, _ = profil_bewerten(urn)
        assert name == "XRechnung", urn
        assert gueltig is True


def test_unbekanntes_profil_wird_nicht_stillschweigend_akzeptiert():
    name, gueltig, begruendung = profil_bewerten("urn:etwas:voellig:anderes")
    assert gueltig is None, "Unbekannt heißt unbekannt, nicht ja"
    assert "konnte nicht festgestellt werden" in begruendung


def test_fehlendes_profil_wird_gemeldet():
    _, gueltig, begruendung = profil_bewerten(None)
    assert gueltig is None
    assert "keine Spezifikationskennung" in begruendung


# ---------------------------------------------------------------------------
# Summenkontrolle
# ---------------------------------------------------------------------------
def test_falsche_summen_werden_erkannt():
    """Eine E-Rechnung ist maschinenlesbar, aber nicht automatisch richtig."""
    from app.services.erechnung import ERechnung, Steueraufteilung

    r = ERechnung(
        syntax="CII",
        betrag_netto=Decimal("100.00"),
        betrag_ust=Decimal("19.00"),
        betrag_brutto=Decimal("999.00"),  # passt nicht
    )
    warnungen = summen_pruefen(r)
    assert warnungen and "gehen nicht auf" in warnungen[0]

    r2 = ERechnung(
        syntax="CII",
        betrag_ust=Decimal("19.00"),
        steueraufteilung=[Steueraufteilung(steuerbetrag=Decimal("5.00"))],
    )
    warnungen2 = summen_pruefen(r2)
    assert warnungen2 and "einzelnen Sätze" in warnungen2[0]


# ---------------------------------------------------------------------------
# PDF ohne eingebettetes XML
# ---------------------------------------------------------------------------
def test_pdf_ohne_xml_wird_klar_abgelehnt():
    """Eine normale PDF-Rechnung ist keine E-Rechnung. Die Meldung muss das
    erklären, statt nur zu scheitern."""
    pdf = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\nnur eine gewoehnliche PDF\n%%EOF\n"
    with pytest.raises(ERechnungFehler, match="sonstige Rechnung"):
        lesen(pdf)

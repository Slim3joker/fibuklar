"""Tests fuer die Doppel-Erkennung.

Die Texte sind echten Belegen nachgebildet und gekuerzt; Firmen, Namen,
Adressen und Nummern sind erfunden. Geprueft wird die Entscheidung, nicht die
Textwerkzeuge: Was als Doppel gilt und was ausdruecklich nicht, ist die Regel,
an der ein Fehlalarm haengt — und ein Fehlalarm wuerde einen echten Beleg aus
dem Eingang nehmen.
"""
from __future__ import annotations

from app.services.doppelte import (
    _behalten_kandidat,
    _urteil,
    aehnlichkeit,
    beziehung,
    dokumentart,
    dokumentnummer,
    fingerabdruck,
    ist_doppel_grund,
)

# Elektromarkt: die Rechnungsnummer traegt das Datum mit.
ELEKTROMARKT = """EM Musterstadt Hauptstrasse 2 12345 Musterstadt
Lieferadresse Max Muster Musterweg 1 12345 Musterstadt DE
Rechnung
Rechnungsnummer M111-22233-4444-0-25082026
Rechnungsdatum 25.08.2026
Position Artikelnummer Beschreibung Anzahl Steuersatz Einzelpreis Gesamt
"""

# Pruefdienst: dieselbe Rechnung, einmal aus der Mail, einmal gescannt.
PRUEFDIENST = """Commercial Invoice
Invoice No.：2026-09-1234P
Issue Date：2026-09-17
From Muster Quality Services Co., Ltd
To Max Muster Musterweg 1, 12345 Musterstadt
"""

# Abo-Dienst: Betrag und Aufbau jeden Monat gleich, Nummer anders.
ABO_APRIL = """Page 1 of 2
Invoice
Invoice number A1B2C3D40004
Date of issue April 2, 2026
Date due April 2, 2026
Voice Tools Inc. 1 Main Street Springfield
"""
ABO_MAI = ABO_APRIL.replace("A1B2C3D40004", "A1B2C3D40005").replace(
    "April 2, 2026", "May 2, 2026"
)

# Studio: Rechnung und Zahlungsbeleg zu einer Zahlung.
STUDIO_RECHNUNG = """QWER5TZU0001 · 5,00 $ fällig am 2. November 2026 Seite 1 von 1
Rechnung
Rechnungsnummer QWER5TZU0001
Ausstellungsdatum 2. November 2026
Beispiel Studio support@example.com
"""
STUDIO_BELEG = """Seite 1 von 1
Zahlungsbeleg
Rechnungsnummer QWER5TZU0001
Belegnummer 11112222
Bezahlt am 2. November 2026
Beispiel Studio support@example.com
"""


def _beleg(text: str, *, datum: str = "", betrag: str = "", **rest) -> dict:
    eintrag = {
        "id": rest.get("id", "x"),
        "dateiname": rest.get("dateiname", "beleg.pdf"),
        "erfasst_am": rest.get("erfasst_am", "2026-11-01T10:00:00"),
        "datum": datum,
        "betrag": betrag,
        "nummer": dokumentnummer(text),
        "dokumentart": dokumentart(text),
        "fingerabdruck": fingerabdruck(text),
        "gebucht": rest.get("gebucht", False),
        "verwendungen": 1 if rest.get("gebucht") else 0,
        "herkuenfte": rest.get("herkuenfte", 1),
        "verworfen": False,
    }
    return eintrag


# ---------------------------------------------------------------------------
# Text lesen
# ---------------------------------------------------------------------------


def test_rechnungsnummer_wird_gelesen():
    assert dokumentnummer(ELEKTROMARKT) == "M111222334444025082026"
    assert dokumentnummer(PRUEFDIENST) == "202609123 4P".replace(" ", "")
    assert dokumentnummer(ABO_APRIL) == "A1B2C3D40004"
    assert dokumentnummer(STUDIO_BELEG) == "QWER5TZU0001"


def test_nummer_ohne_ziffern_ist_keine_nummer():
    # „Invoice" allein steht in vielen Koepfen und identifiziert nichts.
    assert dokumentnummer("Invoice Invoice number INVOICE") == ""


def test_dokumentart_unterscheidet_rechnung_und_zahlungsbeleg():
    assert dokumentart(STUDIO_RECHNUNG) == "RECHNUNG"
    # Der Zahlungsbeleg nennt die Rechnungsnummer mit — die Bauart entscheidet.
    assert dokumentart(STUDIO_BELEG) == "ZAHLUNGSBELEG"
    assert dokumentart(PRUEFDIENST) == "RECHNUNG"


# ---------------------------------------------------------------------------
# Die Entscheidung
# ---------------------------------------------------------------------------


def test_dieselbe_rechnung_aus_mail_und_scan_ist_ein_doppel():
    a = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00")
    b = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00")
    urteil = _urteil(a, b)
    assert urteil is not None
    assert urteil[0] == "DOPPELT"
    assert urteil[1] == "hoch"
    assert "2026091234P" in urteil[2]


def test_zwei_nummern_schliessen_ein_doppel_aus():
    # Der Fall, der Abo-Rechnungen schuetzt: gleicher Betrag, gleicher Aufbau,
    # jeden Monat eine neue Nummer.
    a = _beleg(ABO_APRIL, datum="2026-04-02", betrag="26.18")
    b = _beleg(ABO_MAI, datum="2026-05-02", betrag="26.18")
    assert _urteil(a, b) is None


def test_rechnung_und_zahlungsbeleg_sind_ein_paar_kein_doppel():
    a = _beleg(STUDIO_RECHNUNG, datum="2026-11-02", betrag="5.00")
    b = _beleg(STUDIO_BELEG, datum="2026-11-02", betrag="5.00")
    urteil = _urteil(a, b)
    assert urteil is not None
    assert urteil[0] == "PAAR"
    assert "Zahlungsbeleg" in urteil[2]


def test_ohne_nummer_entscheiden_datum_betrag_und_text():
    text = "Kassenbon Baumarkt Schrauben 12,50 EUR Vielen Dank fuer Ihren Einkauf"
    a = _beleg(text, datum="2026-07-01", betrag="12.50")
    b = _beleg(text, datum="2026-07-01", betrag="12.50")
    urteil = _urteil(a, b)
    assert urteil is not None and urteil[0] == "DOPPELT" and urteil[1] == "mittel"


def test_ohne_nummer_und_mit_anderem_datum_ist_es_kein_doppel():
    text = "Kassenbon Baumarkt Schrauben 12,50 EUR Vielen Dank fuer Ihren Einkauf"
    a = _beleg(text, datum="2026-07-01", betrag="12.50")
    b = _beleg(text, datum="2026-08-01", betrag="12.50")
    assert _urteil(a, b) is None


def test_gleicher_betrag_aber_anderer_text_ist_kein_doppel():
    a = _beleg("Rechnung Strom Juli Abschlag 90,00 EUR", datum="2026-07-01", betrag="90.00")
    b = _beleg("Rechnung Hosting Jahr 90,00 EUR", datum="2026-07-01", betrag="90.00")
    assert _urteil(a, b) is None


# ---------------------------------------------------------------------------
# Welcher bleibt
# ---------------------------------------------------------------------------


def test_gebuchter_beleg_bleibt_stehen():
    offen = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="offen")
    gebucht = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="gebucht", gebucht=True)
    assert _behalten_kandidat([offen, gebucht]) == "gebucht"


def test_bei_gleichstand_bleibt_der_mit_mehr_herkuenften():
    einmal = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="einmal", herkuenfte=1)
    dreimal = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="dreimal", herkuenfte=3)
    assert _behalten_kandidat([einmal, dreimal]) == "dreimal"


def test_bei_gleichstand_bleibt_der_aeltere():
    # Bis 06.11.2026 blieb der NEUERE — jede neue Kopie haette den bisher
    # behaltenen Beleg verdraengt.
    alt = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="alt", erfasst_am="2026-09-19T10:00:00")
    neu = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="neu", erfasst_am="2026-11-06T10:00:00")
    assert _behalten_kandidat([neu, alt]) == "alt"


def test_privat_zugeordneter_beleg_bleibt_stehen():
    offen = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="offen", erfasst_am="2026-09-01T10:00:00")
    privat = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00", id="privat", erfasst_am="2026-10-01T10:00:00")
    privat["einkommensteuer"] = True
    assert _behalten_kandidat([offen, privat]) == "privat"


# ---------------------------------------------------------------------------
# Die sichere Beziehung — nur sie darf ohne Rueckfrage aussortieren
# ---------------------------------------------------------------------------


def test_beziehung_gleiche_rechnung():
    a = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00")
    b = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00")
    assert beziehung(a, b) == "GLEICH"


def test_beziehung_rechnung_und_zahlungsbeleg():
    a = _beleg(STUDIO_RECHNUNG, datum="2026-11-02", betrag="5.00")
    b = _beleg(STUDIO_BELEG, datum="2026-11-02", betrag="5.00")
    assert beziehung(a, b) == "PAAR"
    assert beziehung(b, a) == "PAAR"


def test_beziehung_nicht_bei_anderem_betrag():
    # Gleiche Nummer, anderer Betrag: eine Korrektur oder ein Teilbetrag —
    # nichts, was ohne Blick aussortiert werden darf.
    a = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00")
    b = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="180.00")
    assert beziehung(a, b) is None


def test_beziehung_nicht_bei_weit_auseinanderliegenden_daten():
    a = _beleg(PRUEFDIENST, datum="2026-09-17", betrag="200.00")
    b = _beleg(PRUEFDIENST, datum="2026-12-01", betrag="200.00")
    assert beziehung(a, b) is None


def test_beziehung_nicht_bei_gutschrift():
    # Eine Gutschrift mit der Nummer der Rechnung ist eine Erstattung.
    gutschrift = "Gutschrift\nRechnungsnummer QWER5TZU0001\nBeispiel Studio"
    a = _beleg(STUDIO_RECHNUNG, datum="2026-11-02", betrag="5.00")
    b = _beleg(gutschrift, datum="2026-11-02", betrag="5.00")
    assert dokumentart(gutschrift) == "GUTSCHRIFT"
    assert beziehung(a, b) is None
    assert beziehung(b, b) is None


def test_rueckerstattung_ist_eine_gutschrift():
    # Beispiel Studio, 06.11.2026: Die Erstattung nennt im Kopf die Nummer der
    # Rechnung. Ohne „Erstattung“ in der Musterliste galt sie als zweite
    # Rechnung und wurde als Doppel aussortiert (BELEGWEG-04).
    erstattung = (
        "Seite 1 von 1\nRückerstattung\nRechnungsnummer QWER5TZU0001\n"
        "Belegnummer 33334444\nAusstellungsdatum 4. November 2026\nBeispiel Studio"
    )
    assert dokumentart(erstattung) == "GUTSCHRIFT"
    # „Refund receipt“ ist eine Erstattung, kein Zahlungsbeleg.
    assert dokumentart("Refund receipt\nInvoice number A1B2C3D40004\nAnthropic") == "GUTSCHRIFT"
    assert dokumentart("Stornorechnung\nRechnungsnummer 2026-0042") == "GUTSCHRIFT"
    a = _beleg(STUDIO_RECHNUNG, datum="2026-11-02", betrag="5.00")
    b = _beleg(erstattung, datum="2026-11-04", betrag="5.00")
    assert b["nummer"] == a["nummer"] == "QWER5TZU0001"
    assert beziehung(a, b) is None


def test_beziehung_nicht_ohne_nummer():
    text = "Kassenbon Baumarkt Schrauben 12,50 EUR Vielen Dank fuer Ihren Einkauf"
    a = _beleg(text, datum="2026-07-01", betrag="12.50")
    b = _beleg(text, datum="2026-07-01", betrag="12.50")
    # _urteil meldet das als „mittel“ — automatisch wird es nicht.
    assert beziehung(a, b) is None


def test_doppel_gruende_werden_erkannt():
    assert ist_doppel_grund("Doppelt: gleicher Beleg zweimal abgelegt")
    assert ist_doppel_grund("Doppelt: Rechnung und Quittung desselben Vorgangs")
    assert ist_doppel_grund("doppelt?")
    assert ist_doppel_grund("Doppelt (automatisch): gleiche Rechnungsnummer X")
    assert not ist_doppel_grund("Privat, nicht betrieblich")
    assert not ist_doppel_grund("Rezept")
    assert not ist_doppel_grund(None)


def test_aehnlichkeit_ist_symmetrisch():
    a = fingerabdruck(PRUEFDIENST)
    b = fingerabdruck(ELEKTROMARKT)
    assert aehnlichkeit(a, b) == aehnlichkeit(b, a)
    assert aehnlichkeit(a, a) == 1.0
    assert aehnlichkeit("", a) == 0.0

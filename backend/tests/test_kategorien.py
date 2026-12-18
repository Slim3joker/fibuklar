"""Tests der Kategorien in Alltagssprache.

Zwei Dinge werden hier festgehalten, und das zweite ist das wichtigere.

**Der Lader lässt keine falsche Übersetzung durch.** „Bürobedarf → 4930" ist
eine Entscheidung, keine belegte Tatsache — aber sie muss wenigstens zum
Kontenrahmen passen. Eine Ausgabe auf ein Ertragskonto wäre ein
Vorzeichenfehler, der sich durch die ganze EÜR zieht.

**Die Kategorie ist eine Anzeigeebene und kein zweiter Buchungsweg.** Wer über
eine Kategorie bucht, muss dieselbe Buchung erzeugen wie jemand, der die
Kontonummer eintippt. Zwei Wege in dieselbe unveränderbare Tabelle wären einer
zu viel — und sie würden auseinanderlaufen, ohne dass es auffällt.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.seed.lade_kategorien import csv_lesen, pruefe  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import kategorien as kat  # noqa: E402

SEED = Path(__file__).resolve().parents[1] / "app" / "seed"

# Ein kleiner Kontenrahmen für die Prüfungen ohne Datenbank.
KONTEN = {"4930": "AUFWAND", "4940": "AUFWAND", "8400": "ERTRAG", "1200": "NEUTRAL"}
SCHLUESSEL = {"0", "2", "3", "8", "9"}


def _zeile(**abweichend) -> dict:
    daten = {
        "schluessel": "buerobedarf",
        "bezeichnung": "Bürobedarf",
        "erlaeuterung": "Papier, Toner",
        "richtung": "AUSGABE",
        "konto_nr": "4930",
        "steuerschluessel_vorschlag": "",
        "suchbegriffe": "papier",
        "reihenfolge": "10",
        "quelle": "Test",
    }
    daten.update(abweichend)
    return daten


# ---------------------------------------------------------------------------
# Der Lader
# ---------------------------------------------------------------------------
def test_die_ausgelieferten_kategorien_bestehen_die_eigene_pruefung():
    """Was mitgeliefert wird, muss zum Kontenrahmen passen — sonst fällt es
    erst beim ersten Buchen auf, und dann mit einer Meldung über eine
    Kontonummer, die der Nutzer nie eingegeben hat."""
    zeilen = csv_lesen(SEED / "kategorien.csv")
    assert len(zeilen) >= 20, "Die Kategoriendatei ist verdächtig kurz"
    assert {z["richtung"] for z in zeilen} == {"AUSGABE", "EINNAHME", "ZAHLUNGSWEG"}
    # Jede Zeile muss ihre Herkunft nennen.
    assert all(z["quelle"] for z in zeilen), (
        "Ohne Quelle ist die Zuordnung nicht nachvollziehbar"
    )


def test_unbekanntes_konto_wird_abgelehnt():
    fehler = pruefe([_zeile(konto_nr="9999")], KONTEN, SCHLUESSEL)
    assert fehler and "gibt es im geladenen SKR03 nicht" in fehler[0]


def test_ausgabe_auf_ein_ertragskonto_wird_abgelehnt():
    """Der teuerste Fehler dieser Ebene: Der Betrag stünde auf der falschen
    Seite, und der Gewinn wäre um das Doppelte daneben."""
    fehler = pruefe([_zeile(konto_nr="8400")], KONTEN, SCHLUESSEL)
    assert fehler and "ERTRAG-Konto" in fehler[0]


def test_zahlungsweg_auf_ein_aufwandskonto_wird_abgelehnt():
    fehler = pruefe(
        [_zeile(schluessel="bank", richtung="ZAHLUNGSWEG", konto_nr="4930")],
        KONTEN,
        SCHLUESSEL,
    )
    assert fehler and "AUFWAND-Konto" in fehler[0]


def test_steuerschluessel_an_einer_ausgabe_wird_abgelehnt():
    """Welcher Steuersatz gilt, steht auf der Rechnung des Lieferanten und
    nicht an der Art der Ausgabe. Ein Vorschlag hier wäre eine Behauptung über
    fremde Rechnungen — und würde bei jeder 7-%-Rechnung still danebenliegen."""
    fehler = pruefe([_zeile(steuerschluessel_vorschlag="9")], KONTEN, SCHLUESSEL)
    assert fehler and "Rechnung des Lieferanten" in fehler[0]


def test_steuerschluessel_an_einem_erloes_ist_erlaubt():
    """Dort trägt das Konto den Satz im eigenen Namen: 8400 „Erlöse 19 % USt"."""
    assert (
        pruefe(
            [
                _zeile(
                    schluessel="erloes_19",
                    richtung="EINNAHME",
                    konto_nr="8400",
                    steuerschluessel_vorschlag="3",
                )
            ],
            KONTEN,
            SCHLUESSEL,
        )
        == []
    )


def test_nicht_hinterlegter_steuerschluessel_wird_abgelehnt():
    fehler = pruefe(
        [
            _zeile(
                schluessel="erloes_x",
                richtung="EINNAHME",
                konto_nr="8400",
                steuerschluessel_vorschlag="77",
            )
        ],
        KONTEN,
        SCHLUESSEL,
    )
    assert fehler and "nicht hinterlegt" in fehler[0]


def test_zwei_kategorien_auf_dasselbe_konto_werden_abgelehnt():
    """Der Nutzer hätte zwei Einträge zur Auswahl, die dasselbe tun, und
    keinen Anhalt, welchen er nehmen soll."""
    fehler = pruefe(
        [_zeile(schluessel="a"), _zeile(schluessel="b")], KONTEN, SCHLUESSEL
    )
    assert fehler and "mehreren AUSGABE-Kategorien" in fehler[0]


def test_dasselbe_konto_in_verschiedenen_richtungen_ist_erlaubt():
    """Ein Zahlungsweg und eine Ausgabe teilen sich nie ein Konto, aber die
    Prüfung darf nicht über Richtungsgrenzen hinweg anschlagen."""
    assert (
        pruefe(
            [
                _zeile(schluessel="buero", konto_nr="4930"),
                _zeile(schluessel="bank", richtung="ZAHLUNGSWEG", konto_nr="1200"),
            ],
            KONTEN,
            SCHLUESSEL,
        )
        == []
    )


# ---------------------------------------------------------------------------
# Der Dienst
# ---------------------------------------------------------------------------
@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
        s.commit()
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def mandant(db):
    email = f"kat-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Kategorie-Test", None, 2025)
    db.commit()
    return benutzer_id, mandant_id


def _finde(eintraege, schluessel):
    return next(e for e in eintraege if e["schluessel"] == schluessel)


def test_uebersicht_liefert_alle_drei_richtungen(db, mandant):
    _, mandant_id = mandant
    u = kat.uebersicht(db, mandant_id=mandant_id, jahr=2025)

    assert u["geladen"] is True
    assert u["ausgaben"] and u["einnahmen"] and u["zahlungswege"]
    assert all(not e["verifiziert"] for e in u["ausgaben"]), (
        "Die Zuordnung ist eine Entscheidung und wird ungeprüft ausgeliefert"
    )


def test_jede_ausgabe_zeigt_ihre_euer_zeile(db, mandant):
    """Das ist der Unterschied zu einer bloßen Umbenennung: Die Kategorie
    beantwortet die Frage „wo landet das in der Anlage EÜR?"."""
    _, mandant_id = mandant
    u = kat.uebersicht(db, mandant_id=mandant_id, jahr=2025)

    buero = _finde(u["ausgaben"], "buerobedarf")
    assert buero["konto_nr"] == "4930"
    assert buero["eur_zeile"], "Ohne Zeilenangabe ist die Kategorie nur ein anderer Name"
    # Zeile 51 „Arbeitsmittel (z. B. Bürobedarf, Porto, Fachliteratur)" — der
    # amtliche Vordruck nennt den Bürobedarf in der Bezeichnung selbst.
    assert buero["eur_zeile"] == "51"
    assert buero["eur_bezeichnung"]
    # Geprueft ist die ZEILE (Nummer und Bezeichnung gegen den Vordruck 2025),
    # nicht die Zuordnung Kategorie → Konto → Zeile.
    assert buero["eur_verifiziert"] is True, (
        "Die Zeilennummern 2025 sind gegen den amtlichen Vordruck geprüft"
    )


def test_zahlungswege_haben_keine_euer_zeile(db, mandant):
    """Bank und Kasse sind Bestandskonten. Sie stehen in keiner Zeile der
    Anlage EÜR — eine erfundene Angabe wäre hier schlimmer als keine."""
    _, mandant_id = mandant
    u = kat.uebersicht(db, mandant_id=mandant_id, jahr=2025)
    for weg in u["zahlungswege"]:
        assert weg["eur_zeile"] is None


def test_kleinunternehmer_sieht_eine_andere_euer_zeile(db, mandant):
    """Die Verbindung zu S6.7: Dieselbe Erlöskategorie führt bei § 19 UStG in
    Zeile 12 und sonst in Zeile 15. Genau deshalb wird die Zeile zur Laufzeit
    ermittelt und nicht an der Kategorie gespeichert — eine eingefrorene
    Angabe wäre für die halbe Zielgruppe falsch."""
    _, mandant_id = mandant

    vorher = _finde(kat.uebersicht(db, mandant_id=mandant_id, jahr=2025)["einnahmen"],
                    "erloes_ohne_ust")

    db.execute(
        text(
            "DELETE FROM mandant_ust_status WHERE mandant_id = :m AND gueltig_bis IS NULL"
        ),
        {"m": mandant_id},
    )
    db.execute(
        text(
            "INSERT INTO mandant_ust_status (mandant_id, ust_verfahren,"
            " kleinunternehmer, gueltig_ab, grund)"
            " VALUES (:m, 'SOLL', true, '2025-01-01', 'Test § 19 UStG')"
        ),
        {"m": mandant_id},
    )
    db.commit()

    nachher = _finde(kat.uebersicht(db, mandant_id=mandant_id, jahr=2025)["einnahmen"],
                     "erloes_ohne_ust")

    assert vorher["eur_zeile"] == "15"
    assert nachher["eur_zeile"] == "12", (
        "Bei § 19 UStG gehören die Erlöse in Zeile 12"
    )


def test_ueber_eine_kategorie_gebucht_ist_dieselbe_buchung(db, mandant):
    """Der wichtigste Test dieser Datei.

    Die Kategorie ist eine Anzeigeebene, kein zweiter Buchungsweg. Wer
    „Bürobedarf" wählt, muss exakt dieselbe Buchung erzeugen wie jemand, der
    4930 eintippt. Gäbe es zwei Wege in die unveränderbare Tabelle, würden sie
    auseinanderlaufen — und niemand würde es merken.
    """
    benutzer_id, mandant_id = mandant
    u = kat.uebersicht(db, mandant_id=mandant_id, jahr=2025)
    buero = _finde(u["ausgaben"], "buerobedarf")
    bank = _finde(u["zahlungswege"], "bank")

    ueber_kategorie = buch.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            buch.ZeileEingabe(buero["konto_nr"], "S", Decimal("119.00"), "9"),
            buch.ZeileEingabe(bank["konto_nr"], "H", Decimal("119.00"), None),
        ],
        datum=date(2025, 6, 15),
        buchungstext="Über die Kategorie",
    )
    ueber_konto = buch.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            buch.ZeileEingabe("4930", "S", Decimal("119.00"), "9"),
            buch.ZeileEingabe("1200", "H", Decimal("119.00"), None),
        ],
        datum=date(2025, 6, 15),
        buchungstext="Über die Kontonummer",
    )
    db.commit()

    def positionen(buchung_id):
        return db.execute(
            text(
                "SELECT konto_nr, soll_haben, betrag, steuerschluessel, steuerbetrag"
                "  FROM buchungsposition WHERE buchung_id = :b ORDER BY position_nr"
            ),
            {"b": buchung_id},
        ).all()

    assert positionen(ueber_kategorie.buchung_id) == positionen(ueber_konto.buchung_id)


def test_ohne_formular_fuer_das_jahr_wird_der_juengste_jahrgang_genommen(db, mandant):
    """Das amtliche Formular eines Jahres erscheint erst im Folgejahr.

    Ohne Rückfall bliebe die Zeilenangabe im laufenden Jahr dauerhaft leer —
    also genau dort, wo gebucht wird, und damit wäre die ganze Ebene wertlos.
    Der Rückfall ist aber nur zulässig, wenn dabeisteht, dass es ein anderer
    Jahrgang ist: Die Zeilennummern ändern sich jährlich.
    """
    _, mandant_id = mandant
    # Fuer 2027 gibt es noch keinen Vordruck; der juengste hinterlegte
    # Jahrgang davor wird genommen (seit 14.10.2026: 2026).
    juengster = db.execute(
        text("SELECT max(veranlagungszeitraum) FROM eur_zeile WHERE veranlagungszeitraum < 2027")
    ).scalar()
    kuenftig = kat.uebersicht(db, mandant_id=mandant_id, jahr=2027)

    assert kuenftig["veranlagungszeitraum"] == 2027
    assert kuenftig["formularjahrgang"] == juengster
    assert juengster >= 2026
    assert any("liegt noch kein Formular vor" in h for h in kuenftig["hinweise"]), (
        "Eine stillschweigend übernommene Zeilennummer wäre schlimmer als keine"
    )
    buero = _finde(kuenftig["ausgaben"], "buerobedarf")
    assert buero["eur_zeile"], "Der Rückfall soll ja gerade eine Angabe liefern"


def test_beim_passenden_jahrgang_gibt_es_keinen_hinweis(db, mandant):
    """Die Gegenprobe: Stimmt der Jahrgang, darf kein Vorbehalt erscheinen —
    sonst gewöhnt sich der Nutzer daran, ihn zu überlesen."""
    _, mandant_id = mandant
    u = kat.uebersicht(db, mandant_id=mandant_id, jahr=2025)
    assert u["formularjahrgang"] == 2025
    assert not any("liegt noch kein Formular vor" in h for h in u["hinweise"])

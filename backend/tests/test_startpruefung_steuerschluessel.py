"""S0.8 gegen die Datenbank: „Bricht der Test, startet die App nicht."

Die Prueflogik gab es schon — in `seed/lade_steuerschluessel.py`, richtig und
gegen beide Regeln. Sie lief nur an der falschen Stelle: im `main()` des
Seed-Skripts, gegen die **CSV-Zeilen**. Wer die Tabelle am Lader vorbei
aendert — SQL von Hand, ein aelterer Dump, ein halb gelaufenes Deployment —,
bekam eine startende, unauffaellig arbeitende Anwendung mit
widerspruechlichen Steuerstammdaten.

Das ist der schwerste Fehlertyp dieses Projekts: Die ursprueng­liche
Steuerschluessel-Tabelle legte die 7-%-Umsatzsteuer auf Konto 1776, das ist
die 19-%-Umsatzsteuer. Nichts daran sah falsch aus, und saemtliche
Voranmeldungen waeren es gewesen.

Diese Tests pruefen zweierlei:

1. Die Pruefung liest wirklich die **Datenbank**. Ein Test, der nur
   `pruefe_konsistenz` mit selbstgebauten Zeilen fuettert, wuerde auch dann
   gruen bleiben, wenn die Startpruefung gar nichts liest — das deckt
   `test_lade_steuerschluessel.py` bereits ab, und genau darin lag der Befund.
2. Sie bricht ab, statt zu warnen. Anders als bei den Rechten aus B-08 und
   beim Feldschluessel gibt es hier keine Abstufung nach Umgebung: Dort fehlt
   eine Haertung, hier waeren die Daten selbst falsch.

Alle Tests rollen zurueck — die Testdatenbank ist gemeinsam, und ein
festgeschriebener widerspruechlicher Schluessel liesse jeden spaeteren
Anwendungsstart scheitern.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import db as kern_db  # noqa: E402
from app.seed.lade_steuerschluessel import pruefe_konsistenz  # noqa: E402


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
        motor.dispose()


def _schluessel_einfuegen(db, *, schluessel: str, verifiziert: bool, konto="1576",
                          art="VST", satz="19.00") -> None:
    db.execute(
        text(
            "INSERT INTO steuerschluessel (schluessel, bezeichnung, art, steuersatz,"
            " konto_steuer, vorsteuerabzug, rechtsgrundlage, gueltig_ab, verifiziert)"
            " VALUES (:s, 'Nur fuer die Startpruefung', :a, :satz, :k, true,"
            " 'nur fuer Tests', '2020-01-01', :v)"
        ),
        {"s": schluessel, "a": art, "satz": satz, "k": konto, "v": verifiziert},
    )


# ---------------------------------------------------------------------------
# Die Pruefung liest die Datenbank
# ---------------------------------------------------------------------------
def test_die_gelieferten_stammdaten_sind_widerspruchsfrei(db):
    """Der Normalfall — und zugleich die Zusage, dass die Pruefung nicht
    dauernd anschlaegt und damit ueberhoert wird."""
    assert kern_db.steuerschluessel_beanstandungen(db.connection()) == []


def test_ein_zweiter_verifizierter_schluessel_zum_selben_satz_faellt_auf(db):
    """Zwei verifizierte Vorsteuerschluessel zu 19 % — die Auswahl in
    `erech_verarbeitung` nimmt davon willkuerlich einen."""
    _schluessel_einfuegen(db, schluessel="991", verifiziert=True)
    beanstandungen = kern_db.steuerschluessel_beanstandungen(db.connection())
    assert any("VST" in b and "991" in b and "9" in b for b in beanstandungen)


def test_ein_konto_mit_zwei_steuersaetzen_faellt_auf(db):
    """Der Befund, mit dem das Projekt angefangen hat: 7 % auf Konto 1776,
    und das ist die 19-%-Umsatzsteuer."""
    _schluessel_einfuegen(db, schluessel="992", verifiziert=True, konto="1576",
                          art="VST", satz="7.00")
    beanstandungen = kern_db.steuerschluessel_beanstandungen(db.connection())
    assert any("1576" in b for b in beanstandungen)


def test_verifizierter_schluessel_ohne_steuerkonto_faellt_auf(db):
    """Die Einzelzeilenregel laeuft jetzt ebenfalls gegen die Datenbank.
    Verifiziert heisst: wird automatisch vorgeschlagen — und scheitert dann."""
    db.execute(
        text(
            "INSERT INTO steuerschluessel (schluessel, bezeichnung, art, steuersatz,"
            " konto_steuer, vorsteuerabzug, rechtsgrundlage, gueltig_ab, verifiziert)"
            " VALUES ('993', 'Ohne Steuerkonto', 'UST', 5.00, NULL, true,"
            " 'nur fuer Tests', '2020-01-01', true)"
        )
    )
    beanstandungen = kern_db.steuerschluessel_beanstandungen(db.connection())
    assert any("993" in b and "Steuerkonto" in b for b in beanstandungen)


def test_die_pruefung_bricht_ab_statt_zu_warnen(db, monkeypatch):
    """Keine Abstufung nach Umgebung: Falsche Steuerstammdaten erzeugen in
    der Entwicklung dieselben falschen Zahlen wie in Produktion, sie fallen
    nur spaeter jemandem auf."""
    monkeypatch.setattr(
        kern_db, "steuerschluessel_beanstandungen", lambda *a, **k: ["etwas stimmt nicht"]
    )
    with pytest.raises(kern_db.SteuerschluesselWiderspruechlich, match="startet die Anwendung nicht"):
        kern_db.steuerschluessel_pruefen()


# ---------------------------------------------------------------------------
# Die geschaerfte Regel 2
# ---------------------------------------------------------------------------
# Frueher zaehlte sie alle Zeilen zusammen und schlug damit auch dann an, wenn
# neben einem verifizierten Schluessel offene lagen. Das ist kein Fall von
# Willkuer: Die Auswahl sortiert `verifiziert DESC` und nimmt den
# verifizierten. Aufgefallen ist die Ueberstrenge, als dieselben Regeln
# erstmals gegen die Datenbank liefen.
def test_offene_schluessel_neben_einem_verifizierten_sind_kein_widerspruch(db):
    _schluessel_einfuegen(db, schluessel="994", verifiziert=False)
    _schluessel_einfuegen(db, schluessel="995", verifiziert=False)
    # In der Datenbank liegt bereits der verifizierte Schluessel 9 fuer VST 19 %.
    assert kern_db.steuerschluessel_beanstandungen(db.connection()) == []


def test_mehrere_offene_ohne_verifizierten_bleiben_ein_widerspruch():
    """Die Gegenprobe. Gibt es keinen verifizierten, der den Vorrang haette,
    waehlt die Anwendung unter den offenen aus — und das wieder willkuerlich.

    Ohne Datenbank, weil die gelieferten Stammdaten zu jedem gaengigen Satz
    einen verifizierten Schluessel mitbringen; dieser Zustand liesse sich dort
    nur herstellen, indem man ihn entfernt.
    """
    zeilen = [
        {"schluessel": "996", "art": "VST", "steuersatz": "19.00",
         "konto_steuer": "1576", "verifiziert": "false"},
        {"schluessel": "997", "art": "VST", "steuersatz": "19.00",
         "konto_steuer": "1576", "verifiziert": "false"},
    ]
    beanstandungen = pruefe_konsistenz(zeilen)
    assert any("996" in b and "997" in b for b in beanstandungen)
    assert any("keinen, der den Vorrang haette" in b for b in beanstandungen)


def test_die_pruefung_vertraegt_datenbanktypen(db):
    """`verifiziert` kommt aus der Datenbank als bool, `steuersatz` als
    Decimal — aus der CSV als Text. Beide Wege muessen durch dieselben
    Pruefungen gehen, sonst braeuchte es eine zweite Kopie der Regeln."""
    zeilen = [
        {"schluessel": "998", "art": "VST", "steuersatz": db.execute(
            text("SELECT 19.00::numeric")).scalar(), "konto_steuer": "1576",
         "verifiziert": True},
    ]
    assert pruefe_konsistenz(zeilen) == []

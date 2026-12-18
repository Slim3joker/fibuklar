"""Abschlussweg je Konto und Warnung bei Verrechnungskonten (KONTEN-02)."""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import psycopg_url, sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.seed import lade_kontenabschluss as lader  # noqa: E402
from app.services import buchen as dienst  # noqa: E402
from app.services import storno as storno_dienst  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def abschlusswege_geladen():
    """Die ausgelieferte Tabelle, genau wie der Deploy sie laedt."""
    with psycopg.connect(psycopg_url()) as verbindung:
        lader.laden(verbindung, lader.zeilen_lesen())
        verbindung.commit()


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
    email = f"abschluss-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = dienst.mandant_anlegen(db, benutzer_id, "Testbetrieb", "Einzelunternehmen", 2026)
    db.commit()
    return benutzer_id, mandant_id


def _buchen(db, benutzer_id, mandant_id, soll, haben, betrag, schluessel="0", buchungstext="Test"):
    dienst.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=soll,
        haben_konto=haben,
        brutto=Decimal(betrag),
        steuerschluessel=schluessel,
        datum=date(2026, 5, 4),
        buchungstext=buchungstext,
    )
    db.commit()


def _zeile(liste, nummer):
    return next(z for z in liste["zeilen"] if z["konto_nr"] == nummer)


# ---------------------------------------------------------------------------
# Die ausgelieferte Tabelle
# ---------------------------------------------------------------------------
def test_ausgelieferte_tabelle_ist_ungeprueft_und_eindeutig():
    """Die Zuordnung ist ein Vorschlag. Solange sie nicht gegen DATEV
    geprueft ist, darf keine Zeile als geprueft ins System kommen."""
    zeilen = lader.zeilen_lesen()
    assert zeilen, "kontenabschluss.csv ist leer"
    assert not any(z["verifiziert"] for z in zeilen)
    assert lader.ueberschneidungen(zeilen) == []


def test_gleich_enge_bereiche_duerfen_sich_nicht_ueberschneiden():
    zeilen = [
        {"konto_von": "1000", "konto_bis": "1099"},
        {"konto_von": "1050", "konto_bis": "1149"},
    ]
    assert lader.ueberschneidungen(zeilen) == ["1000-1099 / 1050-1149"]


def test_lader_lehnt_erfundenes_zielkonto_ab():
    """Ein Uebertrag auf ein Konto, das es nicht gibt, soll beim Laden
    scheitern — und die geladene Tabelle unangetastet lassen."""
    zeilen = lader.zeilen_lesen() + [
        {
            "konto_von": "5555", "konto_bis": "5555", "weg": "UEBERTRAG",
            "ziel_konto": "0003", "erlaeuterung": "x", "fundstelle": "x",
            "verifiziert": False,
        }
    ]
    with psycopg.connect(psycopg_url()) as verbindung:
        with pytest.raises(SystemExit, match="0003"):
            lader.laden(verbindung, zeilen)
        verbindung.rollback()
        anzahl = verbindung.execute("SELECT count(*) FROM konto_abschlussweg").fetchone()[0]
    assert anzahl == len(lader.zeilen_lesen())


# ---------------------------------------------------------------------------
# Saldenliste und Kontenblatt
# ---------------------------------------------------------------------------
def test_engster_bereich_gewinnt(db, mandant):
    """1360 liegt in der Klasse 1 (vortragen) und hat eine eigene Zeile
    (ausgleichen). Gelten muss die eigene."""
    benutzer_id, mandant_id = mandant
    _buchen(db, benutzer_id, mandant_id, "1360", "1200", "100.00")

    liste = storno_dienst.saldenliste(db, mandant_id, 2026)
    assert _zeile(liste, "1360")["abschluss"]["weg"] == "AUSGLEICHEN"
    assert _zeile(liste, "1200")["abschluss"]["weg"] == "VORTRAG"


def test_offenes_verrechnungskonto_wird_gemeldet(db, mandant):
    benutzer_id, mandant_id = mandant
    _buchen(db, benutzer_id, mandant_id, "1360", "1200", "100.00")

    liste = storno_dienst.saldenliste(db, mandant_id, 2026)
    assert _zeile(liste, "1360")["nicht_ausgeglichen"] is True
    assert _zeile(liste, "1200")["nicht_ausgeglichen"] is False, (
        "Ein Bankkonto mit Saldo ist kein Befund"
    )
    assert liste["nicht_ausgeglichen"] == ["1360"]

    blatt = storno_dienst.kontenblatt(db, mandant_id, "1360", 2026)
    assert blatt["abschluss"]["weg"] == "AUSGLEICHEN"
    assert blatt["nicht_ausgeglichen"] is True


def test_ausgeglichenes_verrechnungskonto_ist_kein_befund(db, mandant):
    benutzer_id, mandant_id = mandant
    _buchen(db, benutzer_id, mandant_id, "1360", "1200", "100.00", buchungstext="hin")
    _buchen(db, benutzer_id, mandant_id, "1200", "1360", "100.00", buchungstext="zurück")

    liste = storno_dienst.saldenliste(db, mandant_id, 2026)
    assert Decimal(_zeile(liste, "1360")["saldo"]) == 0
    assert _zeile(liste, "1360")["nicht_ausgeglichen"] is False
    assert liste["nicht_ausgeglichen"] == []


def test_wege_fuer_aufwand_vorsteuer_und_privat(db, mandant):
    benutzer_id, mandant_id = mandant
    _buchen(db, benutzer_id, mandant_id, "4980", "1200", "119.00", schluessel="9")
    _buchen(db, benutzer_id, mandant_id, "1800", "1200", "50.00")

    liste = storno_dienst.saldenliste(db, mandant_id, 2026)
    assert _zeile(liste, "4980")["abschluss"]["weg"] == "ERFOLG"
    assert _zeile(liste, "1576")["abschluss"]["weg"] == "UMSATZSTEUER"
    privat = _zeile(liste, "1800")["abschluss"]
    assert privat["weg"] == "UEBERTRAG"
    assert privat["ziel_konto"] == "0880"
    assert privat["ziel_bezeichnung"], "Das Zielkonto soll mit Namen erscheinen"
    assert privat["verifiziert"] is False
    assert liste["nicht_ausgeglichen"] == []


def test_konto_ohne_bereich_bleibt_ohne_angabe(db):
    """Personenkonten (mehr als vier Stellen) haben keinen Bereich. Dann
    steht nichts da statt einer geratenen Angabe."""
    assert storno_dienst.abschlusswege(db, ["70001", "4980"]).keys() == {"4980"}

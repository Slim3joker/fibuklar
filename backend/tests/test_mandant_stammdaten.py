"""S0.6 — die Stammdaten des Mandanten lesen und ändern.

Der Schwerpunkt liegt auf den beiden Stellen, an denen es still falsch würde:
Steuernummer und USt-IdNr müssen VERSCHLÜSSELT in der Datenbank landen (sonst
war die BYTEA-Spalte aus Migration 0001 Theater), und sie dürfen NICHT im
Klartext im Audit-Log stehen (sonst hebt das Protokoll die Verschlüsselung
wieder auf).
"""
from __future__ import annotations

import json
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import mandant as dienst  # noqa: E402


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


def _mandant(db, name: str = "Stammdaten-Test"):
    email = f"stamm-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, name, None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _setzen(db, mandant_id, benutzer_id, **kw):
    daten = dienst.stammdaten_setzen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        name=kw.get("name", "Kanzlei Muster"),
        rechtsform=kw.get("rechtsform", "Einzelunternehmen"),
        steuernummer=kw.get("steuernummer"),
        ust_id=kw.get("ust_id"),
    )
    db.commit()
    return daten


# ---------------------------------------------------------------------------
# Lesen und Schreiben
# ---------------------------------------------------------------------------
def test_frischer_mandant_hat_nur_den_namen(db):
    benutzer_id, mandant_id = _mandant(db, "Nur Name")
    daten = dienst.stammdaten_lesen(db, mandant_id)
    assert daten.name == "Nur Name"
    assert daten.steuernummer is None and daten.ust_id is None


def test_setzen_und_zuruecklesen(db):
    benutzer_id, mandant_id = _mandant(db)
    _setzen(
        db, mandant_id, benutzer_id,
        name="Kanzlei Beispiel", rechtsform="Freiberufler",
        steuernummer="21/815/08150", ust_id="DE123456789",
    )
    daten = dienst.stammdaten_lesen(db, mandant_id)
    assert daten.name == "Kanzlei Beispiel"
    assert daten.rechtsform == "Freiberufler"
    assert daten.steuernummer == "21/815/08150"
    assert daten.ust_id == "DE123456789"


# ---------------------------------------------------------------------------
# Der eigentliche Zweck: die sensiblen Felder liegen verschlüsselt
# ---------------------------------------------------------------------------
def test_steuernummer_liegt_verschluesselt_in_der_db(db):
    benutzer_id, mandant_id = _mandant(db)
    _setzen(db, mandant_id, benutzer_id, steuernummer="21/815/08150", ust_id="DE999999999")

    roh = db.execute(
        text("SELECT steuernummer_enc, ust_id_enc FROM mandant WHERE id = :m"),
        {"m": mandant_id},
    ).first()
    # In der Spalte steht Ciphertext, nicht der Klartext.
    assert roh[0] is not None
    assert bytes(roh[0]) != b"21/815/08150"
    assert b"21/815/08150" not in bytes(roh[0])
    # ...und er lässt sich wieder entschlüsseln.
    assert sec.feld_entschluesseln(roh[0]) == "21/815/08150"
    assert sec.feld_entschluesseln(roh[1]) == "DE999999999"


def test_audit_log_nennt_die_aenderung_aber_nicht_den_wert(db):
    benutzer_id, mandant_id = _mandant(db)
    _setzen(db, mandant_id, benutzer_id, steuernummer="21/815/08150", ust_id="DE123456789")

    zeile = db.execute(
        text(
            "SELECT payload FROM audit_log"
            " WHERE mandant_id = :m AND aktion = 'AENDERE_STAMMDATEN'"
            " ORDER BY id DESC LIMIT 1"
        ),
        {"m": mandant_id},
    ).first()
    assert zeile is not None
    roh = zeile[0]
    payload = json.loads(roh) if isinstance(roh, str) else roh
    text_ = json.dumps(payload, ensure_ascii=False)
    # Die Änderung ist protokolliert...
    assert payload["steuernummer"] == "gesetzt"
    assert payload["ust_id"] == "gesetzt"
    # ...aber der Klartext steht NICHT drin.
    assert "21/815/08150" not in text_
    assert "DE123456789" not in text_


# ---------------------------------------------------------------------------
# Normierung und Prüfung
# ---------------------------------------------------------------------------
def test_ust_id_wird_normiert(db):
    benutzer_id, mandant_id = _mandant(db)
    daten = _setzen(db, mandant_id, benutzer_id, ust_id="de 123 456 789")
    # Leerzeichen raus, Großschreibung rein.
    assert daten.ust_id == "DE123456789"


def test_ungueltige_ust_id_wird_abgewiesen(db):
    benutzer_id, mandant_id = _mandant(db)
    with pytest.raises(dienst.MandantFehler, match="USt-IdNr"):
        _setzen(db, mandant_id, benutzer_id, ust_id="12345")  # kein Länderkürzel


def test_steuernummer_mit_buchstaben_wird_abgewiesen(db):
    benutzer_id, mandant_id = _mandant(db)
    with pytest.raises(dienst.MandantFehler, match="Steuernummer"):
        _setzen(db, mandant_id, benutzer_id, steuernummer="ABC/123")


def test_leerer_name_wird_abgewiesen(db):
    benutzer_id, mandant_id = _mandant(db)
    with pytest.raises(dienst.MandantFehler):
        _setzen(db, mandant_id, benutzer_id, name=" ")


# ---------------------------------------------------------------------------
# Leeren
# ---------------------------------------------------------------------------
def test_feld_laesst_sich_wieder_leeren(db):
    benutzer_id, mandant_id = _mandant(db)
    _setzen(db, mandant_id, benutzer_id, steuernummer="21/815/08150", ust_id="DE123456789")
    _setzen(db, mandant_id, benutzer_id, steuernummer="", ust_id=None)

    daten = dienst.stammdaten_lesen(db, mandant_id)
    assert daten.steuernummer is None and daten.ust_id is None

    zeile = db.execute(
        text(
            "SELECT payload FROM audit_log"
            " WHERE mandant_id = :m AND aktion = 'AENDERE_STAMMDATEN'"
            " ORDER BY id DESC LIMIT 1"
        ),
        {"m": mandant_id},
    ).first()
    roh = zeile[0]
    payload = json.loads(roh) if isinstance(roh, str) else roh
    assert payload["steuernummer"] == "entfernt"
    assert payload["ust_id"] == "entfernt"

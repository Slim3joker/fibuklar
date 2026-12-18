"""Tests der Bankregeln (BANK-REGEL-01).

Der Schwerpunkt liegt auf den Fällen, in denen eine Regel still das Falsche
vorschlagen würde: Rückerstattung trifft die Regel der Ausgabe, zwei
widersprüchliche Regeln, ein zu kurzes Muster.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import bank_regel as regel  # noqa: E402
from app.services import buchen as buch  # noqa: E402


def _r(muster, richtung="AUSGABE", aktion="KATEGORIE", kat="reparatur", ust="9", grund=None):
    return {
        "id": "x", "muster": muster, "richtung": richtung, "aktion": aktion,
        "kategorie_schluessel": kat if aktion == "KATEGORIE" else None,
        "steuerschluessel": ust, "grund": grund,
    }


def _u(gegenpartei, richtung="AUSGABE"):
    return {"gegenpartei": gegenpartei, "richtung": richtung}


# ---------------------------------------------------------------------------
# Treffer (ohne Datenbank)
# ---------------------------------------------------------------------------
def test_muster_trifft_ohne_gross_klein_und_mehrfach_leerzeichen():
    assert regel.treffer([_r("claude sub")], _u("ANTHROPIC*  CLAUDE   SUB"))


def test_rueckerstattung_trifft_die_regel_der_ausgabe_nicht():
    # Skool: Abbuchung (Ausgabe) und Rueckbuchung (Einnahme) tragen denselben Namen.
    assert regel.treffer([_r("p.skool.com")], _u("P.SKOOL.COM/ZFMQC", "EINNAHME")) is None
    assert regel.treffer([_r("p.skool.com")], _u("P.SKOOL.COM/ZFMQC", "AUSGABE"))


def test_laengeres_muster_gewinnt():
    allgemein = _r("paypal", kat="a")
    genau = _r("paypal *fxmedia", kat="b")
    assert regel.treffer([allgemein, genau], _u("PAYPAL *FXMEDIA"))["kategorie_schluessel"] == "b"


def test_zwei_gleich_genaue_widerspruechliche_regeln_ergeben_keinen_vorschlag():
    assert regel.treffer([_r("openseo", kat="a"), _r("openseo", kat="b")], _u("OPENSEO")) is None


def test_ohne_gegenpartei_kein_vorschlag():
    assert regel.treffer([_r("abc")], _u(None)) is None
    assert regel.treffer([_r("abc")], _u("")) is None


def test_muster_vorschlag_schneidet_wechselnde_endung_ab():
    assert regel.muster_vorschlagen("P.SKOOL.COM/ZFMQC") == "p.skool.com"
    assert regel.muster_vorschlagen("ELEVENLABS.IO") == "elevenlabs.io"
    assert regel.muster_vorschlagen(None) == ""


# ---------------------------------------------------------------------------
# Datenbank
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
    email = f"regel-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Regel-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _anlegen(db, mandant, **kw):
    benutzer_id, mandant_id = mandant
    args = dict(
        muster="elevenlabs.io", richtung="AUSGABE", aktion="KATEGORIE",
        kategorie_schluessel="reparatur", steuerschluessel="9", grund=None,
    )
    args.update(kw)
    return regel.anlegen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, **args)


def test_regel_anlegen_und_auflisten(db, mandant):
    _anlegen(db, mandant)
    liste = regel.liste(db, mandant[1])
    assert [r["muster"] for r in liste] == ["elevenlabs.io"]
    assert liste[0]["kategorie_bezeichnung"]


def test_gleiches_muster_ersetzt_die_alte_regel_statt_zu_doppeln(db, mandant):
    _anlegen(db, mandant)
    zweite = _anlegen(db, mandant, steuerschluessel="0")
    assert zweite["ersetzt"] is True
    liste = regel.liste(db, mandant[1])
    assert len(liste) == 1 and liste[0]["steuerschluessel"] == "0"
    # Die alte bleibt als deaktivierte Zeile erhalten (nachvollziehbar).
    gesamt = db.execute(
        text("SELECT count(*) FROM bank_regel WHERE mandant_id = :m"), {"m": mandant[1]}
    ).scalar()
    assert gesamt == 2


def test_unbekannte_kategorie_wird_abgelehnt(db, mandant):
    with pytest.raises(regel.RegelFehler):
        _anlegen(db, mandant, kategorie_schluessel="gibt-es-nicht")


def test_zu_kurzes_muster_wird_abgelehnt(db, mandant):
    with pytest.raises(regel.RegelFehler):
        _anlegen(db, mandant, muster="ab")


def test_ablegen_braucht_einen_grund(db, mandant):
    with pytest.raises(regel.RegelFehler):
        _anlegen(db, mandant, aktion="ABLEGEN", kategorie_schluessel=None, grund=" ")
    _anlegen(db, mandant, aktion="ABLEGEN", kategorie_schluessel=None, grund="privat",
             muster="netflix")
    assert regel.liste(db, mandant[1])[0]["grund"] == "privat"


def test_deaktivieren_nimmt_die_regel_aus_der_liste(db, mandant):
    benutzer_id, mandant_id = mandant
    neu = _anlegen(db, mandant)
    regel.deaktivieren(db, mandant_id=mandant_id, benutzer_id=benutzer_id,
                       regel_id=__import__("uuid").UUID(neu["id"]))
    assert regel.liste(db, mandant_id) == []
    with pytest.raises(regel.RegelFehler):
        regel.deaktivieren(db, mandant_id=mandant_id, benutzer_id=benutzer_id,
                           regel_id=__import__("uuid").UUID(neu["id"]))


def test_regeln_gehoeren_dem_mandanten(db, mandant):
    _anlegen(db, mandant)
    fremd = str(__import__("uuid").uuid4())
    assert regel.liste(db, fremd) == []


def test_datenbank_lehnt_kategorie_ohne_schluessel_ab(db, mandant):
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO bank_regel (mandant_id, muster, richtung, aktion)"
                " VALUES (:m, 'abc def', 'AUSGABE', 'KATEGORIE')"
            ),
            {"m": mandant[1]},
        )

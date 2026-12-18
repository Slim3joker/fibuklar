"""Tests der KI-Vorschlaege: ablegen, freigeben, verwerfen (ki_vorschlag).

Gesichert wird der Weg vom Vorschlag zur Buchung: Der Vorschlag selbst
schreibt keine Buchung; erst die Freigabe durch einen Menschen tut das, ueber
denselben Weg wie die Erfassungsmaske. Und: Was entschieden ist, laesst sich
nicht ein zweites Mal entscheiden.
"""
from __future__ import annotations

import os

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.core.db import db_sitzung  # noqa: E402
from app.ki import vorschlaege, werkzeuge  # noqa: E402
from app.main import app  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402

PASSWORT = "einSicheresPasswort2026"
BEWIRTUNG = [
    {"konto": "4650", "soll_haben": "S", "betrag": "83,30", "steuerschluessel": "9"},
    {"konto": "4654", "soll_haben": "S", "betrag": "35,70", "steuerschluessel": "9"},
    {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
]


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


@pytest.fixture()
def mandant(db):
    email = f"kiv-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "KI-Vorschlag", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _vorschlag(db, mandant_id, zeilen=BEWIRTUNG, text_="Bewirtung Kundengespräch"):
    v = werkzeuge.buchung_vorschlagen(
        db,
        mandant_id,
        datum="15.03.2026",
        zeilen=zeilen,
        buchungstext=text_,
        eingabe_text="Ich war gestern mit einem Kunden essen, 119 Euro",
    )
    return v["vorschlag_id"]


# ---------------------------------------------------------------------------
# Ablegen
# ---------------------------------------------------------------------------
def test_vorschlag_liegt_offen_und_bucht_nichts(db, mandant):
    _, mandant_id = mandant
    vid = _vorschlag(db, mandant_id)
    offen = vorschlaege.liste(db, mandant_id, "OFFEN")
    assert [v["id"] for v in offen] == [vid]
    v = offen[0]
    assert v["status"] == "OFFEN"
    assert v["buchungstext"] == "Bewirtung Kundengespräch"
    assert v["eingabe_text"].startswith("Ich war gestern")
    assert v["ausgeglichen"] is True
    assert len(v["vorschau"]["positionen"]) == 4
    assert v["zeilen"][0] == {
        "konto": "4650", "soll_haben": "S", "betrag": "83.30", "steuerschluessel": "9",
    }
    anzahl = db.execute(
        text("SELECT count(*) FROM buchung WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar_one()
    assert anzahl == 0


def test_werkzeug_zeigt_die_offenen(db, mandant):
    _, mandant_id = mandant
    vid = _vorschlag(db, mandant_id)
    offen = werkzeuge.vorschlaege_offen(db, mandant_id)
    assert offen[0]["vorschlag_id"] == vid
    assert offen[0]["buchungstext"] == "Bewirtung Kundengespräch"


def test_nicht_aufgehender_satz_wird_abgelegt_aber_gekennzeichnet(db, mandant):
    _, mandant_id = mandant
    schief = [
        {"konto": "4650", "soll_haben": "S", "betrag": "10,00"},
        {"konto": "1200", "soll_haben": "H", "betrag": "12,00"},
    ]
    vid = _vorschlag(db, mandant_id, schief, "schief")
    v = vorschlaege.einzeln(db, mandant_id, vid)
    assert v["ausgeglichen"] is False
    assert v["vorschau"]["differenz"] == "-2.00"


# ---------------------------------------------------------------------------
# Freigeben
# ---------------------------------------------------------------------------
def test_freigabe_bucht_ueber_den_einen_weg(db, mandant):
    benutzer_id, mandant_id = mandant
    vid = _vorschlag(db, mandant_id)
    ergebnis = vorschlaege.freigeben(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, vorschlag_id=vid
    )
    v = vorschlaege.einzeln(db, mandant_id, vid)
    assert v["status"] == "GEBUCHT"
    assert v["buchung_id"] == str(ergebnis.buchung_id)
    positionen = db.execute(
        text("SELECT count(*) FROM buchungsposition WHERE buchung_id = :b"),
        {"b": ergebnis.buchung_id},
    ).scalar_one()
    assert positionen == 4
    buchungstext = db.execute(
        text("SELECT buchungstext FROM buchung WHERE id = :b"), {"b": ergebnis.buchung_id}
    ).scalar_one()
    assert buchungstext == "Bewirtung Kundengespräch"
    assert vorschlaege.liste(db, mandant_id, "OFFEN") == []


def test_freigabe_nur_einmal(db, mandant):
    benutzer_id, mandant_id = mandant
    vid = _vorschlag(db, mandant_id)
    vorschlaege.freigeben(db, mandant_id=mandant_id, benutzer_id=benutzer_id, vorschlag_id=vid)
    with pytest.raises(vorschlaege.VorschlagFehler, match="schon entschieden"):
        vorschlaege.freigeben(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, vorschlag_id=vid
        )


def test_nicht_aufgehender_vorschlag_laesst_sich_nicht_freigeben(db, mandant):
    benutzer_id, mandant_id = mandant
    schief = [
        {"konto": "4650", "soll_haben": "S", "betrag": "10,00"},
        {"konto": "1200", "soll_haben": "H", "betrag": "12,00"},
    ]
    vid = _vorschlag(db, mandant_id, schief, "schief")
    with pytest.raises(vorschlaege.VorschlagFehler):
        vorschlaege.freigeben(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, vorschlag_id=vid
        )
    assert vorschlaege.einzeln(db, mandant_id, vid)["status"] == "OFFEN"


def test_fremder_mandant_sieht_den_vorschlag_nicht(db, mandant):
    benutzer_id, mandant_id = mandant
    vid = _vorschlag(db, mandant_id)
    # Ein Benutzer hat genau einen Mandanten — der andere braucht einen eigenen.
    anderer_benutzer = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": f"kiv2-{sec.secrets.token_hex(6)}@example.de"},
    ).scalar_one()
    anderer = buch_dienst.mandant_anlegen(db, anderer_benutzer, "Anderer", None, 2026)
    with pytest.raises(vorschlaege.VorschlagFehler, match="gibt es nicht"):
        vorschlaege.freigeben(db, mandant_id=anderer, benutzer_id=benutzer_id, vorschlag_id=vid)


# ---------------------------------------------------------------------------
# Verwerfen
# ---------------------------------------------------------------------------
def test_verwerfen_braucht_einen_grund(db, mandant):
    benutzer_id, mandant_id = mandant
    vid = _vorschlag(db, mandant_id)
    with pytest.raises(vorschlaege.VorschlagFehler, match="Grund"):
        vorschlaege.verwerfen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, vorschlag_id=vid, grund="  "
        )
    vorschlaege.verwerfen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, vorschlag_id=vid,
        grund="Das war privat.",
    )
    v = vorschlaege.einzeln(db, mandant_id, vid)
    assert v["status"] == "VERWORFEN"
    assert v["verworfen_grund"] == "Das war privat."
    with pytest.raises(vorschlaege.VorschlagFehler, match="verworfen"):
        vorschlaege.freigeben(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, vorschlag_id=vid
        )


# ---------------------------------------------------------------------------
# Ueber HTTP
# ---------------------------------------------------------------------------
@pytest.fixture()
def angemeldet():
    with TestClient(app) as c:
        c.headers.update({"X-CSRF-Token": c.get("/api/auth/csrf").json()["csrf_token"]})
        email = f"kiapi-{sec.secrets.token_hex(6)}@example.de"
        antwort = c.post("/api/auth/registrieren", json={"email": email, "passwort": PASSWORT})
        assert antwort.status_code == 201, antwort.text
        token = antwort.json()["einrichtungstoken"]
        geheimnis = c.post(
            "/api/auth/2fa/einrichten", json={"einrichtungstoken": token}
        ).json()["geheimnis"]
        antwort = c.post(
            "/api/auth/2fa/bestaetigen",
            json={"einrichtungstoken": token, "code": pyotp.TOTP(geheimnis).now()},
        )
        assert antwort.status_code == 200, antwort.text
        with db_sitzung() as db:
            db.execute(
                text(
                    "DELETE FROM totp_verbraucht WHERE benutzer_id ="
                    " (SELECT id FROM benutzer WHERE lower(email) = :e)"
                ),
                {"e": email.lower()},
            )
        vorgang = c.post(
            "/api/auth/anmelden", json={"email": email, "passwort": PASSWORT}
        ).json()["vorgang"]
        antwort = c.post(
            "/api/auth/anmelden/2fa",
            json={"vorgang": vorgang, "code": pyotp.TOTP(geheimnis).now()},
        )
        assert antwort.status_code == 200, antwort.text
        antwort = c.post(
            "/api/mandant", json={"name": "KI-API", "rechtsform": None, "jahr": 2026}
        )
        assert antwort.status_code == 201, antwort.text
        mandant_id = antwort.json()["mandant_id"]
        yield c, mandant_id


def test_http_liste_freigeben_verwerfen(angemeldet):
    c, mandant_id = angemeldet
    from uuid import UUID

    with db_sitzung() as db:
        v1 = _vorschlag(db, UUID(mandant_id))
        v2 = _vorschlag(db, UUID(mandant_id), text_="Zweiter")

    antwort = c.get("/api/ki/vorschlaege")
    assert antwort.status_code == 200
    assert {v["id"] for v in antwort.json()} == {v1, v2}

    antwort = c.post(f"/api/ki/vorschlaege/{v1}/freigeben", json={})
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["buchung_id"]

    antwort = c.post(f"/api/ki/vorschlaege/{v2}/verwerfen", json={"grund": "doppelt"})
    assert antwort.status_code == 204, antwort.text

    assert c.get("/api/ki/vorschlaege").json() == []
    assert [v["id"] for v in c.get("/api/ki/vorschlaege?status=GEBUCHT").json()] == [v1]
    assert [v["id"] for v in c.get("/api/ki/vorschlaege?status=VERWORFEN").json()] == [v2]

    antwort = c.post(f"/api/ki/vorschlaege/{v1}/freigeben", json={})
    assert antwort.status_code == 422
    antwort = c.post("/api/ki/vorschlaege/keine-uuid/freigeben", json={})
    assert antwort.status_code == 422

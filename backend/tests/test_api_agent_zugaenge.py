"""Agent-Zugaenge in der Oberflaeche (AGENT-ZUGANG-UI-01).

Gesichert wird:
- Anlegen nur mit Passwort UND frischem 2FA-Code; jeder Fehlschlag zaehlt
  als Fehlversuch.
- Der Schluessel kommt genau einmal zurueck, taugt sofort fuer die
  Agent-Schnittstelle und steht nicht in der Liste.
- Liste und Sperren sehen nur den eigenen Mandanten.
- Ein gesperrter Zugang kommt nicht mehr herein.
- Ohne CSRF-Token und in der Demo geht nichts.
"""
from __future__ import annotations

import os

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.core.db import db_sitzung  # noqa: E402
from app.core.demo import demo_sperre  # noqa: E402
from app.main import app  # noqa: E402

PASSWORT = "einSicheresPasswort2026"
PFAD = "/api/agent-zugaenge"


def _codes_freigeben(email: str) -> None:
    """Gibt verbrauchte Zeitschritte frei — im Test gibt es nur drei Fenster."""
    with db_sitzung() as db:
        db.execute(
            text(
                "DELETE FROM totp_verbraucht WHERE benutzer_id ="
                " (SELECT id FROM benutzer WHERE lower(email) = :e)"
            ),
            {"e": email.lower()},
        )


def _angemeldet(name: str):
    """Ein angemeldeter Benutzer mit Mandant. Gibt (klient, email, geheimnis)."""
    c = TestClient(app)
    c.__enter__()
    c.headers.update({"X-CSRF-Token": c.get("/api/auth/csrf").json()["csrf_token"]})
    email = f"zugang-{sec.secrets.token_hex(6)}@example.de"
    token = c.post(
        "/api/auth/registrieren", json={"email": email, "passwort": PASSWORT}
    ).json()["einrichtungstoken"]
    geheimnis = c.post("/api/auth/2fa/einrichten", json={"einrichtungstoken": token}).json()[
        "geheimnis"
    ]
    assert c.post(
        "/api/auth/2fa/bestaetigen",
        json={"einrichtungstoken": token, "code": pyotp.TOTP(geheimnis).now()},
    ).status_code == 200
    _codes_freigeben(email)
    vorgang = c.post("/api/auth/anmelden", json={"email": email, "passwort": PASSWORT}).json()[
        "vorgang"
    ]
    assert c.post(
        "/api/auth/anmelden/2fa", json={"vorgang": vorgang, "code": pyotp.TOTP(geheimnis).now()}
    ).status_code == 200
    _codes_freigeben(email)
    assert c.post(
        "/api/mandant", json={"name": name, "rechtsform": None, "jahr": 2026}
    ).status_code == 201
    return c, email, geheimnis


@pytest.fixture()
def nutzer():
    c, email, geheimnis = _angemeldet("Zugang-Test")
    yield c, email, geheimnis
    c.__exit__(None, None, None)


def _anlegen(c, email, geheimnis, **aenderung):
    _codes_freigeben(email)
    daten = {
        "bezeichnung": "Buchhaltungs-Agent",
        "rechte": ["LESEN", "BUCHEN"],
        "tage": 7,
        "passwort": PASSWORT,
        "code": pyotp.TOTP(geheimnis).now(),
    }
    daten.update(aenderung)
    return c.post(PFAD, json=daten)


def _fehlversuche(email: str) -> int:
    with db_sitzung() as db:
        return db.execute(
            text("SELECT fehlversuche FROM benutzer WHERE lower(email) = :e"),
            {"e": email.lower()},
        ).scalar_one()


def test_anlegen_gibt_den_schluessel_einmal_und_er_funktioniert(nutzer):
    c, email, geheimnis = nutzer
    antwort = _anlegen(c, email, geheimnis)
    assert antwort.status_code == 201, antwort.text
    roh = antwort.json()["token"]
    assert roh.startswith(sec.AGENTTOKEN_PRAEFIX)

    with TestClient(app) as bot:
        konten = bot.get("/api/agent/saldenliste", headers={"Authorization": f"Bearer {roh}"})
    assert konten.status_code == 200, konten.text

    liste = c.get(PFAD).json()
    assert roh not in str(liste)
    (zugang,) = liste["zugaenge"]
    assert zugang["bezeichnung"] == "Buchhaltungs-Agent"
    assert zugang["rechte"] == ["LESEN", "BUCHEN"]
    assert zugang["stand"] == "AKTIV"
    assert {r["recht"] for r in liste["rechte"]} >= {"LESEN", "BUCHEN", "STORNIEREN"}


def test_in_der_datenbank_steht_nur_der_hash(nutzer):
    c, email, geheimnis = nutzer
    roh = _anlegen(c, email, geheimnis).json()["token"]
    with db_sitzung() as db:
        gespeichert = db.execute(
            text("SELECT token_hash FROM agent_zugang WHERE token_hash = :h"),
            {"h": sec.token_hashen(roh)},
        ).scalar_one()
        assert gespeichert != roh
        assert db.execute(
            text("SELECT count(*) FROM audit_log WHERE payload::text LIKE :r"),
            {"r": f"%{roh}%"},
        ).scalar_one() == 0


def test_falsches_passwort_wird_abgelehnt_und_gezaehlt(nutzer):
    c, email, geheimnis = nutzer
    vorher = _fehlversuche(email)
    antwort = _anlegen(c, email, geheimnis, passwort="falsch-falsch-falsch")
    assert antwort.status_code == 403
    assert _fehlversuche(email) == vorher + 1
    assert c.get(PFAD).json()["zugaenge"] == []


def test_falscher_code_wird_abgelehnt_und_gezaehlt(nutzer):
    c, email, geheimnis = nutzer
    vorher = _fehlversuche(email)
    antwort = _anlegen(c, email, geheimnis, code="000000")
    # Ein zufaellig gueltiger Code 000000 ist so unwahrscheinlich, dass der
    # Test das nicht abfaengt.
    assert antwort.status_code == 403
    assert _fehlversuche(email) == vorher + 1
    assert c.get(PFAD).json()["zugaenge"] == []


def test_derselbe_code_gilt_nur_einmal(nutzer):
    c, email, geheimnis = nutzer
    code = pyotp.TOTP(geheimnis).now()
    assert _anlegen(c, email, geheimnis, code=code).status_code == 201
    # Ohne _codes_freigeben: derselbe Code ein zweites Mal.
    antwort = c.post(
        PFAD,
        json={
            "bezeichnung": "Zweiter",
            "rechte": ["LESEN"],
            "tage": 7,
            "passwort": PASSWORT,
            "code": code,
        },
    )
    assert antwort.status_code == 403


def test_unbekanntes_recht_wird_abgelehnt(nutzer):
    c, email, geheimnis = nutzer
    antwort = _anlegen(c, email, geheimnis, rechte=["ALLES"])
    assert antwort.status_code == 422
    assert c.get(PFAD).json()["zugaenge"] == []


def test_laufzeit_ueber_einem_jahr_wird_abgelehnt(nutzer):
    c, email, geheimnis = nutzer
    assert _anlegen(c, email, geheimnis, tage=366).status_code == 422


def test_ohne_csrf_token_geht_nichts(nutzer):
    c, email, geheimnis = nutzer
    token = c.headers.pop("X-CSRF-Token")
    try:
        assert _anlegen(c, email, geheimnis).status_code == 403
    finally:
        c.headers["X-CSRF-Token"] = token
    assert c.get(PFAD).json()["zugaenge"] == []


def test_ohne_anmeldung_geht_nichts():
    with TestClient(app) as c:
        assert c.get(PFAD).status_code == 401


def test_sperren_beendet_den_zugang(nutzer):
    c, email, geheimnis = nutzer
    antwort = _anlegen(c, email, geheimnis).json()
    gesperrt = c.post(f"{PFAD}/{antwort['id']}/sperren", json={"grund": "Test beendet"})
    assert gesperrt.status_code == 200, gesperrt.text

    with TestClient(app) as bot:
        konten = bot.get(
            "/api/agent/saldenliste", headers={"Authorization": f"Bearer {antwort['token']}"}
        )
    assert konten.status_code == 401
    (zugang,) = c.get(PFAD).json()["zugaenge"]
    assert zugang["stand"] == "WIDERRUFEN"
    assert zugang["widerrufen_grund"] == "Test beendet"

    nochmal = c.post(f"{PFAD}/{antwort['id']}/sperren", json={"grund": "Test beendet"})
    assert nochmal.status_code == 409


def test_fremder_mandant_sieht_und_sperrt_nichts(nutzer):
    c, email, geheimnis = nutzer
    eigener = _anlegen(c, email, geheimnis).json()

    fremd, _, _ = _angemeldet("Fremder Betrieb")
    try:
        assert fremd.get(PFAD).json()["zugaenge"] == []
        antwort = fremd.post(f"{PFAD}/{eigener['id']}/sperren", json={"grund": "Angriff"})
        assert antwort.status_code == 404
    finally:
        fremd.__exit__(None, None, None)

    (zugang,) = c.get(PFAD).json()["zugaenge"]
    assert zugang["stand"] == "AKTIV"


def test_die_demo_sperrt_die_verwaltung():
    assert demo_sperre(PFAD, "application/json")
    assert demo_sperre(f"{PFAD}/irgendwas/sperren", "application/json")

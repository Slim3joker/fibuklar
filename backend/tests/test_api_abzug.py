"""HTTP-Tests fuer Bewirtung und Geschenke (S6.14).

Der Dienst ist in test_abzug.py geprueft. Hier geht es um die Schicht
dazwischen: deutsche Betraege, die Pflichtfelder des Nachweises als 422 mit
lesbarem Text, und dass die Vorschau dieselben Zeilen liefert wie die Buchung.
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
from app.main import app  # noqa: E402

PASSWORT = "einSicheresPasswort2026"


@pytest.fixture()
def klient():
    with TestClient(app) as c:
        antwort = c.get("/api/auth/csrf")
        c.headers.update({"X-CSRF-Token": antwort.json()["csrf_token"]})
        yield c


@pytest.fixture()
def angemeldet(klient):
    email = f"abzugapi-{sec.secrets.token_hex(6)}@example.de"
    antwort = klient.post("/api/auth/registrieren", json={"email": email, "passwort": PASSWORT})
    assert antwort.status_code == 201, antwort.text
    token = antwort.json()["einrichtungstoken"]
    antwort = klient.post("/api/auth/2fa/einrichten", json={"einrichtungstoken": token})
    geheimnis = antwort.json()["geheimnis"]
    antwort = klient.post(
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
    antwort = klient.post("/api/auth/anmelden", json={"email": email, "passwort": PASSWORT})
    vorgang = antwort.json()["vorgang"]
    antwort = klient.post(
        "/api/auth/anmelden/2fa",
        json={"vorgang": vorgang, "code": pyotp.TOTP(geheimnis).now()},
    )
    assert antwort.status_code == 200, antwort.text
    antwort = klient.post(
        "/api/mandant", json={"name": "Abzug-API", "rechtsform": None, "jahr": 2026}
    )
    assert antwort.status_code == 201, antwort.text
    antwort = klient.post(
        "/api/mandant/ust-status",
        json={
            "kleinunternehmer": False,
            "ust_verfahren": "IST",
            "gueltig_ab": "2026-01-01",
            "grund": "Testaufbau",
        },
    )
    assert antwort.status_code in (200, 201), antwort.text
    return klient


def test_regeln_tragen_ihren_vorbehalt(angemeldet):
    a = angemeldet.get("/api/abzug/regeln", params={"jahr": 2026})
    assert a.status_code == 200, a.text
    arten = {r["art"]: r for r in a.json()["regeln"]}
    assert arten["GESCHENK"]["freigrenze"] == "50.00"
    assert arten["BEWIRTUNG_GESCHAEFTLICH"]["abziehbar_prozent"] == "70.00"
    assert all(r["verifiziert"] is False for r in arten.values())


def test_bewirtung_vorschau_und_buchung_stimmen_ueberein(angemeldet):
    grund = {
        "datum": "2026-03-15",
        "betrag": "119,00",
        "zahlungsweg": "1200",
        "anlass_art": "GESCHAEFTLICH",
    }
    v = angemeldet.post("/api/bewirtung/vorschau", json=grund)
    assert v.status_code == 200, v.text
    assert v.json()["vorschau"]["ausgeglichen"] is True
    assert [z["konto"] for z in v.json()["zeilen"]] == ["4650", "4654", "1200"]

    # Ohne Teilnehmer: 422 mit dem Grund im Text.
    b = angemeldet.post(
        "/api/bewirtung",
        json={**grund, "ort": "Ratskeller", "anlass": "Angebotsbesprechung Webshop"},
    )
    assert b.status_code == 422, b.text
    assert "Teilnehmer" in b.json()["detail"]

    b = angemeldet.post(
        "/api/bewirtung",
        json={
            **grund,
            "ort": "Ratskeller",
            "teilnehmer": "A. Kunde, M. Muster",
            "anlass": "Angebotsbesprechung Webshop",
        },
    )
    assert b.status_code == 201, b.text
    assert b.json()["abziehbar"] == "83.30"

    liste = angemeldet.get("/api/bewirtung", params={"jahr": 2026}).json()["bewirtungen"]
    assert len(liste) == 1 and liste[0]["teilnehmer"] == "A. Kunde, M. Muster"


def test_geschenk_kumuliert_ueber_http(angemeldet):
    grund = {"datum": "2026-03-15", "zahlungsweg": "1200", "empfaenger": "Müller GmbH"}
    a = angemeldet.post("/api/geschenke", json={**grund, "betrag": "47,60"})
    assert a.status_code == 201, a.text
    assert a.json()["abziehbar"] is True

    v = angemeldet.post("/api/geschenke/vorschau", json={**grund, "betrag": "23,80"})
    assert v.status_code == 200, v.text
    assert v.json()["abziehbar"] is False and v.json()["summe_neu"] == "60.00"
    assert len(v.json()["bisherige"]) == 1

    u = angemeldet.get("/api/geschenke", params={"jahr": 2026}).json()
    assert u["empfaenger"][0]["summe_wert"] == "40.00"
    assert len(u["geschenke"]) == 1

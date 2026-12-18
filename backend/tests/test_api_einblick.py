"""Schnittstelle /api/einblick (EINBLICK-01)."""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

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
from app.services import buchen as buch  # noqa: E402

PASSWORT = "einSicheresPasswort2026"


@pytest.fixture()
def klient():
    with TestClient(app) as c:
        antwort = c.get("/api/auth/csrf")
        c.headers.update({"X-CSRF-Token": antwort.json()["csrf_token"]})
        yield c


@pytest.fixture()
def angemeldet(klient):
    email = f"einblickapi-{sec.secrets.token_hex(6)}@example.de"
    antwort = klient.post("/api/auth/registrieren", json={"email": email, "passwort": PASSWORT})
    assert antwort.status_code == 201, antwort.text
    token = antwort.json()["einrichtungstoken"]
    geheimnis = klient.post(
        "/api/auth/2fa/einrichten", json={"einrichtungstoken": token}
    ).json()["geheimnis"]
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
    vorgang = klient.post(
        "/api/auth/anmelden", json={"email": email, "passwort": PASSWORT}
    ).json()["vorgang"]
    antwort = klient.post(
        "/api/auth/anmelden/2fa",
        json={"vorgang": vorgang, "code": pyotp.TOTP(geheimnis).now()},
    )
    assert antwort.status_code == 200, antwort.text
    antwort = klient.post("/api/mandant", json={"name": "Einblick-API", "rechtsform": None, "jahr": 2025})
    assert antwort.status_code == 201, antwort.text
    with db_sitzung() as db:
        benutzer_id, mandant_id = db.execute(
            text("SELECT id, mandant_id FROM benutzer WHERE lower(email) = :e"),
            {"e": email.lower()},
        ).one()
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            soll_konto="1200", haben_konto="8400", brutto=Decimal("1190.00"),
            steuerschluessel="3", datum=date(2025, 3, 10), buchungstext="Honorar",
        )
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            soll_konto="4210", haben_konto="1200", brutto=Decimal("300.00"),
            steuerschluessel="0", datum=date(2025, 4, 1), buchungstext="Miete",
        )
    return klient


def test_api_einblick_liefert_strings_und_summen(angemeldet):
    antwort = angemeldet.get("/api/einblick", params={"jahr": 2025})
    assert antwort.status_code == 200, antwort.text
    d = antwort.json()
    eur = angemeldet.get("/api/eur", params={"jahr": 2025}).json()
    assert d["ergebnis"] == eur["gewinn"]
    assert d["einnahmen"] == "1190.00"
    assert d["umsatzsteuer"]["ein"] == "190.00"
    assert len(d["monate"]) == 12 and d["monate"][2]["einnahmen"] == "1190.00"
    assert isinstance(d["quellen"][0]["betrag"], str)
    assert d["stand"]["letzte_buchung"] == "2025-04-01"


def test_api_einblick_ohne_jahr_422(angemeldet):
    antwort = angemeldet.get("/api/einblick", params={"jahr": 1999})
    assert antwort.status_code == 422
    assert "1999" in antwort.text


def test_api_einblick_ohne_anmeldung_401(klient):
    assert klient.get("/api/einblick", params={"jahr": 2025}).status_code == 401

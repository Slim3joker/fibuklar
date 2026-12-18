"""HTTP-Tests der unentgeltlichen Wertabgaben (S6.11).

Der Dienst ist in `test_wertabgabe.py` geprueft. Hier geht es um die Schicht
dazwischen: dass die Uebersicht die Arten samt Vorbehalt liefert, dass die
Summe je Formularzeile stimmt (das ist die Zahl, wegen der jemand die Seite
ueberhaupt aufruft), dass die Eingabeart ueber HTTP wirkt und ohne Angabe
brutto gilt, und dass ein unbrauchbarer Betrag als lesbarer Fehler
zurueckkommt und nicht als Absturz.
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
    email = f"wertabgabeapi-{sec.secrets.token_hex(6)}@example.de"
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
        "/api/mandant", json={"name": "Wertabgabe-API", "rechtsform": None, "jahr": 2026}
    )
    assert antwort.status_code == 201, antwort.text
    return klient


def test_arten_tragen_ihren_vorbehalt(angemeldet):
    a = angemeldet.get("/api/wertabgabe", params={"jahr": 2026})
    assert a.status_code == 200, a.text
    arten = {r["art"]: r for r in a.json()["arten"]}
    assert arten["KFZ_NUTZUNG_19"]["eur_zeile"] == "20"
    assert arten["WARENENTNAHME_19"]["eur_zeile"] == "21"
    assert arten["WARENENTNAHME_OHNE_UST"]["steuersatz"] is None
    assert all(r["verifiziert"] is False for r in arten.values())


def test_buchen_und_summe_je_formularzeile(angemeldet):
    erste = angemeldet.post(
        "/api/wertabgabe/buchen",
        json={
            "art": "KFZ_NUTZUNG_19",
            "datum": "2026-01-31",
            "betrag": "400.00",
            "eingabeart": "NETTO",
            "beschreibung": "1-%-Regelung, Bruttolistenpreis 40.000 €",
        },
    )
    assert erste.status_code == 201, erste.text
    assert erste.json()["umsatzsteuer"] == "76.00"
    assert erste.json()["betrag"] == "476.00"

    # Ohne `eingabeart` gilt brutto: 107,00 € zu 7 % sind 100,00 € Netto.
    zweite = angemeldet.post(
        "/api/wertabgabe/buchen",
        json={
            "art": "WARENENTNAHME_7",
            "datum": "2026-02-10",
            "betrag": "107.00",
            "beschreibung": None,
        },
    )
    assert zweite.status_code == 201, zweite.text
    assert zweite.json()["eingabeart"] == "BRUTTO"
    assert zweite.json()["bemessungsgrundlage"] == "100.00"
    # Ohne Ermittlungsangabe muss die Warnung kommen — buchen darf er trotzdem.
    assert any("162 AO" in w for w in zweite.json()["warnungen"])

    u = angemeldet.get("/api/wertabgabe", params={"jahr": 2026}).json()
    je_zeile = {z["eur_zeile"]: z["summe"] for z in u["je_eur_zeile"]}
    # Netto je Zeile — das ist die Zahl, die im Formular steht.
    assert je_zeile == {"20": "400.00", "21": "100.00"}
    assert len(u["gebucht"]) == 2
    # Die Freitextangabe kommt entschlüsselt zurück.
    assert u["gebucht"][0]["beschreibung"].startswith("1-%-Regelung")


def test_unbrauchbarer_betrag_wird_lesbar_abgewiesen(angemeldet):
    a = angemeldet.post(
        "/api/wertabgabe/buchen",
        json={
            "art": "WARENENTNAHME_19",
            "datum": "2026-03-15",
            "betrag": "0.00",
        },
    )
    # Pydantic faengt die Null schon am Rand ab (gt=0).
    assert a.status_code == 422, a.text

    b = angemeldet.post(
        "/api/wertabgabe/buchen",
        json={
            "art": "GIBT_ES_NICHT",
            "datum": "2026-03-15",
            "betrag": "100.00",
        },
    )
    assert b.status_code == 422, b.text
    assert "Entnahmeart" in b.json()["detail"]

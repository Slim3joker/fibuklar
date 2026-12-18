"""Der Agent liest, bucht und storniert (AGENT-02, Migration 0044).

Gesichert wird:
- Jede Route verlangt ihr Recht. Ein Zugang aus der Zeit vor 0044 (nur
  BELEG_ANLEGEN/VORSCHLAG_SCHREIBEN) kommt an keine davon.
- Gebucht wird in den Mandanten des Tokens, ueber den Buchungsdienst der
  Maske, und das audit_log nennt den Agenten.
- Ein Satz, der nicht aufgeht, bucht nichts. Eine Vorschau bucht nichts.
- Derselbe idempotenz_schluessel bucht genau einmal.
- Fremde Buchungen, Belege und Bankumsaetze sind nicht erreichbar.
- Ein zweites Storno derselben Buchung entsteht nicht.
"""
from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest
from conftest import sqlalchemy_url
from fastapi.testclient import TestClient
from speicherarchiv import archiv  # noqa: F401 — Fixture
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.main import app  # noqa: E402
from app.services import agent_zugang  # noqa: E402
from app.services import bank as bank_dienst  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402

ALLE = ("LESEN", "BUCHEN", "STORNIEREN")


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
def klient(archiv):  # noqa: F811
    with TestClient(app) as c:
        yield c


def _bot(db, rechte=ALLE):
    email = f"agentbuch-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Agent-Buchhaltung", None, 2026)
    db.commit()
    zugang_id, roh = agent_zugang.anlegen(
        db, benutzer_email=email, bezeichnung="Buchhaltungs-Agent", rechte=list(rechte)
    )
    db.commit()
    return SimpleNamespace(
        benutzer_id=benutzer_id,
        mandant_id=mandant_id,
        zugang_id=zugang_id,
        kopf={"Authorization": f"Bearer {roh}"},
    )


def _anzahl(db, sql, **p) -> int:
    db.rollback()  # frischer Schnappschuss
    return db.execute(text(sql), p).scalar_one()


def _ausgabe(**ueber):
    eingabe = {
        "datum": "2026-03-16",
        "belegdatum": "2026-03-15",
        "buchungstext": "Druckerpapier Musterlieferant",
        "zeilen": [
            {"konto": "4930", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
            {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
        ],
    }
    eingabe.update(ueber)
    return eingabe


EINLAGE = {
    "datum": "2026-03-02",
    "buchungstext": "Privateinlage",
    "zeilen": [
        {"konto": "1200", "soll_haben": "S", "betrag": "500,00"},
        {"konto": "1890", "soll_haben": "H", "betrag": "500,00"},
    ],
}

BUCHUNGEN_DES_MANDANTEN = "SELECT count(*) FROM buchung WHERE mandant_id = :m"


# ---------------------------------------------------------------------------
# Rechte
# ---------------------------------------------------------------------------
def test_alter_zugang_kommt_an_keine_der_neuen_routen(db, klient):
    bot = _bot(db, rechte=("BELEG_ANLEGEN", "VORSCHLAG_SCHREIBEN"))
    antworten = [
        klient.get("/api/agent/journal", headers=bot.kopf),
        klient.get("/api/agent/saldenliste", headers=bot.kopf),
        klient.get("/api/agent/belege/offen", headers=bot.kopf),
        klient.post("/api/agent/buchungen", headers=bot.kopf, json=EINLAGE),
        klient.post("/api/agent/buchungen/vorschau", headers=bot.kopf,
                    json={"datum": "2026-03-02", "zeilen": EINLAGE["zeilen"]}),
        klient.post(f"/api/agent/buchungen/{uuid.uuid4()}/storno", headers=bot.kopf,
                    json={"grund": "Test"}),
    ]
    assert [a.status_code for a in antworten] == [403] * 6
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 0


def test_jedes_recht_oeffnet_nur_seine_routen(db, klient):
    nur_lesen = _bot(db, rechte=("LESEN",))
    nur_buchen = _bot(db, rechte=("BUCHEN",))
    assert klient.get("/api/agent/journal", headers=nur_lesen.kopf).status_code == 200
    abgewiesen = klient.post("/api/agent/buchungen", headers=nur_lesen.kopf, json=EINLAGE)
    assert abgewiesen.status_code == 403
    assert klient.get("/api/agent/journal", headers=nur_buchen.kopf).status_code == 403

    gebucht = klient.post("/api/agent/buchungen", headers=nur_buchen.kopf, json=EINLAGE)
    assert gebucht.status_code == 201, gebucht.text
    storno = klient.post(
        f"/api/agent/buchungen/{gebucht.json()['buchung_id']}/storno",
        headers=nur_buchen.kopf,
        json={"grund": "Test"},
    )
    assert storno.status_code == 403


def test_ohne_token_401(klient):
    assert klient.post("/api/agent/buchungen", json=EINLAGE).status_code == 401


# ---------------------------------------------------------------------------
# Buchen
# ---------------------------------------------------------------------------
def test_buchung_landet_im_mandanten_des_tokens_und_im_protokoll(db, klient):
    bot = _bot(db)
    antwort = klient.post("/api/agent/buchungen", headers=bot.kopf, json=_ausgabe())
    assert antwort.status_code == 201, antwort.text
    daten = antwort.json()
    assert daten["bereits_vorhanden"] is False
    assert daten["beleg_nr"] >= 1

    db.rollback()
    kopf = db.execute(
        text("SELECT mandant_id, created_by, buchungstext FROM buchung WHERE id = :b"),
        {"b": daten["buchung_id"]},
    ).one()
    assert kopf.mandant_id == bot.mandant_id
    assert kopf.created_by == bot.benutzer_id
    # Derselbe Dienst wie die Maske: die Vorsteuer steht als eigene Position da.
    konten = db.execute(
        text("SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
             " WHERE buchung_id = :b ORDER BY konto_nr"),
        {"b": daten["buchung_id"]},
    ).all()
    assert [(k.konto_nr, k.soll_haben, str(k.betrag)) for k in konten] == [
        ("1200", "H", "119.00"),
        ("1576", "S", "19.00"),
        ("4930", "S", "100.00"),
    ]
    protokoll = db.execute(
        text("SELECT payload FROM audit_log WHERE aktion = 'AGENT_BUCHUNG'"
             " AND objekt_id = :b"),
        {"b": daten["buchung_id"]},
    ).scalar_one()
    assert protokoll["agent_zugang_id"] == str(bot.zugang_id)
    assert protokoll["agent"] == "Buchhaltungs-Agent"


def test_satz_der_nicht_aufgeht_bucht_nichts(db, klient):
    bot = _bot(db)
    zeilen = [
        {"konto": "1200", "soll_haben": "S", "betrag": "500,00"},
        {"konto": "1890", "soll_haben": "H", "betrag": "499,00"},
    ]
    antwort = klient.post(
        "/api/agent/buchungen", headers=bot.kopf, json=dict(EINLAGE, zeilen=zeilen)
    )
    assert antwort.status_code == 422
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 0


def test_steuersatz_statt_schluessel_wird_abgewiesen(db, klient):
    bot = _bot(db)
    zeilen = [
        {"konto": "4930", "soll_haben": "S", "betrag": "119,00", "steuersatz": "19"},
        {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
    ]
    antwort = klient.post("/api/agent/buchungen", headers=bot.kopf, json=_ausgabe(zeilen=zeilen))
    assert antwort.status_code == 422
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 0


def test_vorschau_bucht_nicht(db, klient):
    bot = _bot(db)
    antwort = klient.post(
        "/api/agent/buchungen/vorschau",
        headers=bot.kopf,
        json={"datum": "2026-03-16", "zeilen": _ausgabe()["zeilen"]},
    )
    assert antwort.status_code == 200, antwort.text
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 0


def test_gleicher_schluessel_bucht_genau_einmal(db, klient):
    bot = _bot(db)
    eingabe = dict(EINLAGE, idempotenz_schluessel="n26-2026-03-02-einlage-500")
    erste = klient.post("/api/agent/buchungen", headers=bot.kopf, json=eingabe)
    zweite = klient.post("/api/agent/buchungen", headers=bot.kopf, json=eingabe)
    assert erste.status_code == 201, erste.text
    assert zweite.status_code == 200, zweite.text
    assert zweite.json()["bereits_vorhanden"] is True
    assert zweite.json()["buchung_id"] == erste.json()["buchung_id"]
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 1


def test_schluessel_gilt_je_zugang(db, klient):
    """Zwei Agenten duerfen zufaellig denselben Schluessel waehlen."""
    a, b = _bot(db), _bot(db)
    eingabe = dict(EINLAGE, idempotenz_schluessel="gleicher-schluessel")
    assert klient.post("/api/agent/buchungen", headers=a.kopf, json=eingabe).status_code == 201
    assert klient.post("/api/agent/buchungen", headers=b.kopf, json=eingabe).status_code == 201


def test_fremder_beleg_wird_abgewiesen(db, klient):
    bot = _bot(db)
    antwort = klient.post(
        "/api/agent/buchungen", headers=bot.kopf, json=_ausgabe(beleg_id=str(uuid.uuid4()))
    )
    assert antwort.status_code == 422
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 0


def test_bankumsatz_wird_einmal_als_gebucht_vermerkt(db, klient):
    bot = _bot(db)
    bank_dienst.importieren(
        db,
        mandant_id=bot.mandant_id,
        benutzer_id=bot.benutzer_id,
        inhalt=(
            "Buchungstag;Betrag;Gegenpartei;Verwendungszweck\n"
            f"02.03.2026;500,00;Hakan;Einlage {sec.secrets.token_hex(4)}\n"
        ).encode(),
        dateiname="n26.csv",
        zuordnung={"buchungstag": "Buchungstag", "betrag": "Betrag",
                   "gegenpartei": "Gegenpartei", "verwendungszweck": "Verwendungszweck"},
    )
    db.commit()
    umsatz = bank_dienst.offene(db, bot.mandant_id)[0]["id"]

    erste = klient.post(
        "/api/agent/buchungen", headers=bot.kopf, json=dict(EINLAGE, bank_umsatz_id=umsatz)
    )
    assert erste.status_code == 201, erste.text
    zweite = klient.post(
        "/api/agent/buchungen", headers=bot.kopf, json=dict(EINLAGE, bank_umsatz_id=umsatz)
    )
    assert zweite.status_code == 409
    # Die zweite Buchung ist mit dem Konflikt zurueckgerollt.
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 1
    assert _anzahl(
        db, "SELECT count(*) FROM bank_umsatz WHERE id = :u AND status = 'GEBUCHT'", u=umsatz
    ) == 1


def test_fremder_bankumsatz_ist_nicht_buchbar(db, klient):
    fremd, bot = _bot(db), _bot(db)
    bank_dienst.importieren(
        db,
        mandant_id=fremd.mandant_id,
        benutzer_id=fremd.benutzer_id,
        inhalt=f"Buchungstag;Betrag\n02.03.2026;{sec.secrets.randbelow(900) + 100},00\n".encode(),
        dateiname="fremd.csv",
        zuordnung={"buchungstag": "Buchungstag", "betrag": "Betrag"},
    )
    db.commit()
    umsatz = bank_dienst.offene(db, fremd.mandant_id)[0]["id"]
    antwort = klient.post(
        "/api/agent/buchungen", headers=bot.kopf, json=dict(EINLAGE, bank_umsatz_id=umsatz)
    )
    assert antwort.status_code == 409
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 0


# ---------------------------------------------------------------------------
# Stornieren
# ---------------------------------------------------------------------------
def test_storno_genau_einmal(db, klient):
    bot = _bot(db)
    buchung = klient.post("/api/agent/buchungen", headers=bot.kopf, json=EINLAGE).json()
    pfad = f"/api/agent/buchungen/{buchung['buchung_id']}/storno"

    erste = klient.post(pfad, headers=bot.kopf, json={"grund": "Dublette"})
    assert erste.status_code == 201, erste.text
    zweite = klient.post(pfad, headers=bot.kopf, json={"grund": "Dublette"})
    assert zweite.status_code == 409
    storno_des_stornos = klient.post(
        f"/api/agent/buchungen/{erste.json()['storno_id']}/storno",
        headers=bot.kopf,
        json={"grund": "zurueck"},
    )
    assert storno_des_stornos.status_code == 409

    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=bot.mandant_id) == 2
    assert _anzahl(
        db,
        "SELECT count(*) FROM audit_log WHERE aktion = 'AGENT_STORNO'"
        " AND objekt_id = :b AND payload->>'agent_zugang_id' = :z",
        b=buchung["buchung_id"],
        z=str(bot.zugang_id),
    ) == 1
    journal = klient.get("/api/agent/journal", headers=bot.kopf).json()
    original = next(e for e in journal if e["id"] == buchung["buchung_id"])
    assert original["storniert"] is True


def test_fremde_buchung_ist_nicht_vorhanden(db, klient):
    a, b = _bot(db), _bot(db)
    buchung = klient.post("/api/agent/buchungen", headers=a.kopf, json=EINLAGE).json()
    antwort = klient.post(
        f"/api/agent/buchungen/{buchung['buchung_id']}/storno",
        headers=b.kopf,
        json={"grund": "nicht meine"},
    )
    assert antwort.status_code == 404
    assert _anzahl(db, BUCHUNGEN_DES_MANDANTEN, m=a.mandant_id) == 1
    assert buchung["buchung_id"] not in {
        e["id"] for e in klient.get("/api/agent/journal", headers=b.kopf).json()
    }


# ---------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------
def test_saldenliste_und_kontenblatt_zeigen_die_eigenen_buchungen(db, klient):
    bot = _bot(db)
    assert klient.post("/api/agent/buchungen", headers=bot.kopf, json=EINLAGE).status_code == 201

    salden = klient.get("/api/agent/saldenliste?jahr=2026", headers=bot.kopf)
    assert salden.status_code == 200, salden.text
    assert {"1200", "1890"} <= {z["konto_nr"] for z in salden.json()["zeilen"]}

    blatt = klient.get("/api/agent/kontenblatt/1200?jahr=2026", headers=bot.kopf)
    assert blatt.status_code == 200, blatt.text
    assert klient.get("/api/agent/kontenblatt/0001", headers=bot.kopf).status_code == 404


def test_offene_belege_ohne_private_details(db, klient):
    bot = _bot(db)
    antwort = klient.get("/api/agent/belege/offen", headers=bot.kopf)
    assert antwort.status_code == 200
    assert antwort.json() == []

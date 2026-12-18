"""AUDIT-01: Eine Buchung darf nur die eigene, offene E-Rechnung abhaken.

`erech_id` kommt aus der Anfrage. Der Fremdschluessel `gebucht_als` kennt den
Mandanten nicht, und RLS gibt es nicht — die Bedingung im UPDATE ist die
einzige Grenze.
"""
from __future__ import annotations

import uuid

from sqlalchemy import text

from test_api_abzug import angemeldet, klient  # noqa: F401 — Fixtures
from speicherarchiv import archiv  # noqa: F401 — Fixture

from app.core import sicherheit as sec  # noqa: E402
from app.core.db import db_sitzung  # noqa: E402
from app.services import belege, buchen  # noqa: E402

PDF = b"%PDF-1.4\n% Testdatei E-Rechnung\ntrailer<<>>\n%%EOF\n"


def _erech(db, mandant_id):
    beleg_id = belege.hochladen(
        db, mandant_id=mandant_id, inhalt=PDF + sec.secrets.token_bytes(8),
        dateiname="rechnung.pdf",
    ).id
    return db.execute(
        text(
            "INSERT INTO erech_rechnung (mandant_id, beleg_id, richtung, syntax,"
            " ist_erechnung, rechnungsnummer, waehrung)"
            " VALUES (:m, :b, 'EMPFANG', 'CII', TRUE, 'TEST-1', 'EUR') RETURNING id"
        ),
        {"m": mandant_id, "b": beleg_id},
    ).scalar_one()


def _gebucht_als(erech_id):
    with db_sitzung() as db:
        return db.execute(
            text("SELECT gebucht_als FROM erech_rechnung WHERE id = :e"), {"e": erech_id}
        ).scalar_one()


def _buche(k, erech_id):
    return k.post(
        "/api/buchung",
        json={"datum": "2026-03-15", "buchungstext": "Bürobedarf", "soll_konto": "4930",
              "haben_konto": "1200", "betrag": "119,00", "steuerschluessel": "9",
              "erech_id": str(erech_id)},
    )


def _eigener(k):
    return uuid.UUID(k.get("/api/auth/ich").json()["mandant_id"])


def test_fremde_erechnung_wird_nicht_abgehakt(angemeldet, archiv):  # noqa: F811
    with db_sitzung() as db:
        b = db.execute(
            text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
            {"e": f"fremd-{sec.secrets.token_hex(6)}@example.de"},
        ).scalar_one()
        fremd = buchen.mandant_anlegen(db, b, "Anderer Betrieb", None, 2026)
        erech_id = _erech(db, fremd)

    vorher = len(angemeldet.get("/api/journal").json())
    antwort = _buche(angemeldet, erech_id)
    assert antwort.status_code == 409, antwort.text
    assert _gebucht_als(erech_id) is None
    # Die Buchung faellt mit — sonst stuende sie ohne ihren Anlass im Journal.
    assert len(angemeldet.get("/api/journal").json()) == vorher


def test_eigene_erechnung_wird_genau_einmal_abgehakt(angemeldet, archiv):  # noqa: F811
    with db_sitzung() as db:
        erech_id = _erech(db, _eigener(angemeldet))

    antwort = _buche(angemeldet, erech_id)
    assert antwort.status_code == 201, antwort.text
    erste = _gebucht_als(erech_id)
    assert str(erste) == antwort.json()["buchung_id"]

    assert _buche(angemeldet, erech_id).status_code == 409
    assert _gebucht_als(erech_id) == erste

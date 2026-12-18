"""HTTP-Tests fuer den Anlagenabgang.

Der Dienst ist in test_anlagenabgang.py geprueft. Hier: CSRF, lesbare 422 und
dass Plan und Verzeichnis den Abgang ueber die API zeigen.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from test_api_abzug import PASSWORT, angemeldet, klient  # noqa: F401 — Fixtures
from speicherarchiv import archiv  # noqa: F401 — Fixture

from app.core import sicherheit as sec  # noqa: E402
from app.core.db import db_sitzung  # noqa: E402


def _laptop(k) -> str:
    antwort = k.post(
        "/api/anlage",
        json={"bezeichnung": "Laptop", "anschaffungsdatum": "2026-01-15",
              "ak_netto": "1200,00", "methode": "LINEAR", "nutzungsdauer_jahre": 3,
              "anlagekonto": "0420"},
    )
    assert antwort.status_code == 201, antwort.text
    return antwort.json()["anlagegut_id"]


def test_abgang_ueber_die_api(angemeldet, archiv):  # noqa: F811
    gut = _laptop(angemeldet)
    antwort = angemeldet.post(
        f"/api/anlage/{gut}/abgang", json={"datum": "2026-06-30", "grund": "VERKAUF"}
    )
    assert antwort.status_code == 200, antwort.text
    e = antwort.json()
    assert (e["afa_abgangsjahr"], e["restbuchwert"]) == ("200.00", "1000.00")

    plan = angemeldet.get(f"/api/anlage/{gut}/plan").json()
    assert plan["anlagegut"]["abgang_grund"] == "VERKAUF"
    assert plan["restbuchwert"] == "0.00"
    assert plan["abgang_restbuchwert"] == "1000.00"


def test_unbekannter_grund_ist_422(angemeldet):  # noqa: F811
    gut = _laptop(angemeldet)
    antwort = angemeldet.post(
        f"/api/anlage/{gut}/abgang", json={"datum": "2026-06-30", "grund": "VERLOREN"}
    )
    assert antwort.status_code == 422


def test_abgang_ohne_csrf_wird_abgewiesen(angemeldet, archiv):  # noqa: F811
    gut = _laptop(angemeldet)
    angemeldet.headers.pop("X-CSRF-Token")
    antwort = angemeldet.post(
        f"/api/anlage/{gut}/abgang", json={"datum": "2026-06-30", "grund": "VERKAUF"}
    )
    assert antwort.status_code == 403
    assert archiv.objekte == {}


def test_zuruecknehmen_ueber_die_api(angemeldet, archiv):  # noqa: F811
    gut = _laptop(angemeldet)
    angemeldet.post(
        f"/api/anlage/{gut}/abgang", json={"datum": "2026-06-30", "grund": "VERSCHROTTUNG"}
    )
    antwort = angemeldet.post(
        f"/api/anlage/{gut}/abgang/zuruecknehmen", json={"grund": "Falsches Gerät"}
    )
    assert antwort.status_code == 200, antwort.text
    assert len(antwort.json()["stornobuchungen"]) == 2
    plan = angemeldet.get(f"/api/anlage/{gut}/plan").json()
    assert plan["anlagegut"]["abgang_datum"] is None
    assert plan["restbuchwert"] == "1200.00"


# ---------------------------------------------------------------------------
# AUDIT-01: Die Ruecknahme ist ein Storno und verlangt dieselbe Bestaetigung
# ---------------------------------------------------------------------------
def _bestaetigung_veralten(k):
    with db_sitzung() as db:
        db.execute(
            text(
                "UPDATE sitzung SET reauth_am = now() - interval '20 minutes'"
                " WHERE token_hash = :t"
            ),
            {"t": sec.token_hashen(k.cookies["fibuklar_sitzung"])},
        )


def _ausgeschieden(k) -> str:
    gut = _laptop(k)
    antwort = k.post(
        f"/api/anlage/{gut}/abgang", json={"datum": "2026-06-30", "grund": "VERKAUF"}
    )
    assert antwort.status_code == 200, antwort.text
    return gut


def test_zuruecknehmen_ohne_frische_bestaetigung_ist_403(angemeldet, archiv):  # noqa: F811
    gut = _ausgeschieden(angemeldet)
    _bestaetigung_veralten(angemeldet)
    for daten in ({"grund": "Falsches Gerät"},
                  {"grund": "Falsches Gerät", "passwort": "falsch"}):
        antwort = angemeldet.post(f"/api/anlage/{gut}/abgang/zuruecknehmen", json=daten)
        assert antwort.status_code == 403, antwort.text
        assert "Passwort" in antwort.json()["detail"]
    plan = angemeldet.get(f"/api/anlage/{gut}/plan").json()
    assert plan["anlagegut"]["abgang_datum"] == "2026-06-30"


def test_zuruecknehmen_mit_passwort_geht(angemeldet, archiv):  # noqa: F811
    gut = _ausgeschieden(angemeldet)
    _bestaetigung_veralten(angemeldet)
    antwort = angemeldet.post(
        f"/api/anlage/{gut}/abgang/zuruecknehmen",
        json={"grund": "Falsches Gerät", "passwort": PASSWORT},
    )
    assert antwort.status_code == 200, antwort.text
    assert len(antwort.json()["stornobuchungen"]) == 2

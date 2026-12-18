"""Bankregeln über HTTP (BANK-REGEL-01): vom N26-Import bis zum Vorschlag.

Der Ablauf im Alltag: Export einlesen, einen Umsatz zuordnen und die
Regel merken, danach trägt der nächste Umsatz derselben Gegenpartei den
Vorschlag. Gebucht wird dabei nie von selbst.
"""
from __future__ import annotations

import json

from test_api_buchung import angemeldet, klient  # noqa: F401  (Fixtures)

N26 = (
    '"Booking Date","Value Date","Partner Name","Partner Iban",Type,'
    '"Payment Reference","Account Name","Amount (EUR)","Original Amount",'
    '"Original Currency","Exchange Rate"\n'
    '2026-10-21,2026-10-21,VOICETOOLS.IO,,Presentment,,Hauptkonto,-22.50,25.28,USD,0.89\n'
    '2026-11-04,2026-11-03,VOICETOOLS.IO,,Presentment,,Hauptkonto,-20.47,23.00,USD,0.89\n'
    '2026-10-13,2026-10-13,P.KURSPORTAL.COM/AB12C,,"Presentment Refund",,Hauptkonto,89.00,100.00,USD,0.89\n'
).encode("utf-8-sig")


def _importieren(k):
    a = k.post(
        "/api/bank/analyse", files={"datei": ("n26.csv", N26, "text/csv")}
    ).json()
    assert a["fehler"] == []
    r = k.post(
        "/api/bank/import",
        files={"datei": ("n26.csv", N26, "text/csv")},
        data={"zuordnung": json.dumps(a["zuordnung"]), "sachkonto_nr": "1200"},
    )
    assert r.status_code == 201, r.text


def _kategorie(k):
    stamm = k.get("/api/kategorien", params={"jahr": 2026}).json()
    return stamm["ausgaben"][0]["schluessel"]


def test_regel_gibt_vorschlag_und_bucht_nicht(angemeldet):
    k = angemeldet
    _importieren(k)
    kat = _kategorie(k)

    r = k.post(
        "/api/bank/regel",
        json={
            "muster": "voicetools.io", "richtung": "AUSGABE", "aktion": "KATEGORIE",
            "kategorie_schluessel": kat, "steuerschluessel": "0",
        },
    )
    assert r.status_code == 201, r.text

    uebersicht = k.get("/api/bank/umsaetze").json()
    assert len(uebersicht["regeln"]) == 1
    nach_name = {u["gegenpartei"]: u for u in uebersicht["offene"]}

    abo = [u for u in uebersicht["offene"] if u["gegenpartei"] == "VOICETOOLS.IO"]
    assert len(abo) == 2
    assert all(u["regel"]["kategorie_schluessel"] == kat for u in abo)
    assert all(u["regel"]["steuerschluessel"] == "0" for u in abo)

    # Die Rueckbuchung ist eine Einnahme und trifft die Regel der Ausgabe nicht.
    kurs = nach_name["P.KURSPORTAL.COM/AB12C"]
    assert kurs["regel"] is None
    assert kurs["muster_vorschlag"] == "p.kursportal.com"

    # Gebucht wurde nichts: alle drei Umsaetze sind weiter offen.
    assert uebersicht["stand"]["offen"] == 3
    assert uebersicht["stand"]["gebucht"] == 0


def test_unbekannte_kategorie_wird_mit_422_abgewiesen(angemeldet):
    r = angemeldet.post(
        "/api/bank/regel",
        json={
            "muster": "voicetools.io", "richtung": "AUSGABE", "aktion": "KATEGORIE",
            "kategorie_schluessel": "gibt-es-nicht",
        },
    )
    assert r.status_code == 422


def test_abschalten_nimmt_den_vorschlag_weg(angemeldet):
    k = angemeldet
    _importieren(k)
    kat = _kategorie(k)
    regel_id = k.post(
        "/api/bank/regel",
        json={
            "muster": "voicetools.io", "richtung": "AUSGABE", "aktion": "KATEGORIE",
            "kategorie_schluessel": kat, "steuerschluessel": "9",
        },
    ).json()["id"]

    r = k.post(f"/api/bank/regel/{regel_id}/deaktivieren")
    assert r.status_code == 200
    uebersicht = k.get("/api/bank/umsaetze").json()
    assert uebersicht["regeln"] == []
    assert all(u["regel"] is None for u in uebersicht["offene"])

    # Ein zweites Mal geht nicht, und das ist eine klare Antwort, kein Absturz.
    assert k.post(f"/api/bank/regel/{regel_id}/deaktivieren").status_code == 409


def test_regel_ohne_csrf_token_wird_abgewiesen(angemeldet):
    k = angemeldet
    token = k.headers.pop("X-CSRF-Token")
    try:
        r = k.post(
            "/api/bank/regel",
            json={"muster": "abc", "richtung": "AUSGABE", "aktion": "ABLEGEN", "grund": "privat"},
        )
        assert r.status_code in (400, 403)
    finally:
        k.headers["X-CSRF-Token"] = token

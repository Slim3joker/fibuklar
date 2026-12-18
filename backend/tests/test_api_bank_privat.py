"""Privateinlage, Privatentnahme und „Privat bezahlt" (BANK-PRIVAT-01).

Der teure Fehler hier wäre eine Einlage, die als Einnahme in den Gewinn läuft
(Gewinn um die Einlage zu hoch), oder eine Privatentnahme, die als
Betriebsausgabe zählt. Deshalb wird nach jeder Buchung der Gewinn der EÜR
verglichen: Privates darf ihn nicht bewegen.
"""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import text

from app.core.db import db_sitzung
from test_api_buchung import angemeldet, klient  # noqa: F401  (Fixtures)

KOPF = (
    '"Booking Date","Value Date","Partner Name","Partner Iban",Type,'
    '"Payment Reference","Account Name","Amount (EUR)","Original Amount",'
    '"Original Currency","Exchange Rate"\n'
)
DATEI = (
    KOPF
    + '2026-10-07,2026-10-07,"Max Muster",DE00000000000000000000,"Credit Transfer",,Hauptkonto,600.00,,,\n'
    + '2026-10-08,2026-10-08,"Supermarkt",,Presentment,,Hauptkonto,-25.50,,,\n'
).encode("utf-8-sig")


def _gewinn(k) -> Decimal:
    r = k.get("/api/eur", params={"jahr": 2026})
    assert r.status_code == 200, r.text
    return Decimal(r.json()["gewinn"])


def _positionen(buchung_id: str):
    with db_sitzung() as db:
        return [
            tuple(p)
            for p in db.execute(
                text(
                    "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
                    " WHERE buchung_id = :b ORDER BY position_nr"
                ),
                {"b": buchung_id},
            ).all()
        ]


def _einlesen(k) -> dict:
    a = k.post("/api/bank/analyse", files={"datei": ("n26.csv", DATEI, "text/csv")}).json()
    assert a["fehler"] == []
    r = k.post(
        "/api/bank/import",
        files={"datei": ("n26.csv", DATEI, "text/csv")},
        data={"zuordnung": json.dumps(a["zuordnung"]), "sachkonto_nr": "1200"},
    )
    assert r.status_code == 201, r.text
    offene = k.get("/api/bank/umsaetze").json()["offene"]
    return {u["richtung"]: u for u in offene}


def test_privateinlage_bewegt_den_gewinn_nicht(angemeldet):
    k = angemeldet
    umsatz = _einlesen(k)["EINNAHME"]
    vorher = _gewinn(k)

    r = k.post(
        "/api/buchung",
        json={
            "zeilen": [
                {"konto": "1890", "soll_haben": "H", "betrag": umsatz["vorschlag"]["betrag"]},
                {"konto": "1200", "soll_haben": "S", "betrag": umsatz["vorschlag"]["betrag"]},
            ],
            "datum": umsatz["buchungstag"],
            "buchungstext": "Privateinlage — Max Muster",
            "bank_umsatz_id": umsatz["id"],
        },
    )
    assert r.status_code == 201, r.text
    assert _positionen(r.json()["buchung_id"]) == [
        ("1890", "H", Decimal("600.00")),
        ("1200", "S", Decimal("600.00")),
    ]
    assert _gewinn(k) == vorher, "Eine Einlage ist kein Ertrag"
    # Der Umsatz ist erledigt und nicht mehr offen.
    assert k.get("/api/bank/umsaetze").json()["stand"]["gebucht"] == 1


def test_privatentnahme_ist_keine_betriebsausgabe(angemeldet):
    k = angemeldet
    umsatz = _einlesen(k)["AUSGABE"]
    vorher = _gewinn(k)

    r = k.post(
        "/api/buchung",
        json={
            "zeilen": [
                {"konto": "1800", "soll_haben": "S", "betrag": umsatz["vorschlag"]["betrag"]},
                {"konto": "1200", "soll_haben": "H", "betrag": umsatz["vorschlag"]["betrag"]},
            ],
            "datum": umsatz["buchungstag"],
            "buchungstext": "Privatentnahme — Supermarkt",
            "bank_umsatz_id": umsatz["id"],
        },
    )
    assert r.status_code == 201, r.text
    assert _gewinn(k) == vorher, "Privates ist keine Betriebsausgabe"


def test_privat_bezahlte_ausgabe_zaehlt_im_gewinn_und_nicht_als_einnahme(angemeldet):
    """Büromaterial mit der privaten Karte: Aufwand an Privateinlage."""
    k = angemeldet
    vorher = _gewinn(k)
    r = k.post(
        "/api/buchung",
        json={
            "zeilen": [
                {"konto": "4930", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
                {"konto": "1890", "soll_haben": "H", "betrag": "119,00"},
            ],
            "datum": "2026-10-10",
            "buchungstext": "Toner, privat mit Kreditkarte bezahlt",
        },
    )
    assert r.status_code == 201, r.text
    assert _positionen(r.json()["buchung_id"]) == [
        ("4930", "S", Decimal("100.00")),
        ("1576", "S", Decimal("19.00")),
        ("1890", "H", Decimal("119.00")),
    ]
    # Die Ausgabe mindert den Gewinn: 100 netto plus 19 gezahlte Vorsteuer, die in
    # der EÜR eine eigene Betriebsausgabe ist. Die Einlage ist kein Ertrag und
    # gleicht nichts aus.
    assert _gewinn(k) == vorher - Decimal("119.00")


def test_zahlungsweg_privat_bezahlt_steht_in_der_auswahl(angemeldet):
    stamm = angemeldet.get("/api/kategorien", params={"jahr": 2026}).json()
    wege = {z["schluessel"]: z for z in stamm["zahlungswege"]}
    assert wege["privat_bezahlt"]["konto_nr"] == "1890"
    assert wege["privat_bezahlt"]["verifiziert"] is False

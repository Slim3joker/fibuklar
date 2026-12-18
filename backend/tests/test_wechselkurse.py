"""Tests des Währungsrechners (Migration 0040).

Die Beispieldateien unter `beispiele/` sind unverändert aus den Quellen
abgerufen (14.10.2026): die Monatsübersicht 2026 aus dem Datenportal des BMF
und die USD-Referenzkurse der EZB vom 1. bis 14.09.2026. Das Netz wird im Test
nie gefragt.

Geprüft wird:
- die BMF-Datei wird mit Kurs und BMF-Schreiben je Monat gelesen;
- Euro = Fremdbetrag / Kurs, kaufmännisch auf Cent;
- am Wochenende gilt der letzte festgestellte Kurs, mit seinem Datum;
- ein abgerufener Kurs wird nicht noch einmal abgerufen;
- fehlt ein Kurs oder die Quelle, kommt ein Satz und kein Absturz.
"""
from __future__ import annotations

import os
import urllib.error
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.services import wechselkurse as wk  # noqa: E402
from test_api_einkommensteuer import angemeldet, klient  # noqa: E402,F401 — Fixtures

BEISPIELE = Path(__file__).parent / "beispiele"
BMF_CSV = (BEISPIELE / "bmf-uu-kurse-2026.csv").read_bytes()
EZB_CSV = (BEISPIELE / "ezb-usd-2026-09.csv").read_bytes()
PORTAL = (
    '<a href="/Datenportal/Daten/offene-daten/steuern-zoelle/umsatzsteuer-umrechnungskurse/'
    'datensaetze/uu-kurse-2026-csv.csv?__blob=publicationFile&amp;v=12">CSV</a>'
).encode()


class Netz:
    """Steht für EZB und BMF. Zählt, was gefragt wurde."""

    def __init__(self, ausfall: bool = False):
        self.anfragen: list[str] = []
        self.ausfall = ausfall

    def __call__(self, url: str) -> bytes:
        self.anfragen.append(url)
        if self.ausfall:
            raise urllib.error.URLError("kein Netz")
        if "data-api.ecb.europa.eu" in url:
            return EZB_CSV
        if url == wk.BMF_PORTAL:
            return PORTAL
        if "uu-kurse-2026-csv.csv" in url:
            assert url.endswith("&v=12"), url
            return BMF_CSV
        raise AssertionError(url)


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    s = sessionmaker(bind=motor, expire_on_commit=False, future=True)()
    s.execute(text("DELETE FROM wechselkurs"))
    try:
        yield s
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def netz(monkeypatch):
    n = Netz()
    monkeypatch.setattr(wk, "_abrufen", n)
    return n


def _euro(betrag: str, kurs: str) -> str:
    return str((Decimal(betrag) / Decimal(kurs)).quantize(Decimal("0.01"), ROUND_HALF_UP))


# ---------------------------------------------------------------------------
# Die Datei des BMF
# ---------------------------------------------------------------------------
def test_bmf_datei_wird_mit_kurs_und_schreiben_je_monat_gelesen():
    kurse = wk.bmf_csv_lesen(BMF_CSV, 2026)
    usd = {k["stichtag"]: k for k in kurse if k["waehrung"] == "USD"}
    # Bis September veröffentlicht, Oktober bis Dezember leer.
    assert sorted(usd) == [date(2026, m, 1) for m in range(1, 10)]
    assert usd[date(2026, 9, 1)]["kurs"] == Decimal("1.1513")
    assert usd[date(2026, 1, 1)]["kurs"] == Decimal("1.1738")
    assert "BMF-Schreiben vom 1. Oktober 2026 - III C 3 - S 7329/00014/008/128" in (
        usd[date(2026, 9, 1)]["fundstelle"]
    )
    # Tausenderpunkt und Komma: 19.757,02 IDR
    idr = next(k for k in kurse if k["waehrung"] == "IDR" and k["stichtag"].month == 1)
    assert idr["kurs"] == Decimal("19757.02")
    # Russland steht ohne Kurse in der Liste (EZB seit 2022 ausgesetzt).
    assert not any(k["waehrung"] == "RUB" for k in kurse)


def test_kurs_ohne_leerzeichen_vor_dem_code():
    """So steht es in der Übersicht 2025 bei Korea: „1.634,39KRW“."""
    zeilen = (
        "Land;Währung;Januar[1];Februar [2];März [3];April [4];Mai [5];Juni [6];"
        "Juli [7];August [8];September [9];Oktober [10];November [11];Dezember [12]\r\n"
        "Korea, Republik;1 Euro;1.634,39KRW;;;;;;;;;;;\r\n"
    )
    kurse = wk.bmf_csv_lesen(zeilen.encode("cp1252"), 2025)
    assert [(k["waehrung"], k["kurs"]) for k in kurse] == [("KRW", Decimal("1634.39"))]


def test_link_zur_bmf_datei_traegt_die_version():
    link = wk.bmf_csv_link(PORTAL.decode(), 2026)
    assert link.endswith("uu-kurse-2026-csv.csv?__blob=publicationFile&v=12")
    assert wk.bmf_csv_link(PORTAL.decode(), 2025) is None


def test_fremde_dateiform_wird_abgelehnt():
    with pytest.raises(wk.KursFehler, match="unbekannten Aufbau"):
        wk.bmf_csv_lesen("Land;Währung;Jan\r\n".encode("cp1252"), 2026)


# ---------------------------------------------------------------------------
# Umrechnen
# ---------------------------------------------------------------------------
def test_umrechnung_mit_tageskurs_und_monatskurs(db, netz):
    e = wk.umrechnen(db, waehrung="usd", tag=date(2026, 9, 10), betrag=Decimal("1000.00"))
    assert e["ezb"]["kurs"] == "1.1616"
    assert e["ezb"]["tag"] == "2026-09-10"
    assert e["ezb"]["euro"] == _euro("1000.00", "1.1616") == "860.88"
    assert e["bmf"]["kurs"] == "1.1513"
    assert e["bmf"]["monat"] == "2026-09"
    assert e["bmf"]["euro"] == _euro("1000.00", "1.1513") == "868.58"
    assert "§" not in e["bmf"]["fundstelle"] and "BMF-Schreiben" in e["bmf"]["fundstelle"]


def test_am_wochenende_gilt_der_letzte_kurs_mit_seinem_datum(db, netz):
    # 13.09.2026 ist ein Sonntag.
    e = wk.umrechnen(db, waehrung="USD", tag=date(2026, 9, 13), betrag=Decimal("50"))
    assert e["ezb"]["tag"] == "2026-09-11"
    assert e["ezb"]["kurs"] == "1.1592"


def test_abgerufener_kurs_wird_nicht_noch_einmal_abgerufen(db, netz):
    wk.umrechnen(db, waehrung="USD", tag=date(2026, 9, 10), betrag=None)
    vorher = len(netz.anfragen)
    e = wk.umrechnen(db, waehrung="USD", tag=date(2026, 9, 10), betrag=Decimal("1"))
    assert len(netz.anfragen) == vorher
    assert e["ezb"]["euro"] == _euro("1", "1.1616")


def test_ohne_betrag_kommen_nur_die_kurse(db, netz):
    e = wk.umrechnen(db, waehrung="USD", tag=date(2026, 9, 10), betrag=None)
    assert e["ezb"]["euro"] is None and e["ezb"]["kurs"] == "1.1616"


def test_kuenftiger_tag_und_unveroeffentlichter_monat(db, netz):
    morgen = date.today() + timedelta(days=1)
    e = wk.umrechnen(db, waehrung="USD", tag=morgen, betrag=Decimal("10"))
    assert e["ezb"] is None and "künftigen Tag" in e["ezb_meldung"]
    assert e["bmf"] is None and "noch keinen Kurs" in e["bmf_meldung"]


def test_quelle_nicht_erreichbar_gibt_einen_satz(db, monkeypatch):
    monkeypatch.setattr(wk, "_abrufen", Netz(ausfall=True))
    e = wk.umrechnen(db, waehrung="USD", tag=date(2026, 9, 10), betrag=Decimal("10"))
    assert e["ezb"] is None and "nicht erreichbar" in e["ezb_meldung"]
    assert e["bmf"] is None and e["bmf_meldung"]


@pytest.mark.parametrize(
    "waehrung,meldung", [("EUR", "nicht umgerechnet"), ("US", "dreistelligen"), ("U$D", "dreistelligen")]
)
def test_unbrauchbare_waehrung(db, netz, waehrung, meldung):
    with pytest.raises(wk.KursFehler, match=meldung):
        wk.umrechnen(db, waehrung=waehrung, tag=date(2026, 9, 10), betrag=Decimal("1"))


def test_betrag_muss_positiv_sein(db, netz):
    with pytest.raises(wk.KursFehler, match="größer als null"):
        wk.umrechnen(db, waehrung="USD", tag=date(2026, 9, 10), betrag=Decimal("0"))


# ---------------------------------------------------------------------------
# Über die Schnittstelle
# ---------------------------------------------------------------------------
def test_umrechnen_ueber_die_schnittstelle(angemeldet, netz):
    a = angemeldet.get(
        "/api/waehrung/umrechnen", params={"waehrung": "USD", "datum": "2026-09-10", "betrag": "1.234,56"}
    )
    assert a.status_code == 200, a.text
    assert a.json()["ezb"]["euro"] == _euro("1234.56", "1.1616")
    assert "USD" in angemeldet.get("/api/waehrung/liste").json()

    a = angemeldet.get(
        "/api/waehrung/umrechnen", params={"waehrung": "USD", "datum": "2026-09-10", "betrag": "zwölf"}
    )
    assert a.status_code == 422 and "kein gültiger Betrag" in a.json()["detail"]
    a = angemeldet.get("/api/waehrung/umrechnen", params={"waehrung": "EUR", "datum": "2026-09-10"})
    assert a.status_code == 422 and "nicht umgerechnet" in a.json()["detail"]

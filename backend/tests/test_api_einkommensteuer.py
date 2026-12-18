"""HTTP-Tests der Einkommensteuer-Aufstellung.

Die Rechnung ist in `test_einkommensteuer.py` geprueft. Hier geht es um die
Schicht dazwischen: dass Betraege so ankommen, wie Nutzer sie tippen
(„1.234,56"), dass ein leeres Feld null ist und kein Fehler, und dass eine
unbrauchbare Eingabe als lesbarer Satz zurueckkommt und nicht als Absturz.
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
    email = f"estapi-{sec.secrets.token_hex(6)}@example.de"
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
        "/api/mandant", json={"name": "ESt-API", "rechtsform": None, "jahr": 2025}
    )
    assert antwort.status_code == 201, antwort.text
    return klient


def _ermitteln(klient, **koerper):
    return klient.post(
        "/api/einkommensteuer/ermitteln",
        json={"jahr": 2025, "gewinn_einkunftsart": "SELBSTAENDIG", **koerper},
    )


def test_aufstellung_kommt_vollstaendig_und_rechnet_mit_getippten_betraegen(angemeldet):
    a = _ermitteln(
        angemeldet,
        eingaben={
            "NICHTSELBSTAENDIG": "12.345,67",
            "VERMIETUNG": "-345.67",
            "SONDERAUSGABEN": "2000",
            "AUSSERGEWOEHNLICHE_BELASTUNGEN": "",
        },
    )
    assert a.status_code == 200, a.text
    d = a.json()
    assert d["veranlagungszeitraum"] == 2025
    assert d["gewinn_einkunftsart"] == "SELBSTAENDIG"
    # Ohne Buchungen ist der Gewinn null; die Zeile kommt trotzdem aus der
    # Buchhaltung und nimmt keine Eingabe an.
    zeilen = {z["schluessel"]: z for z in d["zeilen"]}
    assert zeilen["SELBSTAENDIG"]["aus_buchhaltung"] is True
    assert zeilen["SELBSTAENDIG"]["eingabe"] is False
    assert d["gewinn"] == "0.00"
    assert d["summe_der_einkuenfte"] == "12000.00"
    assert d["gesamtbetrag_der_einkuenfte"] == "12000.00"
    assert d["einkommen"] == "10000.00"
    assert d["zu_versteuerndes_einkommen"] == "10000.00"
    assert zeilen["ZU_VERSTEUERNDES_EINKOMMEN"]["fundstelle"] == "§ 2 Abs. 5 EStG"
    assert len(d["zeilen"]) == 7 + 16
    assert "R 2 Abs. 1 EStR" in d["quelle"]
    assert d["hinweise"]


def test_tarifliche_steuer_kommt_mit_rechenweg_und_fundstelle(angemeldet):
    a = _ermitteln(angemeldet, eingaben={"NICHTSELBSTAENDIG": "66.120,50"})
    assert a.status_code == 200, a.text
    s = a.json()["steuer"]
    # 16.868 € bei 66.120 € zvE im Jahr 2025 — Steuerrechner des BMF.
    assert s["betrag"] == "16868"
    assert s["zve_abgerundet"] == "66120"
    assert s["zone"] == 3
    assert s["grundfreibetrag"] == "12096"
    assert s["durchschnittssatz"] == "25.51"
    assert s["rechenweg"][-1] == "Auf volle Euro abgerundet: 16.868 €"
    assert s["verifiziert"] is True
    assert "§ 32a Abs. 1 EStG" in s["rechtsgrundlage"]

    # Unter dem Grundfreibetrag: null Euro, aber eine Aussage — kein `null`.
    a = _ermitteln(angemeldet, eingaben={"NICHTSELBSTAENDIG": "9000"})
    assert a.json()["steuer"]["betrag"] == "0"
    assert a.json()["steuer"]["zone"] == 1


def test_zusammenveranlagung_rechnet_splitting_und_zuschlag(angemeldet):
    """150.000 € gemeinsam im Jahr 2025 — Steuerrechner des BMF: 41.176 €
    Einkommensteuer, 151,84 € Solidaritätszuschlag."""
    a = _ermitteln(
        angemeldet, veranlagung="ZUSAMMEN", eingaben={"NICHTSELBSTAENDIG": "150000"}
    )
    assert a.status_code == 200, a.text
    d = a.json()
    assert d["veranlagung"] == "ZUSAMMEN"
    assert d["steuer"]["betrag"] == "41176"
    assert d["steuer"]["splitting"] is True
    assert d["solz"]["betrag"] == "151.84"
    assert d["solz"]["freigrenze"] == "39900"
    assert d["solz"]["verifiziert"] is True
    assert "SolzG" in d["solz"]["rechtsgrundlage"]

    # Ohne Angabe gilt die Einzelveranlagung: derselbe Betrag kostet mehr.
    einzel = _ermitteln(angemeldet, eingaben={"NICHTSELBSTAENDIG": "150000"}).json()
    assert einzel["veranlagung"] == "EINZEL"
    assert einzel["steuer"]["splitting"] is False
    assert int(einzel["steuer"]["betrag"]) > 41176
    assert einzel["solz"]["freigrenze"] == "19950"

    a = _ermitteln(angemeldet, veranlagung="GETRENNT")
    assert a.status_code == 422
    assert "§ 26 EStG" in a.json()["detail"]


def test_einkunftsart_wird_verlangt_und_nicht_geraten(angemeldet):
    a = angemeldet.post("/api/einkommensteuer/ermitteln", json={"jahr": 2025})
    assert a.status_code == 422
    a = _ermitteln(angemeldet, gewinn_einkunftsart="KAPITAL")
    assert a.status_code == 422
    assert "§ 2 Abs. 2" in a.json()["detail"]


def test_unbrauchbare_eingaben_kommen_als_lesbarer_fehler(angemeldet):
    a = _ermitteln(angemeldet, eingaben={"SONDERAUSGABEN": "viel"})
    assert a.status_code == 422
    assert "kein gültiger Betrag" in a.json()["detail"]

    a = _ermitteln(angemeldet, eingaben={"SONDERAUSGABEN": "-10"})
    assert a.status_code == 422
    assert "ohne Vorzeichen" in a.json()["detail"]

    a = _ermitteln(angemeldet, eingaben={"SELBSTAENDIG": "10"})
    assert a.status_code == 422
    assert "Buchhaltung" in a.json()["detail"]

    a = _ermitteln(angemeldet, eingaben={"SONDERAUSGABEN": "NaN"})
    assert a.status_code == 422


def test_jahr_ohne_wirtschaftsjahr_wird_nicht_als_null_ausgegeben(angemeldet):
    a = _ermitteln(angemeldet, jahr=2019)
    assert a.status_code == 422
    assert "kein Wirtschaftsjahr" in a.json()["detail"]


def test_ohne_anmeldung_keine_aufstellung(klient):
    a = _ermitteln(klient)
    assert a.status_code == 401


# ---------------------------------------------------------------------------
# Die private Belegsammlung
# ---------------------------------------------------------------------------
def test_sammlung_zuordnen_ansehen_und_zuruecknehmen(angemeldet):
    ziele = angemeldet.get("/api/einkommensteuer/ziele")
    assert ziele.status_code == 200, ziele.text
    assert "WERBUNGSKOSTEN_NICHTSELBSTAENDIG" in {z["schluessel"] for z in ziele.json()}

    a = angemeldet.post(
        "/api/einkommensteuer/posten",
        json={
            "jahr": 2025,
            "ziel": "WERBUNGSKOSTEN_NICHTSELBSTAENDIG",
            "bezeichnung": "Fachbuch Ausbildung",
            "betrag": "34,90",
        },
    )
    assert a.status_code == 201, a.text
    posten_id = a.json()["id"]
    angemeldet.post(
        "/api/einkommensteuer/posten",
        json={"jahr": 2025, "ziel": "SONDERAUSGABEN", "bezeichnung": "Spende", "betrag": "1.050,00"},
    )

    liste = angemeldet.get("/api/einkommensteuer/posten", params={"jahr": 2025}).json()
    summen = {s["ziel"]: s for s in liste["sammlung"]}
    assert summen["WERBUNGSKOSTEN_NICHTSELBSTAENDIG"]["summe"] == "34.90"
    assert summen["SONDERAUSGABEN"]["summe"] == "1050.00"
    assert [p["bezeichnung"] for p in liste["posten"]] == ["Fachbuch Ausbildung", "Spende"]

    # Die Aufstellung trägt die Sammlung mit — neben den Zeilen, nicht in ihnen:
    # Gezahlte Beträge sind keine abziehbaren.
    d = _ermitteln(angemeldet).json()
    assert {s["ziel"]: s["summe"] for s in d["sammlung"]}["SONDERAUSGABEN"] == "1050.00"
    assert len(d["posten"]) == 2
    assert d["zu_versteuerndes_einkommen"] == "0.00"

    z = angemeldet.post(f"/api/einkommensteuer/posten/{posten_id}/zuruecknehmen")
    assert z.status_code == 200, z.text
    liste = angemeldet.get("/api/einkommensteuer/posten", params={"jahr": 2025}).json()
    assert [p["bezeichnung"] for p in liste["posten"]] == ["Spende"]
    z = angemeldet.post(f"/api/einkommensteuer/posten/{posten_id}/zuruecknehmen")
    assert z.status_code == 422


def test_sammlung_lehnt_unbrauchbares_lesbar_ab(angemeldet):
    def anlegen(**kw):
        koerper = {
            "jahr": 2025,
            "ziel": "SONDERAUSGABEN",
            "bezeichnung": "Spende",
            "betrag": "10",
        }
        koerper.update(kw)
        return angemeldet.post("/api/einkommensteuer/posten", json=koerper)

    assert "Ziel gibt es" in anlegen(ziel="GIBT_ES_NICHT").json()["detail"]
    assert "größer als null" in anlegen(betrag="0").json()["detail"]
    assert "kein gültiger Betrag" in anlegen(betrag="viel").json()["detail"]
    assert (
        "gibt es nicht"
        in anlegen(beleg_id="00000000-0000-0000-0000-000000000001").json()["detail"]
    )


def test_sammlung_ohne_anmeldung_nicht_erreichbar(klient):
    assert klient.get("/api/einkommensteuer/posten", params={"jahr": 2025}).status_code == 401
    assert klient.get("/api/einkommensteuer/ziele").status_code == 401


def test_nachweis_ueber_die_schnittstelle(angemeldet):
    """Ein Nachweis braucht einen Beleg; ohne gültigen Beleg kommt ein
    lesbarer Fehler, und die Sammlung liefert die Liste der Nachweise ohne
    Ausgabe mit."""
    a = angemeldet.post(
        "/api/einkommensteuer/nachweis",
        json={
            "jahr": 2025,
            "ziel": "AUSSERGEWOEHNLICHE_BELASTUNGEN",
            "bezeichnung": "Rezept",
            "beleg_id": "00000000-0000-0000-0000-000000000001",
        },
    )
    assert a.status_code == 422
    assert "gibt es nicht" in a.json()["detail"]
    liste = angemeldet.get("/api/einkommensteuer/posten", params={"jahr": 2025}).json()
    assert liste["nachweise_ohne_posten"] == []
    z = angemeldet.post(
        "/api/einkommensteuer/nachweis/00000000-0000-0000-0000-000000000001/zuruecknehmen"
    )
    assert z.status_code == 422


def test_arbeitslohn_ueber_die_schnittstelle(angemeldet):
    """Getippt wie in der Maske („9.000,00"), gerechnet mit dem
    Arbeitnehmer-Pauschbetrag aus `est_an_pauschbetrag`."""
    a = _ermitteln(
        angemeldet,
        arbeitslohn=[{"einnahmen": "9.000,00", "werbungskosten": "34,90", "gewerkschaft": ""}],
    )
    assert a.status_code == 200, a.text
    d = a.json()
    z = next(z for z in d["zeilen"] if z["schluessel"] == "NICHTSELBSTAENDIG")
    assert (z["betrag"], z["gerechnet"], z["eingabe"]) == ("7770.00", True, False)
    assert d["arbeitslohn"][0]["grundlage"] == "PAUSCHBETRAG"
    assert d["an_pauschbetrag"]["betrag"] == 1230

    a = _ermitteln(
        angemeldet,
        arbeitslohn=[{"einnahmen": "1,00"}, {"einnahmen": "1,00"}],
    )
    assert a.status_code == 422 and "bis zu zwei Personen" in a.json()["detail"]

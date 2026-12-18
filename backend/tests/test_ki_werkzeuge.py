"""Tests der KI-Werkzeuge (Slice 1: lesen und vorschlagen, nie buchen).

Was hier vor allem gesichert wird, ist die Leitplanke: Ein unbekanntes Konto
ist ein Fehler, kein Naeherungswert; ein ungeprueftes Konto kommt als
Vorbehalt zurueck; und es gibt KEIN Werkzeug, das bucht.
"""
from __future__ import annotations

import asyncio
import os
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.ki import werkzeuge  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402

BEWIRTUNG = [
    {"konto": "4650", "soll_haben": "S", "betrag": "83,30", "steuerschluessel": "9"},
    {"konto": "4654", "soll_haben": "S", "betrag": "35,70", "steuerschluessel": "9"},
    {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
]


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
def mandant(db):
    email = f"ki-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "KI-Test", None, 2026)
    db.commit()
    return mandant_id


# ---------------------------------------------------------------------------
# Mandant
# ---------------------------------------------------------------------------
def test_mandant_aus_der_umgebung(db, mandant, monkeypatch):
    monkeypatch.setenv(werkzeuge.MANDANT_UMGEBUNG, str(mandant))
    assert werkzeuge.mandant_bestimmen(db) == mandant


def test_unbekannter_mandant_in_der_umgebung_wird_abgewiesen(db, mandant, monkeypatch):
    monkeypatch.setenv(werkzeuge.MANDANT_UMGEBUNG, "00000000-0000-0000-0000-000000000000")
    with pytest.raises(werkzeuge.KIFehler, match="den es nicht gibt"):
        werkzeuge.mandant_bestimmen(db)


def test_bei_mehreren_mandanten_wird_nicht_geraten(db, mandant, monkeypatch):
    """Die Testdatenbank hat viele Mandanten. Ohne Vorgabe: Fehler mit Auswahl."""
    monkeypatch.delenv(werkzeuge.MANDANT_UMGEBUNG, raising=False)
    if len(werkzeuge.mandanten(db)) < 2:
        pytest.skip("nur ein Mandant in der Testdatenbank")
    with pytest.raises(werkzeuge.KIFehler, match="nicht gesetzt"):
        werkzeuge.mandant_bestimmen(db)


# ---------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------
def test_konten_suchen_nach_nummer_und_text(db):
    nach_nummer = werkzeuge.konten_suchen(db, "4650")
    assert nach_nummer and nach_nummer[0]["konto"] == "4650"
    nach_text = werkzeuge.konten_suchen(db, "bewirtung")
    assert any(k["konto"] == "4650" for k in nach_text)
    assert {"konto", "bezeichnung", "art", "verifiziert"} <= set(nach_text[0])


def test_konten_suchen_verlangt_zwei_zeichen(db):
    with pytest.raises(werkzeuge.KIFehler):
        werkzeuge.konten_suchen(db, "4")


def test_offene_belege_ohne_belege_ist_leer(db, mandant):
    assert werkzeuge.offene_belege(db, mandant) == []


def test_kategorien_liefern_die_uebersicht(db, mandant):
    k = werkzeuge.kategorien(db, mandant, 2026)
    assert k["veranlagungszeitraum"] == 2026


def test_eur_stand_ist_als_vorschau_gekennzeichnet(db, mandant):
    """Mit Formularjahrgang: die Vorschau samt Vorbehalt. Ohne (die Seeds
    tragen 2025, das Wirtschaftsjahr ist 2026): eine verstaendliche Meldung,
    keine erfundenen Zeilen."""
    try:
        e = werkzeuge.eur_stand(db, mandant, 2026)
    except werkzeuge.KIFehler as fehler:
        assert "Formular" in str(fehler)
        return
    assert e["veranlagungszeitraum"] == 2026
    assert "gewinn" in e and "verifiziert" in e and "hinweise" in e


# ---------------------------------------------------------------------------
# Vorschlagen — die Leitplanken
# ---------------------------------------------------------------------------
def test_bewirtung_geht_auf_und_ist_nicht_gebucht(db, mandant):
    v = werkzeuge.buchung_vorschlagen(
        db, mandant, datum="15.03.2026", zeilen=BEWIRTUNG, buchungstext="Bewirtung"
    )
    assert v["vorschlag_id"]
    assert v["gebucht"] is False
    assert v["ausgeglichen"] is True
    assert Decimal(v["differenz"]) == 0
    assert "keine Buchung" in v["hinweis"]
    # Das Beispiel aus SPEC § 7: vier Positionen (4650, 4654, 1576, 1200).
    assert len(v["positionen"]) == 4
    # Es wurde nichts geschrieben.
    anzahl = db.execute(
        text("SELECT count(*) FROM buchung WHERE mandant_id = :m"), {"m": mandant}
    ).scalar_one()
    assert anzahl == 0


def test_unbekanntes_konto_wird_abgewiesen_nicht_ersetzt(db, mandant):
    zeilen = [
        {"konto": "9999", "soll_haben": "S", "betrag": "10,00"},
        {"konto": "1200", "soll_haben": "H", "betrag": "10,00"},
    ]
    with pytest.raises(werkzeuge.KIFehler, match="9999") as info:
        werkzeuge.buchung_vorschlagen(
            db, mandant, datum="2026-03-15", zeilen=zeilen, ablegen=False
        )
    assert "Kein Konto raten" in str(info.value)


def test_unbekannter_steuerschluessel_wird_abgewiesen(db, mandant):
    zeilen = [
        {"konto": "4650", "soll_haben": "S", "betrag": "10,00", "steuerschluessel": "ZZ"},
        {"konto": "1200", "soll_haben": "H", "betrag": "10,00"},
    ]
    with pytest.raises(werkzeuge.KIFehler):
        werkzeuge.buchung_vorschlagen(
            db, mandant, datum="2026-03-15", zeilen=zeilen, ablegen=False
        )


def test_ungeprueftes_konto_kommt_als_vorbehalt(db, mandant):
    """Was im Stamm verifiziert=false traegt, wird gesagt, nicht verschwiegen."""
    ungeprueft = db.execute(
        text(
            "SELECT nummer FROM konto WHERE mandant_id IS NULL AND NOT verifiziert"
            " AND art = 'AUFWAND' ORDER BY nummer LIMIT 1"
        )
    ).scalar()
    if not ungeprueft:
        pytest.skip("kein ungeprueftes Aufwandskonto im Stamm")
    zeilen = [
        {"konto": ungeprueft, "soll_haben": "S", "betrag": "10,00"},
        {"konto": "1200", "soll_haben": "H", "betrag": "10,00"},
    ]
    v = werkzeuge.buchung_vorschlagen(
        db, mandant, datum="2026-03-15", zeilen=zeilen, ablegen=False
    )
    assert v["vorschlag_id"] is None
    assert any(ungeprueft in s and "nicht gegen DATEV" in s for s in v["vorbehalte"])


def test_nicht_aufgehender_satz_wird_gezeigt_nicht_verworfen(db, mandant):
    zeilen = [
        {"konto": "4650", "soll_haben": "S", "betrag": "10,00"},
        {"konto": "1200", "soll_haben": "H", "betrag": "12,00"},
    ]
    v = werkzeuge.buchung_vorschlagen(
        db, mandant, datum="2026-03-15", zeilen=zeilen, buchungstext="schief"
    )
    assert v["ausgeglichen"] is False
    assert Decimal(v["differenz"]) == Decimal("-2.00")


@pytest.mark.parametrize("falsch", ["", "abc", "-5", "0", "1.2.3"])
def test_unbrauchbare_betraege(db, mandant, falsch):
    zeilen = [
        {"konto": "4650", "soll_haben": "S", "betrag": falsch},
        {"konto": "1200", "soll_haben": "H", "betrag": "10,00"},
    ]
    with pytest.raises(werkzeuge.KIFehler):
        werkzeuge.buchung_vorschlagen(
            db, mandant, datum="2026-03-15", zeilen=zeilen, ablegen=False
        )


def test_betrag_nimmt_beide_schreibweisen():
    assert werkzeuge._betrag("1.234,56") == Decimal("1234.56")
    assert werkzeuge._betrag("1234.56") == Decimal("1234.56")
    assert werkzeuge._betrag(0.1) == Decimal("0.10")


def test_falsches_datum(db, mandant):
    with pytest.raises(werkzeuge.KIFehler, match="kein Datum"):
        werkzeuge.buchung_vorschlagen(
            db, mandant, datum="März 2026", zeilen=BEWIRTUNG, buchungstext="x"
        )


def test_ohne_buchungstext_wird_nicht_abgelegt(db, mandant):
    with pytest.raises(werkzeuge.KIFehler, match="buchungstext"):
        werkzeuge.buchung_vorschlagen(db, mandant, datum="2026-03-15", zeilen=BEWIRTUNG)


# ---------------------------------------------------------------------------
# Der Server selbst: genau diese Werkzeuge, keines bucht
# ---------------------------------------------------------------------------
def test_server_bietet_nur_lese_und_vorschlagswerkzeuge():
    pytest.importorskip("mcp")
    import mcp_server

    namen = {w.name for w in asyncio.run(mcp_server.server.list_tools())}
    assert namen == {
        "mandanten",
        "kategorien",
        "konten_suchen",
        "offene_belege",
        "eur_stand",
        "vorschlaege_offen",
        "buchung_vorschlagen",
    }
    assert not any("buchen" == n or n.startswith("buchung_anlegen") for n in namen)

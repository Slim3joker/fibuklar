"""Tests der Nachweise zur Einkommensteuer (Migration 0039).

Für Krankheitskosten verlangt § 64 Abs. 1 EStDV einen Nachweis — bei Arznei-,
Heil- und Hilfsmitteln die Verordnung eines Arztes oder Heilpraktikers. Das
Rezept hat keinen Betrag, gehört aber zur Apothekenquittung. Geprüft wird:

- ein Nachweis hängt an einer Ausgabe oder steht für sich im Jahr;
- er hängt nur an einer Ausgabe desselben Jahres und derselben Art;
- ein Beleg ist entweder Ausgabe oder Nachweis, nie beides, und nie gebucht;
- der Belegeingang führt ihn als erledigt, zurückgenommen wieder als offen;
- fällt die Ausgabe weg, geht der Nachweis nicht verloren.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url
from speicherarchiv import archiv  # noqa: F401 — Fixture

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import beleg_vorschlag as bv  # noqa: E402
from app.services import belege as bd  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import dashboard as dash  # noqa: E402
from app.services import est_posten as ep  # noqa: E402

PDF = b"%PDF-1.4\n% Testdatei fuer die Nachweise\ntrailer<<>>\n%%EOF\n"
AGB = "AUSSERGEWOEHNLICHE_BELASTUNGEN"

pytestmark = pytest.mark.usefixtures("archiv")


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    s = sessionmaker(bind=motor, expire_on_commit=False, future=True)()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
        motor.dispose()


def _mandant(db, name="Nachweis-Test"):
    email = f"estnachweis-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, name, None, 2026)
    db.commit()
    return benutzer_id, mandant_id


@pytest.fixture()
def mandant(db):
    return _mandant(db)


def _beleg(db, mandant, name="beleg.pdf"):
    benutzer_id, mandant_id = mandant
    inhalt = PDF.replace(b"Testdatei", sec.secrets.token_hex(8).encode())
    info = bd.hochladen(
        db, mandant_id=mandant_id, inhalt=inhalt, dateiname=name, erfasst_von=benutzer_id
    )
    db.commit()
    return info.id


def _quittung(db, mandant, betrag="23.40", jahr=2026, ziel=AGB):
    benutzer_id, mandant_id = mandant
    p = ep.zuordnen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=jahr, ziel=ziel,
        bezeichnung="Apothekenquittung", betrag=Decimal(betrag),
        beleg_id=_beleg(db, mandant, "quittung.pdf"),
    )
    db.commit()
    return p["id"]


def _nachweis(db, mandant, beleg_id=None, **kw):
    benutzer_id, mandant_id = mandant
    werte = dict(jahr=2026, ziel=AGB, bezeichnung="Rezept Dr. Muster")
    werte.update(kw)
    n = ep.nachweis_anlegen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        beleg_id=beleg_id or _beleg(db, mandant, "rezept.pdf"), **werte,
    )
    db.commit()
    return n["id"]


def _eintrag(db, mandant_id, beleg_id):
    return next(
        e for e in bv.liste(db, mandant_id, mit_verworfenen=True) if e["id"] == str(beleg_id)
    )


# ---------------------------------------------------------------------------
# An der Ausgabe und für sich
# ---------------------------------------------------------------------------
def test_rezept_haengt_an_der_apothekenquittung(db, mandant):
    _, mandant_id = mandant
    posten_id = _quittung(db, mandant)
    nachweis_id = _nachweis(db, mandant, posten_id=posten_id)

    posten = ep.liste(db, mandant_id, 2026)
    assert [n["id"] for n in posten[0]["nachweise"]] == [nachweis_id]
    assert posten[0]["nachweise"][0]["bezeichnung"] == "Rezept Dr. Muster"
    assert ep.nachweise_ohne_posten(db, mandant_id, 2026) == []
    # Ein Nachweis hat keinen Betrag — die Summe bleibt die der Quittung.
    summen = {s["ziel"]: s for s in ep.summen(db, mandant_id, 2026)}
    assert (summen[AGB]["summe"], summen[AGB]["anzahl"]) == ("23.40", 1)


def test_nachweis_ohne_ausgabe_steht_fuer_sich(db, mandant):
    _, mandant_id = mandant
    nachweis_id = _nachweis(db, mandant)
    ohne = ep.nachweise_ohne_posten(db, mandant_id, 2026)
    assert [n["id"] for n in ohne] == [nachweis_id]
    assert ohne[0]["ziel"] == AGB


def test_nachweis_nur_an_ausgabe_desselben_jahres_und_derselben_art(db, mandant):
    posten_2025 = _quittung(db, mandant, jahr=2025)
    with pytest.raises(ep.PostenFehler, match="anderen Jahr oder einer anderen Art"):
        _nachweis(db, mandant, posten_id=posten_2025)
    posten_sonder = _quittung(db, mandant, ziel="SONDERAUSGABEN")
    with pytest.raises(ep.PostenFehler, match="anderen Jahr oder einer anderen Art"):
        _nachweis(db, mandant, posten_id=posten_sonder)


def test_faellt_die_ausgabe_weg_bleibt_der_nachweis(db, mandant):
    benutzer_id, mandant_id = mandant
    posten_id = _quittung(db, mandant)
    nachweis_id = _nachweis(db, mandant, posten_id=posten_id)
    ep.zuruecknehmen(db, mandant_id=mandant_id, posten_id=posten_id, benutzer_id=benutzer_id)
    db.commit()
    assert [n["id"] for n in ep.nachweise_ohne_posten(db, mandant_id, 2026)] == [nachweis_id]
    # Eine zurückgenommene Ausgabe nimmt keinen neuen Nachweis mehr an.
    with pytest.raises(ep.PostenFehler, match="zurückgenommen"):
        _nachweis(db, mandant, posten_id=posten_id)


# ---------------------------------------------------------------------------
# Entweder Ausgabe oder Nachweis, und nie gebucht
# ---------------------------------------------------------------------------
def test_ein_beleg_ist_ausgabe_oder_nachweis_nie_beides(db, mandant):
    benutzer_id, mandant_id = mandant
    rezept = _beleg(db, mandant, "rezept.pdf")
    _nachweis(db, mandant, beleg_id=rezept)
    with pytest.raises(ep.PostenFehler, match="schon als Nachweis"):
        ep.zuordnen(
            db, mandant_id=mandant_id, jahr=2026, ziel=AGB, bezeichnung="x",
            betrag=Decimal("1.00"), beleg_id=rezept,
        )
    with pytest.raises(ep.PostenFehler, match="schon als Nachweis"):
        _nachweis(db, mandant, beleg_id=rezept)

    quittung = _beleg(db, mandant, "quittung.pdf")
    ep.zuordnen(
        db, mandant_id=mandant_id, jahr=2026, ziel=AGB, bezeichnung="Quittung",
        betrag=Decimal("5.00"), beleg_id=quittung,
    )
    db.commit()
    with pytest.raises(ep.PostenFehler, match="schon als Ausgabe"):
        _nachweis(db, mandant, beleg_id=quittung)


def test_gebuchter_beleg_wird_kein_nachweis(db, mandant):
    benutzer_id, mandant_id = mandant
    beleg_id = _beleg(db, mandant)
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, soll_konto="4930",
        haben_konto="1200", brutto=Decimal("10.00"), steuerschluessel="0",
        datum=date(2026, 6, 15), buchungstext="gebucht", beleg_id=beleg_id,
    )
    db.commit()
    with pytest.raises(ep.PostenFehler, match="bereits gebucht"):
        _nachweis(db, mandant, beleg_id=beleg_id)


# ---------------------------------------------------------------------------
# Belegeingang und Startseite
# ---------------------------------------------------------------------------
def test_nachweis_ist_im_eingang_erledigt_und_zurueckgenommen_wieder_offen(db, mandant):
    benutzer_id, mandant_id = mandant
    rezept = _beleg(db, mandant, "rezept.pdf")
    offen_vorher = dash.uebersicht(db, mandant_id=mandant_id)["bereiche"]["belege_offen"]

    nachweis_id = _nachweis(db, mandant, beleg_id=rezept)
    e = _eintrag(db, mandant_id, rezept)
    assert e["einkommensteuer"] == [
        {
            "art": "NACHWEIS",
            "id": nachweis_id,
            "ziel": AGB,
            "jahr": 2026,
            "betrag": None,
            "bezeichnung": "Rezept Dr. Muster",
        }
    ]
    assert (
        dash.uebersicht(db, mandant_id=mandant_id)["bereiche"]["belege_offen"]
        == offen_vorher - 1
    )

    ep.nachweis_zuruecknehmen(
        db, mandant_id=mandant_id, nachweis_id=nachweis_id, benutzer_id=benutzer_id
    )
    db.commit()
    assert _eintrag(db, mandant_id, rezept)["einkommensteuer"] == []
    assert (
        dash.uebersicht(db, mandant_id=mandant_id)["bereiche"]["belege_offen"]
        == offen_vorher
    )
    with pytest.raises(ep.PostenFehler, match="schon zurückgenommen"):
        ep.nachweis_zuruecknehmen(db, mandant_id=mandant_id, nachweis_id=nachweis_id)


def test_fremder_mandant_kann_keinen_nachweis_anhaengen(db, mandant):
    _, mandant_id = mandant
    fremd = _mandant(db, "Fremd")
    posten_id = _quittung(db, mandant)
    # Fremder Beleg
    with pytest.raises(ep.PostenFehler, match="gibt es nicht"):
        _nachweis(db, fremd, beleg_id=_beleg(db, mandant, "x.pdf"))
    # Eigener Beleg, aber fremde Ausgabe
    with pytest.raises(ep.PostenFehler, match="gibt es nicht"):
        _nachweis(db, fremd, posten_id=posten_id)
    nachweis_id = _nachweis(db, mandant)
    with pytest.raises(ep.PostenFehler):
        ep.nachweis_zuruecknehmen(db, mandant_id=fremd[1], nachweis_id=nachweis_id)
    assert ep.nachweise_ohne_posten(db, fremd[1], 2026) == []


@pytest.mark.parametrize(
    "kw,meldung",
    [({"ziel": "GIBT_ES_NICHT"}, "Ziel gibt es"), ({"bezeichnung": "  "}, "kurz angeben"),
     ({"jahr": 1999}, "Jahr")],
)
def test_unbrauchbare_nachweise_werden_abgelehnt(db, mandant, kw, meldung):
    with pytest.raises(ep.PostenFehler, match=meldung):
        _nachweis(db, mandant, **kw)


# ---------------------------------------------------------------------------
# Aus „Aussortiert“ zuordnen
# ---------------------------------------------------------------------------
def test_aussortiertes_rezept_wird_nachweis_und_verlaesst_aussortiert(db, mandant):
    """Rezepte, die mit Grund „Rezept“ aussortiert wurden, sollen sich von dort
    an die Quittung hängen lassen."""
    benutzer_id, mandant_id = mandant
    posten_id = _quittung(db, mandant)
    rezept = _beleg(db, mandant, "rezept.pdf")
    bd.verwerfen(db, mandant_id=mandant_id, beleg_id=rezept, grund="Rezept", benutzer_id=benutzer_id)
    db.commit()
    assert _eintrag(db, mandant_id, rezept)["verworfen_grund"] == "Rezept"

    nachweis_id = _nachweis(db, mandant, beleg_id=rezept, posten_id=posten_id)

    e = _eintrag(db, mandant_id, rezept)
    assert e["verworfen_grund"] is None
    assert [n["id"] for n in e["einkommensteuer"]] == [nachweis_id]
    aktionen = [
        z[0]
        for z in db.execute(
            text(
                "SELECT aktion FROM audit_log WHERE objekt_id = :b ORDER BY id"
            ),
            {"b": rezept},
        )
    ]
    assert aktionen[-1] == "BELEG_ZURUECKGEHOLT"


def test_aussortierter_beleg_wird_ausgabe_und_verlaesst_aussortiert(db, mandant):
    benutzer_id, mandant_id = mandant
    quittung = _beleg(db, mandant, "quittung.pdf")
    bd.verwerfen(db, mandant_id=mandant_id, beleg_id=quittung, grund="privat", benutzer_id=benutzer_id)
    ep.zuordnen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026, ziel=AGB,
        bezeichnung="Apotheke", betrag=Decimal("9.80"), beleg_id=quittung,
    )
    db.commit()
    assert _eintrag(db, mandant_id, quittung)["verworfen_grund"] is None

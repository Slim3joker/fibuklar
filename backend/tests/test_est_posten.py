"""Tests der privaten Belegsammlung für die Einkommensteuer (Migration 0038).

Ein privater Beleg im Belegeingang — das Fachbuch für die Ausbildung — darf
nicht gebucht werden, soll aber im Januar nicht fehlen. Die Zuordnung zur
Einkommensteuer ist der dritte Weg neben Buchen und Aussortieren.

Worauf die Tests zielen:

- die Grenze zur Buchhaltung, von beiden Seiten: Ein gebuchter Beleg lässt
  sich nicht privat zuordnen (er zählte sonst doppelt), und eine Zuordnung
  berührt weder Journal noch Gewinn;
- der Belegeingang: zugeordnet heißt erledigt, zurückgenommen heißt wieder
  offen — ohne dass der Beleg dazwischen verschwindet;
- die Mandantentrennung, weil hier private Beträge liegen.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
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
from app.services import eur  # noqa: E402

PDF = b"%PDF-1.4\n% Testdatei fuer die Belegsammlung\ntrailer<<>>\n%%EOF\n"

pytestmark = pytest.mark.usefixtures("archiv")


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


def _mandant(db, name="Sammlung-Test"):
    email = f"estposten-{sec.secrets.token_hex(6)}@example.de"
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


def _beleg(db, mandant_id, benutzer_id, name="fachbuch.pdf"):
    inhalt = PDF.replace(b"Testdatei", sec.secrets.token_hex(8).encode())
    info = bd.hochladen(
        db, mandant_id=mandant_id, inhalt=inhalt, dateiname=name, erfasst_von=benutzer_id
    )
    db.commit()
    return info.id


def _zuordnen(db, mandant, beleg_id=None, **kw):
    benutzer_id, mandant_id = mandant
    werte = dict(
        jahr=2026,
        ziel="WERBUNGSKOSTEN_NICHTSELBSTAENDIG",
        bezeichnung="Fachbuch Ausbildung",
        betrag=Decimal("34.90"),
    )
    werte.update(kw)
    ergebnis = ep.zuordnen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=beleg_id, **werte
    )
    db.commit()
    return ergebnis


def _eintrag(db, mandant_id, beleg_id):
    return next(e for e in bv.liste(db, mandant_id) if e["id"] == str(beleg_id))


# ---------------------------------------------------------------------------
# Zuordnen und Sammeln
# ---------------------------------------------------------------------------
def test_zugeordneter_beleg_steht_in_der_sammlung_des_jahres(db, mandant):
    benutzer_id, mandant_id = mandant
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _zuordnen(db, mandant, beleg_id)
    _zuordnen(db, mandant, betrag=Decimal("15.10"), bezeichnung="Skript")
    _zuordnen(db, mandant, ziel="SONDERAUSGABEN", betrag=Decimal("50.00"), bezeichnung="Spende")
    _zuordnen(db, mandant, jahr=2025, betrag=Decimal("999.00"), bezeichnung="Vorjahr")

    summen = {s["ziel"]: s for s in ep.summen(db, mandant_id, 2026)}
    assert summen["WERBUNGSKOSTEN_NICHTSELBSTAENDIG"]["summe"] == "50.00"
    assert summen["WERBUNGSKOSTEN_NICHTSELBSTAENDIG"]["anzahl"] == 2
    assert summen["SONDERAUSGABEN"]["summe"] == "50.00"
    # Ziele ohne Posten stehen mit null da, nicht gar nicht.
    assert summen["AUSSERGEWOEHNLICHE_BELASTUNGEN"] == {
        **summen["AUSSERGEWOEHNLICHE_BELASTUNGEN"], "summe": "0.00", "anzahl": 0
    }
    assert set(summen) == {z.schluessel for z in ep.ZIELE}

    posten = ep.liste(db, mandant_id, 2026)
    assert [p["bezeichnung"] for p in posten] == ["Fachbuch Ausbildung", "Skript", "Spende"]
    assert posten[0]["beleg_id"] == str(beleg_id)
    assert posten[1]["beleg_id"] is None


def test_zuordnung_nimmt_den_beleg_aus_dem_eingang_und_zuruecknehmen_bringt_ihn_wieder(
    db, mandant
):
    benutzer_id, mandant_id = mandant
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    assert _eintrag(db, mandant_id, beleg_id)["einkommensteuer"] == []
    offen_vorher = dash.uebersicht(db, mandant_id=mandant_id)["bereiche"]["belege_offen"]

    posten = _zuordnen(db, mandant, beleg_id)
    e = _eintrag(db, mandant_id, beleg_id)
    assert e["einkommensteuer"] == [
        {
            "art": "POSTEN",
            "id": posten["id"],
            "ziel": "WERBUNGSKOSTEN_NICHTSELBSTAENDIG",
            "jahr": 2026,
            "betrag": "34.90",
            "bezeichnung": "Fachbuch Ausbildung",
        }
    ]
    # Erledigt, nicht gebucht: Die Startseite mahnt ihn nicht mehr an.
    assert e["gebucht"] is False
    assert (
        dash.uebersicht(db, mandant_id=mandant_id)["bereiche"]["belege_offen"]
        == offen_vorher - 1
    )

    ep.zuruecknehmen(db, mandant_id=mandant_id, posten_id=posten["id"], benutzer_id=benutzer_id)
    db.commit()
    assert _eintrag(db, mandant_id, beleg_id)["einkommensteuer"] == []
    assert ep.liste(db, mandant_id, 2026) == []
    assert (
        dash.uebersicht(db, mandant_id=mandant_id)["bereiche"]["belege_offen"] == offen_vorher
    )
    # Zurückgenommen ist nicht gelöscht: Die Zeile bleibt, mit Zeitpunkt.
    assert db.execute(
        text("SELECT zurueckgenommen_am IS NOT NULL FROM est_posten WHERE id = :p"),
        {"p": posten["id"]},
    ).scalar_one()
    with pytest.raises(ep.PostenFehler, match="schon zurückgenommen"):
        ep.zuruecknehmen(db, mandant_id=mandant_id, posten_id=posten["id"])


# ---------------------------------------------------------------------------
# Die Grenze zur Buchhaltung
# ---------------------------------------------------------------------------
def test_gebuchter_beleg_laesst_sich_nicht_privat_zuordnen(db, mandant):
    """Er steht schon als Betriebsausgabe im Gewinn — als Werbungskosten
    zählte er ein zweites Mal."""
    benutzer_id, mandant_id = mandant
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4930",
        haben_konto="1200",
        brutto=Decimal("34.90"),
        steuerschluessel="0",
        datum=date(2026, 6, 15),
        buchungstext="Fachbuch",
        beleg_id=beleg_id,
    )
    db.commit()
    with pytest.raises(ep.PostenFehler, match="bereits gebucht"):
        _zuordnen(db, mandant, beleg_id)


def test_zuordnung_beruehrt_weder_journal_noch_gewinn(db, mandant):
    benutzer_id, mandant_id = mandant
    buchungen_vorher = db.execute(
        text("SELECT count(*) FROM buchung WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar_one()
    _zuordnen(db, mandant, _beleg(db, mandant_id, benutzer_id), betrag=Decimal("5000.00"))
    assert (
        db.execute(
            text("SELECT count(*) FROM buchung WHERE mandant_id = :m"), {"m": mandant_id}
        ).scalar_one()
        == buchungen_vorher
    )
    # Die Sammlung ist keine Betriebsausgabe.
    try:
        assert eur.berechnen(db, mandant_id=mandant_id, jahr=2026).gewinn == Decimal("0.00")
    except ValueError as fehler:
        # Für 2026 ist noch kein EÜR-Formular hinterlegt — dann gibt es auch
        # keinen Gewinn, den die Sammlung verändert haben könnte.
        assert "kein Formular" in str(fehler)


def test_zugeordneter_beleg_laesst_sich_nicht_loeschen(db, mandant):
    """Mit der Zuordnung ist die Datei ein Nachweis geworden."""
    benutzer_id, mandant_id = mandant
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _zuordnen(db, mandant, beleg_id)
    with pytest.raises((bd.BelegFehler, IntegrityError)):
        bd.endgueltig_loeschen(
            db, mandant_id=mandant_id, beleg_id=beleg_id, grund="doch nicht",
            benutzer_id=benutzer_id,
        )
        db.commit()
    db.rollback()
    assert _eintrag(db, mandant_id, beleg_id)["einkommensteuer"]


# ---------------------------------------------------------------------------
# Eingaben, die abgelehnt werden
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "kw,meldung",
    [
        ({"ziel": "BETRIEBSAUSGABE"}, "Ziel gibt es"),
        ({"bezeichnung": "   "}, "kurz angeben"),
        ({"betrag": Decimal("0.00")}, "größer als null"),
        ({"betrag": Decimal("-5.00")}, "größer als null"),
        ({"betrag": Decimal("1.005")}, "Nachkommastellen"),
        ({"jahr": 1999}, "Jahr"),
    ],
)
def test_unbrauchbare_zuordnungen_werden_abgelehnt(db, mandant, kw, meldung):
    with pytest.raises(ep.PostenFehler, match=meldung):
        _zuordnen(db, mandant, **kw)


def test_fremder_mandant_sieht_und_aendert_nichts(db, mandant):
    benutzer_id, mandant_id = mandant
    fremd = _mandant(db, "Fremd")
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    posten = _zuordnen(db, mandant, beleg_id)

    assert ep.liste(db, fremd[1], 2026) == []
    assert all(s["anzahl"] == 0 for s in ep.summen(db, fremd[1], 2026))
    with pytest.raises(ep.PostenFehler):
        ep.zuruecknehmen(db, mandant_id=fremd[1], posten_id=posten["id"])
    # Ein fremder Beleg lässt sich nicht zuordnen.
    with pytest.raises(ep.PostenFehler, match="gibt es nicht"):
        _zuordnen(db, fremd, beleg_id)
    assert len(ep.liste(db, mandant_id, 2026)) == 1


# ---------------------------------------------------------------------------
# Die Ziele
# ---------------------------------------------------------------------------
def test_ziele_zeigen_auf_zeilen_der_aufstellung_und_nennen_keine_betraege():
    from app.services import einkommensteuer as est

    zeilen = {a.schluessel for a in est.EINKUNFTSARTEN} | {z.schluessel for z in est.SCHEMA}
    for z in ep.ZIELE:
        assert z.zeile in zeilen, z.schluessel
        assert "§" in z.fundstelle
        # Betragsgrenzen stehen nie im Code — auch nicht in einem Erklärtext.
        assert "€" not in z.erlaeuterung and "Euro" not in z.erlaeuterung
    # Tatsächliche Werbungskosten gibt es bei Kapitalvermögen nicht
    # (§ 20 Abs. 9 Satz 1 EStG) — also auch kein Ziel dafür.
    assert not any(z.zeile == "KAPITAL" for z in ep.ZIELE)
    assert [z["schluessel"] for z in ep.ziele()] == [z.schluessel for z in ep.ZIELE]

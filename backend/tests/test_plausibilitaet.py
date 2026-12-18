"""S1.3 — der Beleg gegen den gewaehlten Steuerschluessel.

Diese Tests brauchen kein Belegarchiv: Sie legen Beleg und Lesart direkt in
der Datenbank an. Was gelesen wird, ist hier nicht die Frage — dafuer gibt es
`test_beleg_felder.py`. Hier wird geprueft, was aus einer vorhandenen Lesart
folgt.

Die beiden wichtigsten Faelle stehen bewusst am Anfang: Der Widerspruch wird
gemeldet, und der Kleinunternehmer wird NICHT gemeldet. Der zweite ist der
teurere Fehler — eine Warnung, die bei jedem Beleg kommt, bringt den Nutzer
dazu, alle Warnungen zu ueberlesen.
"""
from __future__ import annotations

import json
import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.services import plausibilitaet as dienst  # noqa: E402

TAG = date(2026, 3, 15)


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


def _mandant(db, name: str = "Plausibel"):
    email = f"plaus-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, name, None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _beleg(db, mandant_id, benutzer_id):
    beleg_id = db.execute(
        text(
            "INSERT INTO beleg (mandant_id, datei_hash, original_datei, typ,"
            " aufbewahrungsklasse, erfassungsart, created_by)"
            " VALUES (:m, :h, :p, 'PDF', 'BELEG_8J', 'UPLOAD', :b) RETURNING id"
        ),
        {
            "m": mandant_id,
            "h": sec.secrets.token_hex(32),
            "p": f"{mandant_id}/2026/probe.pdf",
            "b": benutzer_id,
        },
    ).scalar_one()
    db.commit()
    return beleg_id


def _lesart(
    db,
    mandant_id,
    beleg_id,
    saetze,
    *,
    lauf_nr: int = 1,
    quelle: str = "TEXTEBENE",
    status: str = "GELESEN",
):
    db.execute(
        text(
            "INSERT INTO beleg_extraktion (mandant_id, beleg_id, lauf_nr, quelle,"
            " werkzeug, status, strukturiert)"
            " VALUES (:m, :b, :n, :q, 'test', :s, CAST(:j AS jsonb))"
        ),
        {
            "m": mandant_id,
            "b": beleg_id,
            "n": lauf_nr,
            "q": quelle,
            "s": status,
            "j": json.dumps({"steuersaetze": list(saetze)}),
        },
    )
    db.commit()


def _schluessel(db, kennung: str):
    return buch_dienst.steuerschluessel_laden(db, kennung, TAG)


def _warnungen(db, mandant_id, beleg_id, kennungen):
    return dienst.steuersatz_warnungen(
        db,
        mandant_id=mandant_id,
        beleg_id=beleg_id,
        schluessel_liste=[None if k is None else _schluessel(db, k) for k in kennungen],
    )


# ---------------------------------------------------------------------------
# Die beiden Faelle, um die es geht
# ---------------------------------------------------------------------------
def test_beleg_nennt_sieben_gebucht_wird_neunzehn(db):
    """Der Kern von S1.3: Widerspruch sichtbar statt stiller Uebernahme."""
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7"])

    # Zeile 1 Aufwand mit Vorsteuer 19 %, Zeile 2 das Gegenkonto ohne Schluessel.
    warnungen = _warnungen(db, mandant_id, beleg_id, ["9", None])

    assert len(warnungen) == 1
    hinweis = warnungen[0]
    assert "Zeile 1" in hinweis
    assert "19 %" in hinweis  # was gebucht wuerde
    assert "7 %" in hinweis  # was auf dem Beleg steht
    assert "Textebene" in hinweis  # woher die Aussage stammt
    assert "Steuerschlüssel 9" in hinweis


def test_kleinunternehmer_bekommt_keine_warnung(db):
    """Schluessel 0 sagt etwas ueber den Mandanten, nicht ueber den Beleg.

    Die Eingangsrechnung weist voellig zu Recht 19 % aus; der
    Kleinunternehmer bucht sie trotzdem ohne Vorsteuer. Wer das meldet,
    warnt bei jedem Beleg — und danach liest niemand mehr eine Warnung.
    """
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["19"])

    assert _warnungen(db, mandant_id, beleg_id, ["0", None]) == []


# ---------------------------------------------------------------------------
# Wann geschwiegen wird
# ---------------------------------------------------------------------------
def test_satz_passt_keine_warnung(db):
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["19"])

    assert _warnungen(db, mandant_id, beleg_id, ["9", None]) == []


def test_gemischte_rechnung_teilweise_gebucht(db):
    """7 % und 19 % auf dem Beleg, gebucht wird nur der 19-%-Teil.

    Das ist der Normalfall bei einer gemischten Rechnung und kein Fehler:
    Der gewaehlte Satz steht auf dem Beleg. Die Gegenrichtung — ein Satz vom
    Beleg, den keine Zeile benutzt — wird ausdruecklich nicht gemeldet.
    """
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7", "19"])

    assert _warnungen(db, mandant_id, beleg_id, ["9", None]) == []


def test_ohne_beleg_keine_aussage(db):
    _, mandant_id = _mandant(db)
    assert _warnungen(db, mandant_id, None, ["9", None]) == []


def test_beleg_ohne_lesart_keine_aussage(db):
    """Nie gelesen ist etwas anderes als „nennt keinen Satz" — beide schweigen."""
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)

    assert dienst.saetze_des_belegs(db, mandant_id=mandant_id, beleg_id=beleg_id) is None
    assert _warnungen(db, mandant_id, beleg_id, ["9", None]) == []


def test_lesart_ohne_steuersaetze_keine_aussage(db):
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, [], status="NICHTS_GEFUNDEN")

    assert _warnungen(db, mandant_id, beleg_id, ["9", None]) == []


# ---------------------------------------------------------------------------
# Welche Lesart gilt
# ---------------------------------------------------------------------------
def test_juengster_lauf_schlaegt_den_aelteren(db):
    """Die Korrektur gewinnt. Sie hebt die Erstlesung nicht auf, sie ueberholt sie."""
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7"], lauf_nr=1)
    _lesart(db, mandant_id, beleg_id, ["19"], lauf_nr=2, quelle="NUTZERKORREKTUR")

    # Nach der Korrektur steht 19 % auf dem Beleg — der 19-%-Schluessel passt.
    assert _warnungen(db, mandant_id, beleg_id, ["9", None]) == []
    # ...und der 7-%-Schluessel passt jetzt nicht mehr.
    warnungen = _warnungen(db, mandant_id, beleg_id, ["8", None])
    assert len(warnungen) == 1
    assert "korrigiert" in warnungen[0]


def test_juengster_lauf_ohne_saetze_beendet_die_aussage(db):
    """Ein gescheiterter zweiter Lauf laesst NICHT still auf Lauf 1 zurueckfallen."""
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7"], lauf_nr=1)
    _lesart(db, mandant_id, beleg_id, [], lauf_nr=2, status="NICHTS_GEFUNDEN")

    assert _warnungen(db, mandant_id, beleg_id, ["9", None]) == []


# ---------------------------------------------------------------------------
# Form der Warnung
# ---------------------------------------------------------------------------
def test_ein_schluessel_auf_vier_zeilen_ergibt_eine_warnung(db):
    """Vier Aufwandszeilen mit demselben Schluessel sind EIN Widerspruch."""
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7"])

    warnungen = _warnungen(db, mandant_id, beleg_id, ["9", "9", "9", "9", None])

    assert len(warnungen) == 1
    assert "Zeilen 1, 2, 3, 4" in warnungen[0]


def test_zwei_falsche_schluessel_ergeben_zwei_warnungen(db):
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["0"])

    warnungen = _warnungen(db, mandant_id, beleg_id, ["8", "9", None])

    assert len(warnungen) == 2
    assert any("Steuerschlüssel 8" in w and "7 %" in w for w in warnungen)
    assert any("Steuerschlüssel 9" in w and "19 %" in w for w in warnungen)


def test_mehrere_belegsaetze_werden_aufgezaehlt(db):
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["0", "7"])

    warnungen = _warnungen(db, mandant_id, beleg_id, ["9", None])

    assert len(warnungen) == 1
    assert "0 % und 7 %" in warnungen[0]


# ---------------------------------------------------------------------------
# Der Beleg gehoert dem Mandanten
# ---------------------------------------------------------------------------
def test_fremder_beleg_wird_nicht_gelesen(db):
    """Die Belegkennung kommt von aussen. Ohne Mandantenfilter waere sie ein
    Weg, die Steuersaetze auf einem fremden Beleg abzufragen."""
    _, mandant_a = _mandant(db, "Plausibel A")
    benutzer_b, mandant_b = _mandant(db, "Plausibel B")
    fremder_beleg = _beleg(db, mandant_b, benutzer_b)
    _lesart(db, mandant_b, fremder_beleg, ["7"])

    assert (
        dienst.saetze_des_belegs(db, mandant_id=mandant_a, beleg_id=fremder_beleg) is None
    )
    assert _warnungen(db, mandant_a, fremder_beleg, ["9", None]) == []


# ---------------------------------------------------------------------------
# Die E-Rechnung schlaegt die abgelesene Textebene
# ---------------------------------------------------------------------------
def test_xml_der_erechnung_geht_vor(db):
    """Das XML nennt die Zahl, die Textebene liest sie ab. Bei Streit gilt das XML."""
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7"])

    rechnung_id = db.execute(
        text(
            "INSERT INTO erech_rechnung (mandant_id, beleg_id, syntax, profil_name)"
            " VALUES (:m, :b, 'CII', 'EN 16931') RETURNING id"
        ),
        {"m": mandant_id, "b": beleg_id},
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO erech_steuersatz (rechnung_id, kategorie, satz)"
            " VALUES (:r, 'S', 19.00)"
        ),
        {"r": rechnung_id},
    )
    db.commit()

    beleg = dienst.saetze_des_belegs(db, mandant_id=mandant_id, beleg_id=beleg_id)
    assert beleg is not None
    assert beleg.saetze == (Decimal("19.00"),)
    assert "XML" in beleg.herkunft
    # Der 19-%-Schluessel passt zum XML, obwohl die Textebene 7 % gelesen hat.
    assert _warnungen(db, mandant_id, beleg_id, ["9", None]) == []


# ---------------------------------------------------------------------------
# Der Weg durch die Vorschau
# ---------------------------------------------------------------------------
def test_vorschau_zeigt_den_widerspruch(db):
    """Die Warnung muss VOR dem Buchen erscheinen — danach hilft nur Storno."""
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7"])

    zeilen = [
        buch_dienst.ZeileEingabe("4980", "S", Decimal("119.00"), "9"),
        buch_dienst.ZeileEingabe("1200", "H", Decimal("119.00"), None),
    ]
    ohne = buch_dienst.vorschau_zeilen(db, zeilen=zeilen, datum=TAG)
    mit = buch_dienst.vorschau_zeilen(
        db, zeilen=zeilen, datum=TAG, mandant_id=mandant_id, beleg_id=beleg_id
    )

    assert not any("Beleg nennt" in w for w in ohne["warnungen"])
    assert any("Beleg nennt" in w for w in mit["warnungen"])


def test_buchen_meldet_den_widerspruch_nach(db):
    """Wer die Vorschau uebergeht, sieht den Hinweis spaetestens beim Buchen.

    Dieselbe Begruendung wie bei den uebrigen Warnungen: Eine Buchung ist
    unveraenderbar; ein Hinweis, der nur in der Vorschau steht, erreicht
    denjenigen nie, der sie ueberspringt.
    """
    benutzer_id, mandant_id = _mandant(db)
    beleg_id = _beleg(db, mandant_id, benutzer_id)
    _lesart(db, mandant_id, beleg_id, ["7"])

    ergebnis = buch_dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            buch_dienst.ZeileEingabe("4980", "S", Decimal("119.00"), "9"),
            buch_dienst.ZeileEingabe("1200", "H", Decimal("119.00"), None),
        ],
        datum=TAG,
        buchungstext="Bürobedarf mit Beleg",
        beleg_id=beleg_id,
    )
    db.commit()

    assert any("Beleg nennt" in w for w in ergebnis.warnungen)

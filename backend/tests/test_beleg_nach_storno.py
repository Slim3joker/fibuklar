"""Ein Storno gibt den Beleg wieder frei (STORNO-BELEG-01).

Der Fehler vom 22.10.2026: Belegeingang, Startseite und Einkommensteuer
zaehlten jede Buchung, die auf einen Beleg zeigt — auch eine stornierte.
Ein Beleg, dessen Buchung wegen eines falschen Betrags storniert wurde,
blieb dadurch „gebucht“: Er verschwand aus dem Eingang, der Agent fand ihn
nicht in `/belege/offen`, und privat zuordnen liess er sich auch nicht mehr.

Gesichert wird der ganze Kreis: gebucht → storniert → offen → neu gebucht.
Das Archiv ist die Speicherfassung (tests/speicherarchiv.py), nie MinIO.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from conftest import sqlalchemy_url
from speicherarchiv import archiv  # noqa: F401 — Fixture
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.ki import werkzeuge  # noqa: E402
from app.services import beleg_vorschlag as eingang  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.services import (
    dashboard,  # noqa: E402
    est_posten,  # noqa: E402
    pdf,  # noqa: E402
)
from app.services import storno as storno_dienst  # noqa: E402


@pytest.fixture(autouse=True)
def ohne_texterkennung(monkeypatch):
    from app.services import beleg_ocr

    monkeypatch.setattr(beleg_ocr, "verfuegbar", lambda: False)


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
def fall(db, archiv):  # noqa: F811
    """Ein Mandant mit einem gelesenen Beleg."""
    email = f"stornobeleg-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Storno-Beleg", None, 2026)
    eintrag = eingang.erkennen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=pdf.rendern(
            pdf.Auswertung(
                titel=f"Rechnung {sec.secrets.token_hex(4)}",
                mandant="Musterlieferant GmbH",
                zeitraum="Rechnung",
                kopfangaben=[("Rechnungsdatum", "14.08.2026")],
                tabellen=[],
            )
        ),
        dateiname="2026-08-14_Hosting.pdf",
    )
    db.commit()
    from uuid import UUID

    return benutzer_id, mandant_id, UUID(eintrag["id"])


def _buchen(db, benutzer_id, mandant_id, beleg_id, betrag="25,00"):
    b = Decimal(betrag.replace(",", "."))
    ergebnis = buch_dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            buch_dienst.ZeileEingabe("4925", "S", b, steuerschluessel="9"),
            buch_dienst.ZeileEingabe("1200", "H", b),
        ],
        datum=date(2026, 8, 14),
        buchungstext="Hosting",
        beleg_id=beleg_id,
    )
    db.commit()
    return ergebnis.buchung_id


def _im_eingang(db, mandant_id, beleg_id) -> dict:
    db.rollback()
    return next(e for e in eingang.liste(db, mandant_id) if e["id"] == str(beleg_id))


def _offen_auf_der_startseite(db, mandant_id) -> int:
    db.rollback()
    return dashboard.uebersicht(db, mandant_id=mandant_id)["bereiche"]["belege_offen"]


def test_storno_gibt_den_beleg_frei_und_neu_buchen_bindet_ihn_wieder(db, fall):
    benutzer_id, mandant_id, beleg_id = fall
    assert _im_eingang(db, mandant_id, beleg_id)["gebucht"] is False
    assert _offen_auf_der_startseite(db, mandant_id) == 1

    falsch = _buchen(db, benutzer_id, mandant_id, beleg_id, "13,09")
    assert _im_eingang(db, mandant_id, beleg_id)["gebucht"] is True
    assert _offen_auf_der_startseite(db, mandant_id) == 0

    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=falsch,
        grund="Falscher Betrag",
    )
    db.commit()
    assert _im_eingang(db, mandant_id, beleg_id)["gebucht"] is False
    assert _offen_auf_der_startseite(db, mandant_id) == 1
    # Derselbe Stand, den ein Agent ueber /api/agent/belege/offen sieht.
    assert str(beleg_id) in {b["beleg_id"] for b in werkzeuge.offene_belege(db, mandant_id)}

    _buchen(db, benutzer_id, mandant_id, beleg_id, "11,47")
    assert _im_eingang(db, mandant_id, beleg_id)["gebucht"] is True
    assert _offen_auf_der_startseite(db, mandant_id) == 0


def test_gebuchter_beleg_laesst_sich_nicht_privat_zuordnen(db, fall):
    benutzer_id, mandant_id, beleg_id = fall
    _buchen(db, benutzer_id, mandant_id, beleg_id)
    with pytest.raises(est_posten.PostenFehler, match="bereits gebucht"):
        est_posten.zuordnen(
            db, mandant_id=mandant_id, jahr=2026, ziel=est_posten.ziele()[0]["schluessel"],
            bezeichnung="Hosting", betrag=Decimal("25.00"), beleg_id=beleg_id,
            benutzer_id=benutzer_id,
        )


def test_nach_storno_laesst_sich_der_beleg_privat_zuordnen(db, fall):
    """Nach dem Storno steht der Beleg nicht mehr im Gewinn — als
    Werbungskosten zaehlte er also nicht doppelt."""
    benutzer_id, mandant_id, beleg_id = fall
    buchung = _buchen(db, benutzer_id, mandant_id, beleg_id)
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=buchung,
        grund="Doch privat",
    )
    db.commit()
    posten = est_posten.zuordnen(
        db, mandant_id=mandant_id, jahr=2026, ziel=est_posten.ziele()[0]["schluessel"],
        bezeichnung="Hosting privat", betrag=Decimal("25.00"), beleg_id=beleg_id,
        benutzer_id=benutzer_id,
    )
    db.commit()
    assert posten

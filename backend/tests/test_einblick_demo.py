"""Die Demo „Medienbüro Hansen“ muss auf der Einblick-Seite etwas zeigen
(EINBLICK-01): mehrere Einnahmearten, mehrere Kostenarten, Umsatzsteuer und
Einnahmen über das ganze Jahr. Gebucht wird das Demo-Jahr aus
`demo_daten._jahr` in einen Testmandanten."""
from __future__ import annotations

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
from app.seed import demo_daten  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import einblick  # noqa: E402


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    s = sessionmaker(bind=motor, expire_on_commit=False, future=True)()
    try:
        yield s
        s.commit()
    finally:
        s.rollback()
        s.close()
        motor.dispose()


def test_demo_jahr_hat_alles_fuer_den_einblick(db):
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": f"einblick-demo-{sec.secrets.token_hex(6)}@example.de"},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Einblick-Demo", None, 2025)
    for monat, tag, soll, haben, betrag, schluessel, txt in demo_daten._jahr(2025, Decimal("1")):
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, soll_konto=soll,
            haben_konto=haben, brutto=Decimal(betrag), steuerschluessel=schluessel,
            datum=date(2025, monat, tag), buchungstext=txt,
        )
    db.commit()

    e = einblick.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert len(e.quellen) >= 2
    assert len(e.kostenarten) >= 5
    assert e.umsatzsteuer_ein > 0 and e.umsatzsteuer_aus > 0
    assert sum(1 for m in e.monate if m.einnahmen > 0) >= 10
    assert e.ergebnis > 0

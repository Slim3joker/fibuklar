"""Tests der Abschlussbuchungen ohne Zahlungsfluss (S6.13).

Schwerpunkte, an denen die Sache still falsch wuerde:

- Der **Deckel** der Tagespauschale (6 €/Tag, höchstens 1.260 €). Ein fehlender
  Deckel faellt bei wenigen Tagen nicht auf und erst bei vielen.
- Der **Ausschluss** von 6b und 6c: beide im selben Jahr waere doppelt abgesetzt.
- Die **Pflicht zum Eigenbeleg**: keine Buchung ohne archivierten Beleg.
- Der **Durchstich in die Anlage EÜR**: die Pauschale muss in Zeile 65/66 landen,
  nicht in der Mietzeile 39 (dort lag der Kontenbereich vorher; bis zum Abgleich mit dem amtlichen Vordruck am 25.09.2026 hiess sie Zeile 46).
"""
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
from app.services import abschluss as ab  # noqa: E402
from app.services import belege as beleg_dienst  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import eur as eur_dienst  # noqa: E402
from app.services import storno as storno_dienst  # noqa: E402
from app.services.buchen import BuchungsFehler  # noqa: E402


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
        s.commit()
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def mandant(db):
    email = f"abschluss-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Abschluss-Test", None, 2025)
    db.commit()
    return benutzer_id, mandant_id


def _eur_betrag(db, mandant_id, jahr, zeile: str) -> Decimal:
    anlage = eur_dienst.berechnen(db, mandant_id=mandant_id, jahr=jahr)
    for z in anlage.zeilen:
        if z.zeile == zeile:
            return z.betrag
    return Decimal("0.00")


# ---------------------------------------------------------------------------
# Betragsermittlung
# ---------------------------------------------------------------------------
def test_homeoffice_ohne_deckel(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
    )
    # 100 Tage * 6 € = 600 €, unter dem Höchstbetrag.
    assert ergebnis["betrag"] == "600.00"
    assert ergebnis["eur_zeile"] == "66"


def test_homeoffice_wird_gedeckelt(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=250,
    )
    # 250 * 6 = 1.500, gedeckelt auf 1.260 €. Das ist der Regressionsschutz
    # gegen einen fehlenden Deckel.
    assert ergebnis["betrag"] == "1260.00"


def test_arbeitszimmer_jahrespauschale(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="ARBEITSZIMMER_JAHRESPAUSCHALE", jahr=2025,
    )
    assert ergebnis["betrag"] == "1260.00"
    assert ergebnis["eur_zeile"] == "65"


def test_homeoffice_braucht_tage(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(BuchungsFehler):
        ab.buchen_pauschale(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=None,
        )


def test_arbeitszimmer_vertraegt_keine_tage(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(BuchungsFehler):
        ab.buchen_pauschale(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="ARBEITSZIMMER_JAHRESPAUSCHALE", jahr=2025, tage=50,
        )


# ---------------------------------------------------------------------------
# Ausschluss und Doppelung
# ---------------------------------------------------------------------------
def test_6b_und_6c_schliessen_sich_aus(db, mandant):
    benutzer_id, mandant_id = mandant
    ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
    )
    with pytest.raises(BuchungsFehler):
        ab.buchen_pauschale(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="ARBEITSZIMMER_JAHRESPAUSCHALE", jahr=2025,
        )


def test_keine_doppelbuchung_derselben_art(db, mandant):
    benutzer_id, mandant_id = mandant
    ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
    )
    with pytest.raises(BuchungsFehler):
        ab.buchen_pauschale(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
        )


def test_nach_storno_neu_buchbar(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
    )
    from uuid import UUID

    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=UUID(ergebnis["buchung_id"]), grund="Falsche Tage",
    )
    db.commit()
    # Nach dem Storno ist die Art wieder frei — wie bei der AfA.
    neu = ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=120,
    )
    assert neu["betrag"] == "720.00"
    gebucht = ab.stand(db, mandant_id, 2025)["gebucht"]
    assert len(gebucht) == 1  # nur die wirksame zählt
    assert gebucht[0]["betrag"] == "720.00"


# ---------------------------------------------------------------------------
# Eigenbeleg
# ---------------------------------------------------------------------------
def test_eigenbeleg_wird_erzeugt_und_ist_pdf(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
    )
    db.commit()
    from uuid import UUID

    beleg_id = UUID(ergebnis["eigenbeleg_id"])
    typ = db.execute(
        text("SELECT typ FROM beleg WHERE id = :id"), {"id": beleg_id}
    ).scalar()
    assert typ == "EIGENBELEG"
    # Die Buchung referenziert genau diesen Beleg.
    assert db.execute(
        text("SELECT beleg_id FROM buchung WHERE id = :b"),
        {"b": UUID(ergebnis["buchung_id"])},
    ).scalar() == beleg_id
    # Und die Datei liegt im Archiv, ist ein PDF, und der Hash stimmt.
    inhalt, mime, _ = beleg_dienst.abrufen(db, mandant_id, beleg_id)
    assert mime == "application/pdf"
    assert inhalt.startswith(b"%PDF-")


# ---------------------------------------------------------------------------
# Durchstich in die Anlage EÜR
# ---------------------------------------------------------------------------
def test_homeoffice_landet_in_eur_zeile_66(db, mandant):
    benutzer_id, mandant_id = mandant
    vorher = _eur_betrag(db, mandant_id, 2025, "66")
    miete_vorher = _eur_betrag(db, mandant_id, 2025, "39")
    ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
    )
    db.commit()
    # Der Betrag erscheint in Zeile 66 — und NICHT in der Mietzeile 39, in deren
    # Kontenbereich 4287 vor der Korrektur gefallen wäre.
    assert _eur_betrag(db, mandant_id, 2025, "66") - vorher == Decimal("600.00")
    assert _eur_betrag(db, mandant_id, 2025, "39") == miete_vorher


def test_arbeitszimmer_landet_in_eur_zeile_65(db, mandant):
    benutzer_id, mandant_id = mandant
    vorher = _eur_betrag(db, mandant_id, 2025, "65")
    ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="ARBEITSZIMMER_JAHRESPAUSCHALE", jahr=2025,
    )
    db.commit()
    assert _eur_betrag(db, mandant_id, 2025, "65") - vorher == Decimal("1260.00")


# ---------------------------------------------------------------------------
# Vorbehalt
# ---------------------------------------------------------------------------
def test_ungepruefte_pauschale_wird_als_vorbehalt_gemeldet(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = ab.buchen_pauschale(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="HOMEOFFICE_TAGESPAUSCHALE", jahr=2025, tage=100,
    )
    # Solange abschluss_pauschale.verifiziert = false ist, muss der Vorbehalt
    # in den Warnungen stehen.
    assert ergebnis["verifiziert"] is False
    assert any("geprüft" in w for w in ergebnis["warnungen"])

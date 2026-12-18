"""Tests des Belegarchivs.

Geprüft wird vor allem, was NICHT durchkommen darf: Dateien, die nur so heißen
wie ein PDF, zu große Dateien, und ein nachträglich ausgetauschter Beleg.
"""
from __future__ import annotations

import hashlib
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import belege as dienst  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402

# Kleinste gueltige Dateien der erlaubten Typen
PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 40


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
    email = f"beleg-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Belegtest", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


# ---------------------------------------------------------------------------
# Typerkennung — die eigentliche Schutzschicht
# ---------------------------------------------------------------------------
def test_erkennt_die_erlaubten_typen():
    assert dienst.typ_erkennen(PDF) == ("application/pdf", "PDF")
    assert dienst.typ_erkennen(PNG) == ("image/png", "BILD")
    assert dienst.typ_erkennen(JPEG) == ("image/jpeg", "BILD")


def test_ausfuehrbare_datei_mit_pdf_namen_wird_abgelehnt():
    """Der vom Browser gemeldete Typ und der Dateiname sind frei wählbar. Nur
    der tatsächliche Inhalt zählt."""
    windows_exe = b"MZ\x90\x00" + b"\x00" * 60
    with pytest.raises(dienst.BelegFehler, match="Nur PDF, JPEG und PNG"):
        dienst.typ_erkennen(windows_exe)


def test_skript_wird_abgelehnt():
    with pytest.raises(dienst.BelegFehler):
        dienst.typ_erkennen(b"#!/bin/sh\nrm -rf /\n")


def test_leere_datei_wird_abgelehnt(db, mandant):
    _, mandant_id = mandant
    with pytest.raises(dienst.BelegFehler, match="leer"):
        dienst.hochladen(db, mandant_id=mandant_id, inhalt=b"", dateiname="x.pdf")


def test_zu_grosse_datei_wird_abgelehnt(db, mandant):
    _, mandant_id = mandant
    zu_gross = PDF + b"\x00" * (dienst.MAX_BYTES + 1)
    with pytest.raises(dienst.BelegFehler, match="zu groß"):
        dienst.hochladen(db, mandant_id=mandant_id, inhalt=zu_gross, dateiname="x.pdf")


# ---------------------------------------------------------------------------
# Ablage und Unversehrtheit
# ---------------------------------------------------------------------------
@pytest.mark.skipif(
    not os.environ.get("MINIO_ENDPOINT"), reason="Belegarchiv nicht konfiguriert"
)
def test_hochladen_und_abrufen(db, mandant):
    _, mandant_id = mandant
    inhalt = PDF + sec.secrets.token_bytes(32)  # jedes Mal eindeutig
    info = dienst.hochladen(
        db, mandant_id=mandant_id, inhalt=inhalt, dateiname="rechnung.pdf"
    )
    db.commit()

    assert info.typ == "PDF"
    assert info.datei_hash == hashlib.sha256(inhalt).hexdigest()
    assert info.bereits_vorhanden is False

    gelesen, mime, typ = dienst.abrufen(db, mandant_id, info.id)
    assert gelesen == inhalt
    assert mime == "application/pdf"


@pytest.mark.skipif(
    not os.environ.get("MINIO_ENDPOINT"), reason="Belegarchiv nicht konfiguriert"
)
def test_dieselbe_datei_zweimal_ergibt_einen_beleg(db, mandant):
    """Der Hash ist der fachliche Schlüssel: Wer denselben Beleg erneut hochlädt,
    bekommt den vorhandenen zurück statt einer Dublette."""
    _, mandant_id = mandant
    inhalt = PDF + sec.secrets.token_bytes(32)
    erste = dienst.hochladen(db, mandant_id=mandant_id, inhalt=inhalt, dateiname="a.pdf")
    db.commit()
    zweite = dienst.hochladen(db, mandant_id=mandant_id, inhalt=inhalt, dateiname="b.pdf")
    db.commit()

    assert zweite.id == erste.id
    assert zweite.bereits_vorhanden is True
    anzahl = db.execute(
        text("SELECT count(*) FROM beleg WHERE mandant_id = :m AND datei_hash = :h"),
        {"m": mandant_id, "h": erste.datei_hash},
    ).scalar()
    assert anzahl == 1


@pytest.mark.skipif(
    not os.environ.get("MINIO_ENDPOINT"), reason="Belegarchiv nicht konfiguriert"
)
def test_beleg_haengt_an_der_buchung(db, mandant):
    from datetime import date
    from decimal import Decimal

    benutzer_id, mandant_id = mandant
    inhalt = PDF + sec.secrets.token_bytes(32)
    beleg = dienst.hochladen(db, mandant_id=mandant_id, inhalt=inhalt, dateiname="r.pdf")

    buchung_id = buch_dienst.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4980",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2026, 3, 15),
        buchungstext="Mit Beleg",
        beleg_id=beleg.id,
    ).buchung_id
    db.commit()

    verknuepft = db.execute(
        text("SELECT beleg_id FROM buchung WHERE id = :b"), {"b": buchung_id}
    ).scalar()
    assert verknuepft == beleg.id


def test_beleg_kann_nicht_nachtraeglich_angehaengt_werden(db, mandant):
    """Das Feld liegt auf der unveränderbaren Tabelle — ein Wechsel wäre ein
    UPDATE. Die Funktion sagt das deutlich, statt es den Trigger sagen zu lassen."""
    from uuid import uuid4

    with pytest.raises(dienst.BelegFehler, match="unveränderbar"):
        dienst.mit_buchung_verknuepfen(db, uuid4(), uuid4())


def test_belegdatensatz_ist_unveraenderbar(db, mandant):
    """Auch die Metadaten dürfen nicht frisiert werden."""
    import psycopg

    _, mandant_id = mandant
    beleg_id = db.execute(
        text(
            "INSERT INTO beleg (mandant_id, datei_hash, original_datei, typ)"
            " VALUES (:m, :h, 'x/y.pdf', 'PDF') RETURNING id"
        ),
        {"m": mandant_id, "h": hashlib.sha256(b"test").hexdigest()},
    ).scalar_one()
    db.commit()

    with pytest.raises((psycopg.Error, Exception)) as fehler:
        db.execute(
            text("UPDATE beleg SET datei_hash = 'gefaelscht' WHERE id = :id"),
            {"id": beleg_id},
        )
        db.commit()
    assert "unveraenderbar" in str(fehler.value).lower()
    db.rollback()

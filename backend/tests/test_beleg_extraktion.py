"""Die Lesart neben dem Beleg — Befund B-07, Migration 0021.

WORUM ES GEHT

`beleg` ist unveraenderbar. Die Spalten `ocr_text`, `ocr_confidence` und
`strukturiert` standen trotzdem dort — und waren damit nach dem INSERT
unerreichbar. Ein Erkennungslauf konnte sie nicht befuellen; sie waren seit
Migration 0001 garantiert leer.

Migration 0021 verlegt sie in eine eigene Tabelle neben den Beleg. Diese
Tabelle ist ihrerseits append-only: Eine bessere Lesart erzeugt eine NEUE
Zeile, sie ueberschreibt keine alte. Das ist kein Selbstzweck — wer spaeter
fragt, warum so gebucht wurde, muss sehen koennen, was der Nutzer damals
vorgeschlagen bekam.

WAS DIESE TESTS FESTHALTEN

Vor allem, was NICHT durchkommen darf. Eine Extraktionszeile, die sich
nachtraeglich aendern liesse, waere genau die Luecke, die B-07 aufgemacht
haette — nur eine Tabelle weiter.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DataError, IntegrityError, ProgrammingError
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402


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
def beleg(db):
    """Ein Mandant und ein Beleg, an dem die Lesart haengen kann."""
    email = f"extrakt-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Extraktionstest", None, 2026)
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
    return {"benutzer_id": benutzer_id, "mandant_id": mandant_id, "beleg_id": beleg_id}


def _lesart(db, beleg, **abweichend):
    felder = {
        "m": beleg["mandant_id"],
        "b": beleg["beleg_id"],
        "lauf": 1,
        "quelle": "TEXTEBENE",
        "werkzeug": "pypdf 6.16.2",
        "status": "GELESEN",
        "begruendung": None,
        "text": "Gesamtbetrag 119,00 EUR",
        "konfidenz": None,
        "struktur": '{"betrag_brutto": {"wert": "119.00", "zustand": "GELESEN"}}',
        "fehlend": [],
    }
    felder.update(abweichend)
    return db.execute(
        text(
            "INSERT INTO beleg_extraktion (mandant_id, beleg_id, lauf_nr, quelle,"
            " werkzeug, status, begruendung, ocr_text, ocr_confidence,"
            " strukturiert, fehlende_felder)"
            " VALUES (:m, :b, :lauf, :quelle, :werkzeug, :status, :begruendung,"
            " :text, :konfidenz, CAST(:struktur AS JSONB), :fehlend) RETURNING id"
        ),
        felder,
    ).scalar_one()


# ---------------------------------------------------------------------------
# Der Kern: append-only
# ---------------------------------------------------------------------------
def test_eine_lesart_laesst_sich_nicht_aendern(db, beleg):
    """Der Trigger, um dessentwillen die Tabelle ueberhaupt so gebaut ist.

    Wuerde ein UPDATE durchgehen, waere die Spur verloren, was der Nutzer beim
    Buchen gesehen hat — und die Buchung ist unveraenderbar.
    """
    _lesart(db, beleg)
    db.commit()
    with pytest.raises((ProgrammingError, IntegrityError)) as fehler:
        db.execute(
            text("UPDATE beleg_extraktion SET ocr_text = 'anders' WHERE beleg_id = :b"),
            {"b": beleg["beleg_id"]},
        )
    assert "unver" in str(fehler.value).lower()


def test_eine_lesart_laesst_sich_nicht_loeschen(db, beleg):
    _lesart(db, beleg)
    db.commit()
    with pytest.raises((ProgrammingError, IntegrityError)):
        db.execute(
            text("DELETE FROM beleg_extraktion WHERE beleg_id = :b"),
            {"b": beleg["beleg_id"]},
        )


def test_eine_korrektur_ist_eine_neue_zeile(db, beleg):
    """So sieht eine Aenderung aus: Lauf 2 neben Lauf 1, beide bleiben.

    Damit ist rekonstruierbar, was die Maschine vorgeschlagen und was der
    Mensch daraus gemacht hat.
    """
    _lesart(db, beleg)
    _lesart(
        db, beleg, lauf=2, quelle="NUTZERKORREKTUR", werkzeug="Mensch",
        text="Gesamtbetrag 119,00 EUR",
    )
    db.commit()
    zeilen = db.execute(
        text(
            "SELECT lauf_nr, quelle FROM beleg_extraktion"
            " WHERE beleg_id = :b ORDER BY lauf_nr"
        ),
        {"b": beleg["beleg_id"]},
    ).all()
    assert [(z[0], z[1]) for z in zeilen] == [(1, "TEXTEBENE"), (2, "NUTZERKORREKTUR")]


def test_dieselbe_laufnummer_zweimal_wird_abgelehnt(db, beleg):
    """Ohne diese Regel liesse sich eine Lesart faktisch ueberschreiben,
    indem man eine zweite mit derselben Nummer danebenlegt."""
    _lesart(db, beleg)
    db.commit()
    with pytest.raises(IntegrityError):
        _lesart(db, beleg, text="etwas anderes")


# ---------------------------------------------------------------------------
# Die Regeln, die Ehrlichkeit erzwingen
# ---------------------------------------------------------------------------
def test_abgelesener_text_traegt_keine_konfidenz(db, beleg):
    """Aus einer Textebene abzulesen ist exakt — es gibt dabei keine
    Trefferwahrscheinlichkeit. Eine Zahl hinzuschreiben waere eine erfundene
    Qualitaetsaussage, und die Oberflaeche wuerde sie anzeigen."""
    with pytest.raises(IntegrityError) as fehler:
        _lesart(db, beleg, konfidenz=95.0)
    assert "ck_" in str(fehler.value).lower() or "check" in str(fehler.value).lower()


def test_ocr_darf_eine_konfidenz_tragen(db, beleg):
    """Die Gegenprobe — sonst prueft der Test darueber nur, dass die Spalte
    ueberhaupt streng ist."""
    _lesart(db, beleg, quelle="OCR", werkzeug="tesseract 5 deu", konfidenz=87.5)
    db.commit()
    wert = db.execute(
        text("SELECT ocr_confidence FROM beleg_extraktion WHERE beleg_id = :b"),
        {"b": beleg["beleg_id"]},
    ).scalar()
    assert float(wert) == 87.5


def test_wer_scheitert_sagt_warum(db, beleg):
    """Ein Misserfolg ohne Begruendung ist von einem nie gelaufenen Versuch
    nicht zu unterscheiden."""
    with pytest.raises(IntegrityError):
        _lesart(db, beleg, status="FEHLGESCHLAGEN", begruendung=None, text=None)


def test_nichts_gefunden_ist_ein_ergebnis(db, beleg):
    """Der Fall, den es geben MUSS: gelesen, und es stand nichts drin.

    Ohne eine Zeile dafuer waere ein Beleg ohne Lesart doppeldeutig — nie
    versucht oder erfolglos versucht.
    """
    _lesart(
        db, beleg, status="NICHTS_GEFUNDEN", text=None,
        struktur="{}", begruendung="In dieser Datei ist keine Textebene enthalten.",
    )
    db.commit()
    zeile = db.execute(
        text(
            "SELECT status, begruendung, strukturiert, fehlende_felder"
            " FROM beleg_extraktion WHERE beleg_id = :b"
        ),
        {"b": beleg["beleg_id"]},
    ).first()
    assert zeile.status == "NICHTS_GEFUNDEN"
    assert zeile.begruendung
    assert zeile.strukturiert == {}
    assert list(zeile.fehlende_felder) == []


@pytest.mark.parametrize("quelle", ["TEXTEBENE", "OCR", "XML", "NUTZERKORREKTUR"])
def test_die_vier_quellen_sind_erlaubt(db, beleg, quelle):
    """TEXTEBENE ist eine bewusste Erweiterung gegenueber SPEC.md, das nur
    OCR, XML und NUTZERKORREKTUR kennt. Abgelesen ist nicht bilderkannt, und
    beides gleich zu benennen waere eine falsche Aussage darueber, wie ein
    Wert entstanden ist. Vermerkt in docs/KORREKTUREN.md."""
    _lesart(db, beleg, quelle=quelle, konfidenz=None)
    db.commit()


def test_eine_erfundene_quelle_wird_abgelehnt(db, beleg):
    with pytest.raises((IntegrityError, DataError)):
        _lesart(db, beleg, quelle="GERATEN")


# ---------------------------------------------------------------------------
# Was am Beleg selbst passiert ist
# ---------------------------------------------------------------------------
def test_der_beleg_traegt_die_drei_spalten_nicht_mehr(db):
    """Sie waren seit 0001 unerreichbar. Sie stehenzulassen hiesse, einen
    Speicherort anzubieten, in den nichts hineinkommt."""
    spalten = {
        z[0]
        for z in db.execute(
            text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'beleg'"
            )
        )
    }
    assert not spalten & {"ocr_text", "ocr_confidence", "strukturiert"}


def test_der_beleg_kennt_jetzt_herkunft_und_erfasser(db):
    """Beide stehen seit dem Spec-Review in SPEC.md § 5 und fehlten in der
    Tabelle."""
    spalten = {
        z[0]
        for z in db.execute(
            text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'beleg'"
            )
        )
    }
    assert {"erfassungsart", "created_by"} <= spalten


def test_alte_belege_behaupten_keine_herkunft(db):
    """Die Spalte ist NULLABLE ohne DEFAULT, und das ist der Kern.

    Ein DEFAULT 'UPLOAD' haette jedem vorhandenen Beleg rueckwirkend
    behauptet, er sei hochgeladen worden — auch denen aus dem
    E-Rechnungsweg. Und es waere nie zu korrigieren gewesen, weil der Trigger
    jedes UPDATE auf `beleg` blockiert. NULL heisst hier ehrlich: aus der Zeit
    vor dieser Spalte.
    """
    zeile = db.execute(
        text(
            "SELECT is_nullable, column_default FROM information_schema.columns"
            " WHERE table_name = 'beleg' AND column_name = 'erfassungsart'"
        )
    ).first()
    assert zeile.is_nullable == "YES"
    assert zeile.column_default is None


def test_der_beleg_bleibt_unveraenderbar(db, beleg):
    """Die Gegenprobe zur ganzen Migration: Sie durfte die Unveraenderbarkeit
    nicht anfassen."""
    with pytest.raises((ProgrammingError, IntegrityError)):
        db.execute(
            text("UPDATE beleg SET typ = 'BILD' WHERE id = :i"),
            {"i": beleg["beleg_id"]},
        )

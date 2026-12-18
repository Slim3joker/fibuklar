"""Tests des Belegeingangs — ablegen, lesen, aehnliche erkennen.

Diese Tests brauchen das Belegarchiv (MinIO) und werden ohne es
uebersprungen, wie die in test_belege.py.

Die Belege sind mit dem eigenen PDF-Baustein erzeugt, nicht aus echten
Rechnungen kopiert: Echte Rechnungen sind Geschaeftsdaten und gehoeren nicht
ins Repository. Dass die Erkennung an echten Belegen traegt, hat die Messung
vom 09.09.2026 an 54 Stueck gezeigt; hier wird geprueft, dass die Teile
richtig zusammenlaufen.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import beleg_vorschlag as eingang  # noqa: E402
from app.services import belege as belege_dienst  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.services import pdf  # noqa: E402

braucht_archiv = pytest.mark.skipif(
    not os.environ.get("MINIO_ENDPOINT"), reason="Belegarchiv nicht konfiguriert"
)


@pytest.fixture(autouse=True)
def ohne_texterkennung(monkeypatch):
    """Diese Tests pruefen das Ablesen der Textebene. Ob auf dem Rechner
    Tesseract installiert ist, darf ihr Ergebnis nicht aendern — die
    Texterkennung hat eigene Tests (test_beleg_ocr.py)."""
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
def mandant(db):
    email = f"eingang-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Eingangstest", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _rechnung(titel: str, datum: str, betrag: str) -> bytes:
    """Eine Rechnung, wie pypdf sie spaeter liest: jede Zelle eine Zeile."""
    return pdf.rendern(
        pdf.Auswertung(
            titel=titel,
            mandant="Musterlieferant GmbH",
            zeitraum="Rechnung",
            kopfangaben=[("Rechnungsdatum", datum)],
            tabellen=[
                pdf.Tabelle(
                    spalten=[
                        pdf.Spalte("Pos", 0.1),
                        pdf.Spalte("Bezeichnung", 0.6),
                        pdf.Spalte("Betrag", 0.3, True),
                    ],
                    zeilen=[
                        ["1", "Hosting", f"{betrag} EUR"],
                        ["", "Gesamtbetrag", f"{betrag} EUR"],
                    ],
                )
            ],
        )
    )


@braucht_archiv
def test_ein_beleg_wird_abgelegt_und_gelesen(db, mandant):
    benutzer_id, mandant_id = mandant
    eintrag = eingang.erkennen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=_rechnung("Rechnung", "14.08.2026", "119,00"),
        dateiname="2026-08-14_Hosting.pdf",
    )
    db.commit()

    lesart = eintrag["lesart"]
    assert lesart["status"] == "GELESEN"
    assert lesart["quelle"] == "TEXTEBENE"
    assert lesart["betrag_brutto"]["zustand"] == "GELESEN"
    assert lesart["betrag_brutto"]["wert"] == "119.00"
    assert lesart["belegdatum"]["wert"] == "2026-08-14"
    assert eintrag["dateiname"] == "2026-08-14_Hosting.pdf"
    assert eintrag["gebucht"] is False

    # Herkunft und Erfasser stehen am Beleg selbst — beim Anlegen
    # geschrieben, weil der Trigger ein spaeteres UPDATE nicht zulaesst.
    zeile = db.execute(
        text("SELECT erfassungsart, created_by FROM beleg WHERE id = :i"),
        {"i": eintrag["id"]},
    ).first()
    assert zeile.erfassungsart == "UPLOAD"
    assert zeile.created_by == benutzer_id


@braucht_archiv
def test_dieselbe_datei_wird_nicht_zweimal_gelesen(db, mandant):
    """Eine zweite, gleichlautende Lesart waere Rauschen im Verlauf."""
    benutzer_id, mandant_id = mandant
    inhalt = _rechnung("Rechnung", "14.08.2026", "119,00")
    erste = eingang.erkennen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, inhalt=inhalt, dateiname="a.pdf"
    )
    db.commit()
    zweite = eingang.erkennen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, inhalt=inhalt, dateiname="b.pdf"
    )
    db.commit()

    assert zweite["id"] == erste["id"]
    assert zweite["bereits_vorhanden"] is True
    laeufe = db.execute(
        text("SELECT count(*) FROM beleg_extraktion WHERE beleg_id = :b"),
        {"b": erste["id"]},
    ).scalar()
    assert laeufe == 1


@braucht_archiv
def test_ein_bild_wird_archiviert_aber_nicht_gelesen(db, mandant):
    """Ohne Texterkennung: Ein Misserfolg ist ein Ergebnis — und er haelt die
    Archivierung nicht auf. Die Aufbewahrungspflicht haengt nicht daran, dass eine Maschine den
    Beleg versteht."""
    benutzer_id, mandant_id = mandant
    png = b"\x89PNG\r\n\x1a\n" + sec.secrets.token_bytes(64)
    eintrag = eingang.erkennen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, inhalt=png, dateiname="bon.png"
    )
    db.commit()

    assert eintrag["typ"] == "BILD"
    assert eintrag["lesart"]["status"] == "NICHTS_GEFUNDEN"
    assert eintrag["lesart"]["begruendung"]


@braucht_archiv
def test_invoice_und_receipt_desselben_vorgangs_werden_als_aehnlich_markiert(db, mandant):
    """Der Befund aus der Messung: 13 von 41 Vorgaengen kamen mit zwei
    Dateien. Zwei verschiedene Dateien haben verschiedene Hashes; das Archiv
    nimmt beide. Wer beide bucht, bucht doppelt."""
    benutzer_id, mandant_id = mandant
    invoice = eingang.erkennen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=_rechnung("Invoice", "31.08.2026", "106,18"),
        dateiname="Invoice-0005.pdf",
    )
    receipt = eingang.erkennen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=_rechnung("Receipt", "31.08.2026", "106,18"),
        dateiname="Receipt-0005.pdf",
    )
    andere = eingang.erkennen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=_rechnung("Rechnung", "31.08.2026", "22,00"),
        dateiname="anderer-betrag.pdf",
    )
    db.commit()

    nach_id = {e["id"]: e for e in eingang.liste(db, mandant_id)}
    assert [a["id"] for a in nach_id[invoice["id"]]["aehnliche"]] == [receipt["id"]]
    assert [a["id"] for a in nach_id[receipt["id"]]["aehnliche"]] == [invoice["id"]]
    assert nach_id[andere["id"]]["aehnliche"] == [], "anderer Betrag ist kein Doppelvorgang"


@braucht_archiv
def test_ein_frueher_abgelegter_beleg_laesst_sich_nachlesen(db, mandant):
    """Belege, die vor dem Belegeingang ueber /erfassen hereinkamen, haben
    keine Lesart. Die Liste zeigt das als „nie gelesen" — nicht als
    „nichts gefunden", denn das waere eine andere Aussage."""
    benutzer_id, mandant_id = mandant
    info = belege_dienst.hochladen(
        db,
        mandant_id=mandant_id,
        inhalt=_rechnung("Rechnung", "02.09.2026", "59,50"),
        dateiname="alt.pdf",
    )
    db.commit()

    vorher = eingang.einzeln(db, mandant_id, info.id)
    assert vorher["lesart"] is None

    nachher = eingang.nachlesen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=info.id
    )
    db.commit()
    assert nachher["lesart"]["status"] == "GELESEN"
    assert nachher["lesart"]["betrag_brutto"]["wert"] == "59.50"


@braucht_archiv
def test_eine_fehlgeschlagene_lesart_traegt_trotzdem_alle_felder(db, mandant):
    """Regression 20.09.2026: Drei verschluesselte PDFs unter 64 Belegen —
    ihre Lesart hatte weder belegdatum noch betrag_brutto noch waehrung, die
    Belegseite griff auf `waehrung.zustand` zu und stuerzte fuer ALLE Belege
    ab. Der Vertrag: jede Lesart hat jedes Feld, notfalls als NICHT_GEFUNDEN."""
    benutzer_id, mandant_id = mandant
    # Ein PDF-Kopf, dahinter Unsinn: pypdf kann das nicht oeffnen.
    kaputt = b"%PDF-1.7\n" + b"\x00" * 64 + b"nicht lesbar\n"
    eintrag = eingang.erkennen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=kaputt,
        dateiname="2026-05-09_Rezept_verschluesselt.pdf",
    )
    db.commit()
    lesart = eintrag["lesart"]
    assert lesart is not None
    assert lesart["status"] in ("FEHLGESCHLAGEN", "NICHTS_GEFUNDEN")
    for feld in ("belegdatum", "betrag_brutto", "waehrung"):
        assert lesart[feld]["zustand"] == "NICHT_GEFUNDEN", feld
    assert lesart["fehlende_felder"] == []

    # Und in der Liste genauso — die Seite liest aus der Liste.
    (aus_liste,) = [e for e in eingang.liste(db, mandant_id) if e["id"] == eintrag["id"]]
    assert aus_liste["lesart"]["waehrung"]["zustand"] == "NICHT_GEFUNDEN"

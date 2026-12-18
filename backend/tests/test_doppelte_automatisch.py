"""Doppelte beim Eingang automatisch aussortieren (DOPPEL-02).

Der ganze Weg: Beleg ablegen, lesen, gegen alle anderen pruefen — wie beim
Hochladen und bei der Einlieferung aus Paperless. Die Faelle stammen aus dem
06.11.2026: Hakan sortierte 18 Zahlungsbelege von Hand aus, deren Rechnung
schon da war, und mehrere Kopien derselben Rechnung.

Die Belege sind mit dem eigenen PDF-Baustein erzeugt, nicht aus echten
Rechnungen kopiert.
"""
from __future__ import annotations

import os
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url
from speicherarchiv import archiv  # noqa: F401 — Fixture

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import beleg_vorschlag as eingang  # noqa: E402
from app.services import belege as belege_dienst  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.services import doppelte  # noqa: E402
from app.services import est_posten  # noqa: E402
from app.services import pdf  # noqa: E402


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
def mandant(db):
    email = f"doppel-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Doppeltest", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _dokument(art: str, nummer: str, datum: str, betrag: str, *, kopie: str = "") -> bytes:
    """Rechnung, Receipt oder Gutschrift mit Nummer. `kopie` aendert die
    Bytes, nicht den Inhalt — so wie dieselbe Rechnung aus Mail und Scan."""
    kopf = [("Invoice number", nummer), ("Rechnungsdatum", datum)]
    if kopie:
        kopf.append(("Kopie", kopie))
    return pdf.rendern(
        pdf.Auswertung(
            titel=art,
            mandant="Musterlieferant GmbH",
            zeitraum=art,
            kopfangaben=kopf,
            tabellen=[
                pdf.Tabelle(
                    spalten=[
                        pdf.Spalte("Pos", 0.1),
                        pdf.Spalte("Bezeichnung", 0.6),
                        pdf.Spalte("Betrag", 0.3, True),
                    ],
                    zeilen=[
                        ["1", "Abo", f"{betrag} EUR"],
                        ["", "Gesamtbetrag", f"{betrag} EUR"],
                    ],
                )
            ],
        )
    )


def _ablegen(db, mandant, inhalt: bytes, name: str) -> dict:
    benutzer_id, mandant_id = mandant
    eintrag = eingang.erkennen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, inhalt=inhalt, dateiname=name
    )
    db.commit()
    return eintrag


def _grund(db, beleg_id: str) -> str | None:
    return db.execute(
        text("SELECT grund FROM beleg_verworfen WHERE beleg_id = :b"), {"b": beleg_id}
    ).scalar()


def test_die_pdfs_tragen_nummer_und_bauart(db, mandant, archiv):  # noqa: F811
    """Ohne diese Voraussetzung pruefen die anderen Tests nichts."""
    _, mandant_id = mandant
    r = _ablegen(db, mandant, _dokument("Invoice", "E5F5DE2A0003", "02.03.2026", "13,09"), "Invoice-0003.pdf")
    q = _ablegen(db, mandant, _dokument("Receipt", "E5F5DE2A0004", "02.04.2026", "13,09"), "Receipt-0004.pdf")
    je_id = {b["id"]: b for b in doppelte._lies(db, mandant_id)}
    assert je_id[r["id"]]["nummer"] == "E5F5DE2A0003"
    assert je_id[r["id"]]["dokumentart"] == "RECHNUNG"
    assert je_id[r["id"]]["betrag"] == "13.09"
    assert je_id[q["id"]]["dokumentart"] == "ZAHLUNGSBELEG"


def test_dieselbe_rechnung_ein_zweites_mal_wird_aussortiert(db, mandant, archiv):  # noqa: F811
    erste = _ablegen(db, mandant, _dokument("Invoice", "CB202610100001", "02.10.2026", "77,99"), "7Mind.pdf")
    zweite = _ablegen(
        db, mandant,
        _dokument("Invoice", "CB202610100001", "02.10.2026", "77,99", kopie="aus der Mail"),
        "invoice_CB-2026-10-126336.pdf",
    )
    assert zweite["id"] != erste["id"], "verschiedene Dateien, verschiedene Belege"
    assert _grund(db, erste["id"]) is None, "die erste bleibt im Eingang"
    grund = _grund(db, zweite["id"])
    assert grund.startswith("Doppelt (automatisch): gleiche Rechnungsnummer CB202610100001")
    assert "„7Mind.pdf“ (im Eingang)" in grund
    # Die Datei bleibt im Archiv, und das Protokoll sagt, dass es die Automatik war.
    protokoll = db.execute(
        text(
            "SELECT user_id, payload FROM audit_log WHERE objekt_id = :b"
            " AND aktion = 'BELEG_VERWORFEN'"
        ),
        {"b": zweite["id"]},
    ).one()
    assert protokoll.user_id is None
    assert protokoll.payload["automatisch"] is True


def test_der_zahlungsbeleg_zur_rechnung_wird_aussortiert(db, mandant, archiv):  # noqa: F811
    rechnung = _ablegen(db, mandant, _dokument("Invoice", "E5F5DE2A0012", "03.11.2026", "23,80"), "Invoice-E5F5DE2A-0012.pdf")
    quittung = _ablegen(db, mandant, _dokument("Receipt", "E5F5DE2A0012", "03.11.2026", "23,80"), "Receipt-2928-2951-1482.pdf")
    assert _grund(db, rechnung["id"]) is None
    assert _grund(db, quittung["id"]).startswith(
        "Doppelt (automatisch): Zahlungsbeleg zur Rechnung „Invoice-E5F5DE2A-0012.pdf“"
    )


def test_kommt_die_rechnung_nach_der_quittung_geht_die_quittung(db, mandant, archiv):  # noqa: F811
    """Die Rechnung traegt die Buchung — auch wenn sie als zweite kommt."""
    quittung = _ablegen(db, mandant, _dokument("Receipt", "7X3KQ9ZP0007", "20.10.2026", "149,28"), "Receipt.pdf")
    rechnung = _ablegen(db, mandant, _dokument("Invoice", "7X3KQ9ZP0007", "20.10.2026", "149,28"), "Invoice.pdf")
    assert _grund(db, rechnung["id"]) is None
    assert _grund(db, quittung["id"]).startswith("Doppelt (automatisch): Zahlungsbeleg zur Rechnung „Invoice.pdf“")


def test_rechnung_zu_einem_privat_zugeordneten_zahlungsbeleg(db, mandant, archiv):  # noqa: F811
    benutzer_id, mandant_id = mandant
    quittung = _ablegen(db, mandant, _dokument("Receipt", "VR44726104051", "20.05.2026", "106,80"), "Quittung.pdf")
    est_posten.zuordnen(
        db, mandant_id=mandant_id, jahr=2026, ziel="AUSSERGEWOEHNLICHE_BELASTUNGEN",
        bezeichnung="Apotheke", betrag=Decimal("106.80"), beleg_id=quittung["id"],
        benutzer_id=benutzer_id,
    )
    db.commit()
    rechnung = _ablegen(db, mandant, _dokument("Invoice", "VR44726104051", "20.05.2026", "106,80"), "Rechnung.pdf")
    grund = _grund(db, rechnung["id"])
    assert grund.startswith("Doppelt (automatisch): Rechnung zum Zahlungsbeleg „Quittung.pdf“")
    assert "(der Einkommensteuer zugeordnet)" in grund


def test_schon_als_privat_aussortiert_wird_wieder_so_aussortiert(db, mandant, archiv):  # noqa: F811
    benutzer_id, mandant_id = mandant
    alt = _ablegen(db, mandant, _dokument("Invoice", "M226138334999007", "07.08.2026", "199,99"), "MediaMarkt.pdf")
    belege_dienst.verwerfen(
        db, mandant_id=mandant_id, beleg_id=alt["id"], grund="Privat, nicht betrieblich",
        benutzer_id=benutzer_id,
    )
    db.commit()
    neu = _ablegen(
        db, mandant,
        _dokument("Invoice", "M226138334999007", "07.08.2026", "199,99", kopie="2"),
        "MediaMarkt-Mail.pdf",
    )
    assert _grund(db, neu["id"]).startswith(
        "Schon einmal aussortiert (automatisch): Privat, nicht betrieblich — gleiche Rechnungsnummer"
    )
    # Eine dritte Kopie erbt den Grund von Hand, nicht den geerbten.
    dritte = _ablegen(
        db, mandant,
        _dokument("Invoice", "M226138334999007", "07.08.2026", "199,99", kopie="3"),
        "MediaMarkt-3.pdf",
    )
    assert _grund(db, dritte["id"]).count("Schon einmal aussortiert") == 1
    assert "„MediaMarkt.pdf“" in _grund(db, dritte["id"])


def test_die_behaltene_kopie_bleibt_wenn_die_andere_als_doppelt_wegkam(db, mandant, archiv):  # noqa: F811
    """Der Fall vom 06.11.2026: Hakan legte eine Kopie als „Doppelt“ weg und
    behielt die andere. Die behaltene darf die Automatik nicht anfassen."""
    benutzer_id, mandant_id = mandant
    weg = _ablegen(db, mandant, _dokument("Invoice", "2026096002P", "17.09.2026", "200,00"), "HQTS.pdf")
    belege_dienst.verwerfen(
        db, mandant_id=mandant_id, beleg_id=weg["id"],
        grund="Doppelt: gleicher Beleg zweimal abgelegt", benutzer_id=benutzer_id,
    )
    db.commit()
    bleibt = _ablegen(
        db, mandant,
        _dokument("Invoice", "2026096002P", "17.09.2026", "200,00", kopie="Scan"),
        "2026-09-17_Laura Roban_200,00EUR.pdf",
    )
    assert _grund(db, bleibt["id"]) is None
    # Auch ein zweiter Lauf (wartung/doppelte.py --automatisch) laesst sie stehen.
    assert doppelte.automatisch_aussortieren(db, mandant_id, bleibt["id"], ausfuehren=False) == []


def test_zurueckgeholt_wird_nicht_wieder_aussortiert(db, mandant, archiv):  # noqa: F811
    benutzer_id, mandant_id = mandant
    _ablegen(db, mandant, _dokument("Invoice", "LLL5VFMP0001", "02.11.2026", "5,00"), "Invoice-1.pdf")
    zweite = _ablegen(
        db, mandant, _dokument("Invoice", "LLL5VFMP0001", "02.11.2026", "5,00", kopie="b"),
        "Invoice-1-kopie.pdf",
    )
    assert _grund(db, zweite["id"]) is not None
    belege_dienst.verwerfen_zuruecknehmen(
        db, mandant_id=mandant_id, beleg_id=zweite["id"], benutzer_id=benutzer_id
    )
    db.commit()
    assert doppelte.automatisch_aussortieren(db, mandant_id, zweite["id"]) == []
    db.commit()
    assert _grund(db, zweite["id"]) is None


def test_gutschrift_und_anderer_betrag_bleiben_im_eingang(db, mandant, archiv):  # noqa: F811
    _ablegen(db, mandant, _dokument("Invoice", "KAM2026RE00537", "26.10.2026", "50,00"), "Rechnung.pdf")
    gutschrift = _ablegen(
        db, mandant, _dokument("Gutschrift", "KAM2026RE00537", "28.10.2026", "50,00"), "Gutschrift.pdf"
    )
    korrektur = _ablegen(
        db, mandant, _dokument("Invoice", "KAM2026RE00537", "26.10.2026", "45,00"), "Rechnung-korrigiert.pdf"
    )
    assert _grund(db, gutschrift["id"]) is None
    assert _grund(db, korrektur["id"]) is None


def test_erstattung_zur_rechnung_bleibt_im_eingang(db, mandant, archiv):  # noqa: F811
    """Sandcastles, 06.11.2026: Die „Rückerstattung“ trug die Rechnungsnummer
    und den Betrag der Rechnung und wurde als Doppel aussortiert."""
    _ablegen(db, mandant, _dokument("Invoice", "LLL5VFMP0001", "02.11.2026", "5,00"), "Invoice-LLL5VFMP-0001.pdf")
    erstattung = _ablegen(
        db, mandant, _dokument("Rückerstattung", "LLL5VFMP0001", "04.11.2026", "5,00"), "Refund-3307-8244.pdf"
    )
    assert _grund(db, erstattung["id"]) is None


def test_abo_rechnungen_mit_neuer_nummer_bleiben(db, mandant, archiv):  # noqa: F811
    april = _ablegen(db, mandant, _dokument("Invoice", "E5F5DE2A0004", "02.04.2026", "26,18"), "April.pdf")
    mai = _ablegen(db, mandant, _dokument("Invoice", "E5F5DE2A0005", "02.05.2026", "26,18"), "Mai.pdf")
    assert _grund(db, april["id"]) is None
    assert _grund(db, mai["id"]) is None


def test_ein_aussortiertes_doppel_macht_den_behaltenen_nicht_aehnlich(db, mandant, archiv):  # noqa: F811
    """Nach dem Aussortieren der Kopie trug der behaltene Beleg weiter
    „doppelt?“ — die Vorschlags-Ansicht zaehlte Aussortierte mit."""
    benutzer_id, mandant_id = mandant
    text_ohne_nummer = pdf.rendern(
        pdf.Auswertung(
            titel="Kassenbon", mandant="Baumarkt", zeitraum="Bon",
            kopfangaben=[("Rechnungsdatum", "01.07.2026")],
            tabellen=[pdf.Tabelle(
                spalten=[pdf.Spalte("Bezeichnung", 0.7), pdf.Spalte("Betrag", 0.3, True)],
                zeilen=[["Gesamtbetrag", "12,50 EUR"]],
            )],
        )
    )
    behalten = _ablegen(db, mandant, text_ohne_nummer, "bon.pdf")
    weg = _ablegen(db, mandant, text_ohne_nummer + b"\n% Kopie", "bon-kopie.pdf")
    assert _grund(db, weg["id"]) is None, "ohne Nummer sortiert die Automatik nicht aus"
    vorher = eingang.einzeln(db, mandant_id, behalten["id"])
    assert [a["id"] for a in vorher["aehnliche"]] == [weg["id"]]
    belege_dienst.verwerfen(
        db, mandant_id=mandant_id, beleg_id=weg["id"],
        grund="Doppelt: gleicher Beleg zweimal abgelegt", benutzer_id=benutzer_id,
    )
    db.commit()
    assert eingang.einzeln(db, mandant_id, behalten["id"])["aehnliche"] == []
    assert all(
        e["aehnliche"] == [] for e in eingang.liste(db, mandant_id, mit_verworfenen=True)
    )


def test_die_liste_traegt_das_datum_des_aussortierens(db, mandant, archiv):  # noqa: F811
    _, mandant_id = mandant
    _ablegen(db, mandant, _dokument("Invoice", "X65MQ7FL0002", "03.07.2026", "25,00"), "Lovable.pdf")
    zweite = _ablegen(
        db, mandant, _dokument("Receipt", "X65MQ7FL0002", "03.07.2026", "25,00"), "Lovable-Receipt.pdf"
    )
    eintrag = next(
        e for e in eingang.liste(db, mandant_id, mit_verworfenen=True) if e["id"] == zweite["id"]
    )
    assert eintrag["verworfen_grund"].startswith("Doppelt (automatisch)")
    assert eintrag["verworfen_am"]

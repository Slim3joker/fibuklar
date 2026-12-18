"""Einen Fehlupload zuruecknehmen — verwerfen oder loeschen (Migration 0029).

Wer im Belegeingang die falsche Datei erwischt — die AGB des Lieferanten
statt seiner Rechnung —, konnte sie bisher nicht mehr loswerden. `beleg` trug
seit 0001 den pauschalen Unveraenderbarkeits-Trigger: kein UPDATE, kein
DELETE, niemals.

Der war strenger als die Regel, die er durchsetzen sollte. § 147 AO schuetzt
**Aufzeichnungen**, und eine Datei wird zur Aufzeichnung, wenn eine Buchung,
ein Anlagegut, eine Abschlussbuchung, ein AfA-Lauf oder eine E-Rechnung auf
sie zeigt.

Worauf diese Tests zielen, ist die Grenze zwischen beidem — und zwar von
beiden Seiten. Ein Test, der nur zeigt, dass Loeschen geht, waere die
gefaehrlichere Haelfte allein.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import beleg_vorschlag as bv  # noqa: E402
from app.services import belege as bd  # noqa: E402
from app.services import buchen as buch  # noqa: E402

# Klein, aber ein echtes PDF: `eigenbeleg_ablegen` und die Typerkennung
# sehen auf die ersten Bytes.
PDF = b"%PDF-1.4\n% Testdatei fuer den Fehlupload\ntrailer<<>>\n%%EOF\n"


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
    email = f"fehlupload-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Fehlupload-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _hochladen(db, mandant_id, benutzer_id, name="agb.pdf", inhalt=None):
    # Der Inhalt muss je Test verschieden sein: `hochladen` gibt bei gleichem
    # Hash den vorhandenen Beleg zurueck, statt einen zweiten anzulegen.
    inhalt = inhalt or PDF.replace(b"Testdatei", sec.secrets.token_hex(8).encode())
    info = bd.hochladen(
        db, mandant_id=mandant_id, inhalt=inhalt, dateiname=name, erfasst_von=benutzer_id
    )
    db.commit()
    return info.id


# ---------------------------------------------------------------------------
# Verwerfen — aus dem Eingang, aber nicht fort
# ---------------------------------------------------------------------------
def test_verworfener_beleg_verschwindet_aus_dem_eingang(db, mandant):
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    assert str(beleg_id) in [e["id"] for e in bv.liste(db, mandant_id)]

    bd.verwerfen(
        db,
        mandant_id=mandant_id,
        beleg_id=beleg_id,
        grund="Das sind die AGB, keine Rechnung",
        benutzer_id=benutzer_id,
    )
    db.commit()
    assert str(beleg_id) not in [e["id"] for e in bv.liste(db, mandant_id)]


def test_verworfener_beleg_bleibt_einzeln_sichtbar_mit_grund(db, mandant):
    """Sonst waere er nicht einmal mehr zurueckzuholen — und der Grund, aus
    dem er fehlt, waere nirgends zu sehen."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    bd.verwerfen(
        db, mandant_id=mandant_id, beleg_id=beleg_id,
        grund="Doppelt hochgeladen", benutzer_id=benutzer_id,
    )
    db.commit()
    assert bv.einzeln(db, mandant_id, beleg_id)["verworfen_grund"] == "Doppelt hochgeladen"


def test_die_liste_mit_verworfenen_zeigt_die_aussortierten(db, mandant):
    """Der Abschnitt „Aussortiert" im Belegeingang lebt davon
    (`GET /belege?verworfene=true`) — ohne ihn gaebe es keinen Knopf zum
    Zurueckholen."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    bd.verwerfen(
        db, mandant_id=mandant_id, beleg_id=beleg_id,
        grund="Angebot, keine Rechnung", benutzer_id=benutzer_id,
    )
    db.commit()
    alle = {e["id"]: e for e in bv.liste(db, mandant_id, mit_verworfenen=True)}
    assert alle[str(beleg_id)]["verworfen_grund"] == "Angebot, keine Rechnung"


def test_verwerfen_ohne_grund_wird_abgewiesen(db, mandant):
    """Ein Beleg, der ohne Begruendung aus dem Arbeitsvorrat verschwindet, ist
    in drei Monaten nicht mehr erklaerbar."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    with pytest.raises(bd.BelegFehler, match="warum"):
        bd.verwerfen(db, mandant_id=mandant_id, beleg_id=beleg_id, grund="   ")


def test_verwerfen_laesst_sich_zuruecknehmen(db, mandant):
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    bd.verwerfen(
        db, mandant_id=mandant_id, beleg_id=beleg_id, grund="Versehen",
        benutzer_id=benutzer_id,
    )
    db.commit()
    bd.verwerfen_zuruecknehmen(
        db, mandant_id=mandant_id, beleg_id=beleg_id, benutzer_id=benutzer_id
    )
    db.commit()
    assert str(beleg_id) in [e["id"] for e in bv.liste(db, mandant_id)]


def test_der_grund_laesst_sich_nicht_umschreiben(db, mandant):
    """`beleg_verworfen` traegt ein UPDATE-Verbot. Zuruecknehmen ja, still
    umdeuten nein — sonst waere die Begruendung nichts wert."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    bd.verwerfen(
        db, mandant_id=mandant_id, beleg_id=beleg_id, grund="Erster Grund",
        benutzer_id=benutzer_id,
    )
    db.commit()
    with pytest.raises((IntegrityError, ProgrammingError)):
        db.execute(
            text("UPDATE beleg_verworfen SET grund = 'anders' WHERE beleg_id = :b"),
            {"b": beleg_id},
        )
        db.commit()
    db.rollback()


# ---------------------------------------------------------------------------
# Loeschen — nur, was keine Aufzeichnung ist
# ---------------------------------------------------------------------------
def test_ungebuchter_fehlupload_laesst_sich_loeschen(db, mandant):
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    bd.endgueltig_loeschen(
        db,
        mandant_id=mandant_id,
        beleg_id=beleg_id,
        grund="Fehlupload: AGB statt Rechnung",
        benutzer_id=benutzer_id,
    )
    db.commit()
    assert db.execute(
        text("SELECT count(*) FROM beleg WHERE id = :i"), {"i": beleg_id}
    ).scalar() == 0


def test_das_loeschen_bleibt_im_protokoll_stehen(db, mandant):
    """Ohne diesen Eintrag waere „ich habe die Rechnung nie bekommen" von
    „ich habe sie geloescht" nicht zu unterscheiden. `audit_log` ist
    unveraenderbar — der Eintrag ueberlebt die Datei."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    hash_vorher = db.execute(
        text("SELECT datei_hash FROM beleg WHERE id = :i"), {"i": beleg_id}
    ).scalar()

    bd.endgueltig_loeschen(
        db, mandant_id=mandant_id, beleg_id=beleg_id,
        grund="Bild aus der Fotomediathek", benutzer_id=benutzer_id,
    )
    db.commit()

    eintrag = db.execute(
        text(
            "SELECT payload FROM audit_log WHERE aktion = 'BELEG_GELOESCHT'"
            " AND objekt_id = :i"
        ),
        {"i": beleg_id},
    ).scalar()
    assert eintrag is not None, "Das Loeschen wurde nicht protokolliert"
    assert eintrag["grund"] == "Bild aus der Fotomediathek"
    # Der Hash ist die Stelle, an der sich spaeter nachweisen laesst, WELCHE
    # Datei fort ist. Er steht nur noch hier.
    assert eintrag["datei_hash"] == hash_vorher


def test_ein_gebuchter_beleg_laesst_sich_nicht_loeschen(db, mandant):
    """Die andere Haelfte, und die wichtigere. Die Ablehnung kommt aus dem
    Trigger und ist in ganzen Saetzen geschrieben — der Dienst reicht sie
    durch, statt sie durch eigene Worte zu ersetzen."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id, name="rechnung.pdf")
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="9", datum=date(2026, 3, 1),
        buchungstext="Mit Beleg", beleg_id=beleg_id,
    )
    db.commit()

    with pytest.raises(bd.BelegFehler, match="aufzubewahren"):
        bd.endgueltig_loeschen(
            db, mandant_id=mandant_id, beleg_id=beleg_id, grund="Versuch",
            benutzer_id=benutzer_id,
        )
    db.rollback()
    assert db.execute(
        text("SELECT count(*) FROM beleg WHERE id = :i"), {"i": beleg_id}
    ).scalar() == 1


def test_die_ablehnung_nennt_den_ausweg(db, mandant):
    """Ein „geht nicht" ohne Alternative ist eine Sackgasse. Der gebuchte
    Beleg laesst sich immer noch aus dem Eingang nehmen."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id, name="rechnung.pdf")
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="9", datum=date(2026, 3, 2),
        buchungstext="Mit Beleg", beleg_id=beleg_id,
    )
    db.commit()
    with pytest.raises(bd.BelegFehler, match="Belegeingang"):
        bd.endgueltig_loeschen(
            db, mandant_id=mandant_id, beleg_id=beleg_id, grund="Versuch",
            benutzer_id=benutzer_id,
        )
    db.rollback()

    # Und der Ausweg muss wirklich gangbar sein.
    bd.verwerfen(
        db, mandant_id=mandant_id, beleg_id=beleg_id,
        grund="Gebucht, gehoert nicht mehr in den Eingang", benutzer_id=benutzer_id,
    )
    db.commit()
    assert str(beleg_id) not in [e["id"] for e in bv.liste(db, mandant_id)]


def test_loeschen_ohne_grund_wird_abgewiesen(db, mandant):
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    with pytest.raises(bd.BelegFehler, match="Grund"):
        bd.endgueltig_loeschen(
            db, mandant_id=mandant_id, beleg_id=beleg_id, grund="",
            benutzer_id=benutzer_id,
        )
    db.rollback()


def test_ein_fremder_beleg_laesst_sich_nicht_loeschen(db, mandant):
    """Mandantentrennung. Die Abfrage filtert auf `mandant_id` — ohne diesen
    Test waere das eine Behauptung im Quelltext."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    # Eigener Benutzer: Ein Konto traegt genau einen Mandanten.
    zweiter = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": f"fremd-{sec.secrets.token_hex(6)}@example.de"},
    ).scalar_one()
    fremder = buch.mandant_anlegen(db, zweiter, "Anderer Mandant", None, 2026)
    db.commit()
    with pytest.raises(bd.BelegFehler, match="gibt es nicht"):
        bd.endgueltig_loeschen(
            db, mandant_id=fremder, beleg_id=beleg_id, grund="Versuch",
            benutzer_id=benutzer_id,
        )
    db.rollback()


# ---------------------------------------------------------------------------
# Die Lesart faellt mit dem Beleg — aber nicht ohne ihn
# ---------------------------------------------------------------------------
def test_die_lesart_geht_mit(db, mandant):
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    bv.nachlesen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=beleg_id)
    db.commit()
    assert db.execute(
        text("SELECT count(*) FROM beleg_extraktion WHERE beleg_id = :i"),
        {"i": beleg_id},
    ).scalar() > 0

    bd.endgueltig_loeschen(
        db, mandant_id=mandant_id, beleg_id=beleg_id, grund="Fehlupload",
        benutzer_id=benutzer_id,
    )
    db.commit()
    assert db.execute(
        text("SELECT count(*) FROM beleg_extraktion WHERE beleg_id = :i"),
        {"i": beleg_id},
    ).scalar() == 0


def test_die_lesart_allein_laesst_sich_nicht_loeschen(db, mandant):
    """Sie ist der Nachweis, woher die uebernommenen Werte stammen (B-07).
    Solange der Beleg da ist, bleibt sie."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    bv.nachlesen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=beleg_id)
    db.commit()
    with pytest.raises((IntegrityError, ProgrammingError), match="Nachweis"):
        db.execute(
            text("DELETE FROM beleg_extraktion WHERE beleg_id = :i"), {"i": beleg_id}
        )
        db.commit()
    db.rollback()


def test_ein_beleg_laesst_sich_weiterhin_nicht_aendern(db, mandant):
    """Was gelockert wurde, ist das Loeschen — nicht das Aendern. Was ueber
    einen Beleg bekannt wird, gehoert in `beleg_extraktion`."""
    benutzer_id, mandant_id = mandant
    beleg_id = _hochladen(db, mandant_id, benutzer_id)
    with pytest.raises((IntegrityError, ProgrammingError), match="unveraenderbar"):
        db.execute(
            text("UPDATE beleg SET typ = 'SONSTIGE' WHERE id = :i"), {"i": beleg_id}
        )
        db.commit()
    db.rollback()

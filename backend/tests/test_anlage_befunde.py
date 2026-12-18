"""Tests zu den Befunden der adversarialen Pruefung von 0010.

Jeder Test hier haelt genau einen bestaetigten Befund fest. Sie stehen
absichtlich getrennt von test_anlage.py: Wer spaeter etwas an der
Abschreibung aendert, soll auf einen Blick sehen, welche Faelle schon einmal
falsch waren.
"""
from __future__ import annotations

import os
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import anlage as anl  # noqa: E402
from app.services import auswertung as bwa_dienst  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import storno as storno_dienst  # noqa: E402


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
    email = f"befund-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Befund-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _laptop(db, mandant, **abweichung):
    benutzer_id, mandant_id = mandant
    argumente = dict(
        bezeichnung="Laptop",
        anschaffungsdatum=date(2026, 1, 1),
        ak_netto=Decimal("1200.00"),
        methode="LINEAR",
        nutzungsdauer_jahre=3,
        anlagekonto="0420",
    )
    argumente.update(abweichung)
    return anl.anlegen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, **argumente)


# ---------------------------------------------------------------------------
# Befund: Storno lief ins Leere
# ---------------------------------------------------------------------------
def test_storno_der_afa_raeumt_verzeichnis_und_gibt_das_jahr_frei(db, mandant):
    """Der schwerste Befund. Vorher zeigte das Verzeichnis nach dem Storno
    weiter 400 € Abschreibung, die BWA dagegen 0 € — und das Jahr blieb durch
    das UNIQUE dauerhaft belegt, sodass die Korrektur unmoeglich war."""
    benutzer_id, mandant_id = mandant
    _laptop(db, mandant)
    db.commit()

    lauf = anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()
    assert lauf["summe"] == "400.00"

    storno_dienst.stornieren(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        buchung_id=uuid.UUID(lauf["buchungen"][0]["buchung_id"]),
        grund="falsches Aufwandskonto",
    )
    db.commit()

    v = anl.verzeichnis(db, mandant_id)[0]
    assert v["kumulierte_afa"] == "0.00", "Die stornierte AfA darf nicht weiterleben"
    assert v["restbuchwert"] == "1200.00"

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=12)
    zeile = [z for z in a.zeilen if z.schluessel == "ABSCHREIBUNG"]
    assert not zeile or zeile[0].kumuliert == Decimal("0.00"), (
        "Verzeichnis und BWA muessen dasselbe sagen"
    )

    erneut = anl.afa_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026
    )
    db.commit()
    assert erneut["anzahl"] == 1, "Nach dem Storno muss das Jahr wieder buchbar sein"
    assert anl.verzeichnis(db, mandant_id)[0]["kumulierte_afa"] == "400.00"


def test_afa_lauf_ist_unveraenderbar(db, mandant):
    """afa_lauf war die schwaechere Wahrheit: die Buchung unveraenderbar, die
    Zeile daneben per UPDATE beliebig aenderbar."""
    benutzer_id, mandant_id = mandant
    _laptop(db, mandant)
    db.commit()
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()

    with pytest.raises(Exception, match="GoBD|unveraenderbar|unveränderbar"):
        db.execute(text("UPDATE afa_lauf SET betrag = 1"))
        db.flush()
    db.rollback()


# ---------------------------------------------------------------------------
# Befund: AfA nur im Gruendungsjahr
# ---------------------------------------------------------------------------
def test_abschreibung_laeuft_ueber_alle_jahre_der_nutzungsdauer(db, mandant):
    """Vorher scheiterte jeder Lauf ab dem zweiten Jahr, weil nie ein
    Wirtschaftsjahr angelegt wurde — ein Laptop kam nie ueber Jahr eins
    hinaus."""
    benutzer_id, mandant_id = mandant
    _laptop(db, mandant)
    db.commit()

    for jahr in (2026, 2027, 2028):
        r = anl.afa_buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=jahr
        )
        db.commit()
        assert r["anzahl"] == 1, f"AfA {jahr} muss buchbar sein"

    v = anl.verzeichnis(db, mandant_id)[0]
    assert v["kumulierte_afa"] == "1200.00"
    assert v["restbuchwert"] == "0.00", "Nach drei Jahren ist das Geraet abgeschrieben"

    jahre = db.execute(
        text("SELECT jahr FROM wirtschaftsjahr WHERE mandant_id = :m ORDER BY jahr"),
        {"m": mandant_id},
    ).scalars().all()
    assert jahre == [2026, 2027, 2028]


def test_jedes_jahr_beginnt_bei_belegnummer_eins(db, mandant):
    """Ein automatisch angelegtes Wirtschaftsjahr braucht seinen eigenen
    Nummernkreis, sonst laufen die Belegnummern ueber den Jahreswechsel."""
    benutzer_id, mandant_id = mandant
    _laptop(db, mandant)
    db.commit()
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2027)
    db.commit()

    nummern = db.execute(
        text(
            "SELECT EXTRACT(YEAR FROM buchungsdatum)::int, beleg_nr FROM buchung"
            " WHERE mandant_id = :m ORDER BY buchungsdatum"
        ),
        {"m": mandant_id},
    ).all()
    assert nummern == [(2026, 1), (2027, 1)]


# ---------------------------------------------------------------------------
# Befund: Abgang kuerzte auch nicht monatsgenaue Methoden
# ---------------------------------------------------------------------------
def test_abgang_kuerzt_den_sammelposten_nicht_monatsweise():
    """Der Sammelposten kennt keine Monatsanteile — weder am Anfang noch am
    Ende. Vorher lieferte das Abgangsjahr 100,00 statt 200,00."""
    p = anl.plan_berechnen(
        ak_netto=Decimal("1000.00"),
        anschaffungsdatum=date(2026, 2, 1),
        nutzungsdauer_jahre=None,
        pro_rata=False,
        dauer_jahre=5,
        abgang_datum=date(2027, 6, 30),
    )
    assert [(a.jahr, a.betrag) for a in p] == [
        (2026, Decimal("200.00")),
        (2027, Decimal("200.00")),
    ]
    assert p[-1].restbuchwert == Decimal("600.00")


def test_abgang_im_anschaffungsjahr_bei_nicht_monatsgenauer_methode():
    """Vorher wurden aus 200,00 ganze 16,67 — ein Zwoelftel des Fuenftels."""
    p = anl.plan_berechnen(
        ak_netto=Decimal("1000.00"),
        anschaffungsdatum=date(2026, 5, 1),
        nutzungsdauer_jahre=None,
        pro_rata=False,
        dauer_jahre=5,
        abgang_datum=date(2026, 5, 31),
    )
    assert p[0].betrag == Decimal("200.00")


def test_abgang_im_anschaffungsmonat_bei_linearer_afa():
    """Ein Monat ist ein Monat, auch wenn Kauf und Abgang zusammenfallen."""
    p = anl.plan_berechnen(
        ak_netto=Decimal("1200.00"),
        anschaffungsdatum=date(2026, 6, 10),
        nutzungsdauer_jahre=3,
        pro_rata=True,
        dauer_jahre=None,
        abgang_datum=date(2026, 6, 20),
    )
    assert len(p) == 1
    assert p[0].monate == 1
    assert p[0].betrag == Decimal("33.33")


# ---------------------------------------------------------------------------
# Befund: Mandantentrennung und Methodenpruefung
# ---------------------------------------------------------------------------
def test_fremder_beleg_wird_abgewiesen(db, mandant):
    """Ohne die Pruefung landet die Fehlverknuepfung im AfA-Lauf in einer
    unveraenderbaren Buchung."""
    benutzer_id, mandant_id = mandant
    fremder_benutzer = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e,'x') RETURNING id"),
        {"e": f"fremd-{sec.secrets.token_hex(6)}@example.de"},
    ).scalar_one()
    fremder_mandant = buch.mandant_anlegen(db, fremder_benutzer, "Fremd", None, 2026)
    fremder_beleg = db.execute(
        text(
            "INSERT INTO beleg (mandant_id, datei_hash, original_datei, typ,"
            " aufbewahrungsklasse) VALUES (:m, :h, 'x', 'PDF', 'BELEG_8J') RETURNING id"
        ),
        {"m": fremder_mandant, "h": sec.secrets.token_hex(32)},
    ).scalar_one()
    db.commit()

    with pytest.raises(buch.BuchungsFehler, match="gehört nicht zu diesem Mandanten"):
        anl.anlegen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            bezeichnung="Laptop",
            anschaffungsdatum=date(2026, 1, 1),
            ak_netto=Decimal("1200.00"),
            methode="LINEAR",
            nutzungsdauer_jahre=3,
            anlagekonto="0420",
            beleg_id=fremder_beleg,
        )
    db.rollback()


def test_unpassende_methode_wird_abgewiesen(db, mandant):
    """Ein Geraet fuer 5.000 Euro als geringwertiges Wirtschaftsgut zu
    erfassen und voll abzusetzen, muss die App verhindern — sonst ist die
    Fallunterscheidung nur eine Anzeige."""
    benutzer_id, mandant_id = mandant
    with pytest.raises(buch.BuchungsFehler, match="nicht zulässig"):
        anl.anlegen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            bezeichnung="Teure Maschine",
            anschaffungsdatum=date(2026, 1, 1),
            ak_netto=Decimal("5000.00"),
            methode="GWG",
            nutzungsdauer_jahre=None,
        )
    db.rollback()


def test_freiwillig_linear_bleibt_erlaubt(db, mandant):
    """Die Pruefung darf das Wahlrecht nicht wegnehmen: Wer ein GWG lieber
    ueber die Nutzungsdauer abschreibt, darf das."""
    benutzer_id, mandant_id = mandant
    gut_id = anl.anlegen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        bezeichnung="Bürostuhl",
        anschaffungsdatum=date(2026, 1, 1),
        ak_netto=Decimal("600.00"),
        methode="LINEAR",
        nutzungsdauer_jahre=13,
        anlagekonto="0420",
    )
    db.commit()
    assert gut_id is not None


# ---------------------------------------------------------------------------
# Befund: Vorbehalt erreichte nur den Methodenvorschlag
# ---------------------------------------------------------------------------
def test_plan_und_lauf_nennen_den_vorbehalt(db, mandant):
    """Wer ein bestehendes Anlagegut oeffnet oder den Jahreslauf startet, sah
    Betraege und Paragraphen ohne jeden Hinweis darauf, dass die zugrunde
    liegenden Werte ungeprueft sind."""
    benutzer_id, mandant_id = mandant
    gut_id = _laptop(db, mandant)
    db.commit()

    p = anl.plan(db, mandant_id=mandant_id, anlagegut_id=gut_id)
    assert p["verifiziert"] is False
    assert any("amtliche Quelle" in h for h in p["hinweise"])

    r = anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()
    assert any("amtliche Quelle" in h for h in r["hinweise"])
    assert any("Storno" in h for h in r["hinweise"]), (
        "Vor unveraenderbaren Buchungen gehoert der Korrekturweg genannt"
    )

    assert anl.verzeichnis(db, mandant_id)[0]["verifiziert"] is False


def test_wahlrecht_wird_als_zu_pruefen_gekennzeichnet(db, mandant):
    """Die Aussage, das Wahlrecht gelte einheitlich fuer alle Gueter eines
    Jahres, stand als harte Rechtsbehauptung da — und die App haelt sie
    selbst nicht ein."""
    _, mandant_id = mandant
    v = anl.methode_vorschlagen(
        db, netto=Decimal("600.00"), anschaffungsdatum=date(2026, 5, 1)
    )
    text_alle = " ".join(v.hinweise)
    assert "Zu prüfen" in text_alle
    assert "erzwingt das nicht" in text_alle, (
        "Die App muss sagen, dass sie die Regel nicht durchsetzt"
    )

"""Das naechtliche Zuruecksetzen der oeffentlichen Demo (DEMO-02).

Zwei Befunde aus dem Sicherheits-Audit vom 29.11.2026:

1. Die Loeschliste war aelter als das Schema. Ein einziger Eintrag in einer
   vergessenen Tabelle (Bewirtung, Geschenk, Wertabgabe, ...) haette jeden
   weiteren Nachtlauf am Fremdschluessel scheitern lassen.
2. Der Mandant wurde nur am Namen erkannt. Den Namen kann ein Besucher der
   Demo aendern — danach fand der Nachtlauf nichts mehr.

Die ersten Tests vergleichen die handgepflegten Listen mit dem Katalog der
Datenbank. Sie schlagen an, sobald eine Migration eine Tabelle oder einen
Trigger hinzufuegt und hier niemand nachzieht.

Alle Tests arbeiten mit eigenem Praefix und eigener Domain, damit sie keine
fremden Demo-Mandanten der Testdatenbank loeschen.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url
from speicherarchiv import archiv  # noqa: F401 — Fixture

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.seed import demo_daten  # noqa: E402
from app.services import abschluss, abzug, bank_regel, buchen, est_posten  # noqa: E402
from app.services import belege, mandant as mandant_dienst, wertabgabe  # noqa: E402

PDF = b"%PDF-1.4\n% Testdatei fuer den Demo-Reset\ntrailer<<>>\n%%EOF\n"
GELISTET = [tabelle for tabelle, _ in demo_daten.LOESCH_REIHENFOLGE]
TAG = date(2026, 3, 15)


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    s = sessionmaker(bind=motor, expire_on_commit=False, future=True)()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def demo(db, archiv, monkeypatch):  # noqa: F811
    """Ein Demo-Mandant, wie ihn das Seeding anlegt — mit eigener Kennung."""
    kennung = sec.secrets.token_hex(6)
    monkeypatch.setenv("FIBUKLAR_UMGEBUNG", "test")
    monkeypatch.setenv("DEMO_KENNUNG", kennung)
    monkeypatch.setattr(demo_daten, "DEMO_PRAEFIX", f"Demo-{kennung} — ")
    monkeypatch.setattr(demo_daten, "DEMO_DOMAIN", f"{kennung}.example.de")
    email = demo_daten.demo_email()
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buchen.mandant_anlegen(
        db, benutzer_id, f"{demo_daten.DEMO_PRAEFIX}Medienbüro", None, 2026
    )
    db.commit()
    return benutzer_id, mandant_id, email


def _weg(db, mandant_id, email) -> bool:
    db.rollback()
    return not db.execute(
        text(
            "SELECT (SELECT count(*) FROM mandant WHERE id = :m)"
            "     + (SELECT count(*) FROM benutzer WHERE email = :e)"
        ),
        {"m": mandant_id, "e": email},
    ).scalar_one()


# ---------------------------------------------------------------------------
# 1 — die Listen gegen den Katalog
# ---------------------------------------------------------------------------
def test_jede_tabelle_mit_bremsendem_fremdschluessel_steht_in_der_liste(db):
    """RESTRICT und NO ACTION halten die Loeschung an. Was per CASCADE oder
    SET NULL mitgeht, darf fehlen."""
    ziele = set(GELISTET) | {"mandant", "benutzer"}
    zeilen = db.execute(
        text(
            "SELECT conrelid::regclass::text, confrelid::regclass::text"
            "  FROM pg_constraint WHERE contype = 'f' AND confdeltype IN ('a', 'r')"
        )
    ).all()
    fehlend = {
        kind for kind, eltern in zeilen
        if eltern in ziele and kind not in ziele
    }
    assert not fehlend, f"In LOESCH_REIHENFOLGE fehlen: {sorted(fehlend)}"


def test_jede_tabelle_mit_mandant_id_steht_in_der_liste(db):
    """Auch ohne Fremdschluessel: Was einem Mandanten gehoert, muss mit weg."""
    tabellen = db.execute(
        text(
            "SELECT c.table_name FROM information_schema.columns c"
            "  JOIN pg_tables t ON t.schemaname = c.table_schema"
            "                  AND t.tablename = c.table_name"
            " WHERE c.table_schema = 'public' AND c.column_name = 'mandant_id'"
        )
    ).scalars().all()
    fehlend = set(tabellen) - set(GELISTET) - {"benutzer"}
    assert not fehlend, f"In LOESCH_REIHENFOLGE fehlen: {sorted(fehlend)}"


def test_kinder_werden_vor_ihren_eltern_geloescht(db):
    letzte = {t: i for i, t in enumerate(GELISTET)}
    zeilen = db.execute(
        text(
            "SELECT conrelid::regclass::text, confrelid::regclass::text"
            "  FROM pg_constraint WHERE contype = 'f' AND confdeltype IN ('a', 'r')"
        )
    ).all()
    for kind, eltern in zeilen:
        if kind != eltern and kind in letzte and eltern in letzte:
            assert letzte[kind] < letzte[eltern], f"{kind} muss vor {eltern} stehen"


def test_jeder_loeschtrigger_einer_betroffenen_tabelle_wird_abgeschaltet(db):
    """Alle hier behandelten Trigger stehen auf ALWAYS ('A'), und so werden sie
    auch wieder eingeschaltet. Ein Trigger in anderem Zustand braeuchte einen
    eigenen Rueckweg — deshalb wird der Zustand mitgeprueft."""
    # Auch Tabellen, die per CASCADE geleert werden, koennen Trigger tragen.
    betroffen = set(GELISTET)
    kanten = db.execute(
        text(
            "SELECT conrelid::regclass::text, confrelid::regclass::text"
            "  FROM pg_constraint WHERE contype = 'f' AND confdeltype = 'c'"
        )
    ).all()
    betroffen |= {kind for kind, eltern in kanten if eltern in betroffen}
    zeilen = db.execute(
        text(
            "SELECT tgrelid::regclass::text, tgname, tgenabled::text FROM pg_trigger"
            " WHERE NOT tgisinternal AND (tgtype::int & 8) <> 0"  # 8 = DELETE
        )
    ).all()
    noetig = {(t, n) for t, n, _ in zeilen if t in betroffen}
    assert noetig == set(demo_daten.TRIGGER)
    assert {z for t, _, z in zeilen if t in betroffen} == {"A"}


# ---------------------------------------------------------------------------
# 2 — der Ablauf mit Daten, wie Besucher sie anlegen
# ---------------------------------------------------------------------------
def _bewirtung(db, b, m):
    abzug.bewirtung_buchen(
        db, mandant_id=m, benutzer_id=b, brutto=Decimal("119.00"), datum=TAG,
        anlass_art="GESCHAEFTLICH", zahlungsweg="1200",
        nachweis=abzug.Nachweis(
            ort="Ratskeller Musterstadt", teilnehmer="A. Kunde (Kunde GmbH), B. Muster",
            anlass="Abstimmung Projektangebot Webshop 2026",
        ),
    )


def _geschenk(db, b, m):
    abzug.geschenk_buchen(
        db, mandant_id=m, benutzer_id=b, empfaenger="Kunde GmbH",
        brutto=Decimal("47.60"), datum=TAG, zahlungsweg="1200",
    )


def _wertabgabe(db, b, m):
    wertabgabe.buchen_wertabgabe(
        db, mandant_id=m, benutzer_id=b, art="WARENENTNAHME_19", datum=TAG,
        betrag=Decimal("100.00"), eingabeart="NETTO", beschreibung="Eigenbedarf",
    )


def _pauschale(db, b, m):
    abschluss.buchen_pauschale(
        db, mandant_id=m, benutzer_id=b, art="HOMEOFFICE_TAGESPAUSCHALE",
        jahr=2026, tage=10,
    )


def _bank_regel(db, b, m):
    bank_regel.anlegen(
        db, mandant_id=m, benutzer_id=b, muster="beispielanbieter", richtung="AUSGABE",
        aktion="KATEGORIE", kategorie_schluessel="reparatur", steuerschluessel="9",
    )


def _est_posten(db, b, m):
    est_posten.zuordnen(
        db, mandant_id=m, benutzer_id=b, jahr=2026,
        ziel="WERBUNGSKOSTEN_NICHTSELBSTAENDIG", bezeichnung="Fachbuch",
        betrag=Decimal("29.90"),
    )


def _est_nachweis(db, b, m):
    beleg_id = belege.hochladen(
        db, mandant_id=m, inhalt=PDF, dateiname="nachweis.pdf", erfasst_von=b,
    ).id
    est_posten.nachweis_anlegen(
        db, mandant_id=m, benutzer_id=b, jahr=2026,
        ziel="WERBUNGSKOSTEN_NICHTSELBSTAENDIG", bezeichnung="Bescheinigung",
        beleg_id=beleg_id,
    )


EINTRAEGE = {
    "bewirtung": _bewirtung,
    "geschenk": _geschenk,
    "wertabgabe": _wertabgabe,
    "abschlussbuchung": _pauschale,
    "bank_regel": _bank_regel,
    "est_posten": _est_posten,
    "est_nachweis": _est_nachweis,
}


@pytest.mark.parametrize("tabelle", sorted(EINTRAEGE))
def test_zuruecksetzen_gelingt_mit_einem_eintrag(db, demo, tabelle):
    benutzer_id, mandant_id, email = demo
    EINTRAEGE[tabelle](db, benutzer_id, mandant_id)
    db.commit()
    assert db.execute(
        text(f"SELECT count(*) FROM {tabelle} WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar_one() == 1, "Der Test legt den Eintrag gar nicht an"

    assert demo_daten.zuruecksetzen(db) == 1
    assert _weg(db, mandant_id, email)


def test_zuruecksetzen_findet_den_umbenannten_mandanten(db, demo):
    benutzer_id, mandant_id, email = demo
    mandant_dienst.stammdaten_setzen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, name="Testbetrieb",
        rechtsform=None, steuernummer=None, ust_id=None,
    )
    db.commit()

    assert demo_daten.zuruecksetzen(db) == 1
    assert _weg(db, mandant_id, email)


def test_konto_ohne_mandanten_wird_trotzdem_geraeumt(db, demo):
    """Bricht ein Seeding zwischen Konto und Mandant ab, stuende das Konto dem
    naechsten Lauf sonst im Weg (eindeutige E-Mail)."""
    benutzer_id, mandant_id, email = demo
    demo_daten.zuruecksetzen(db)
    db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x')"), {"e": email}
    )
    db.commit()

    assert demo_daten.zuruecksetzen(db) == 0
    assert _weg(db, mandant_id, email)


def test_fremder_mandant_bleibt_stehen(db, demo):
    """Gegenprobe: Wer weder Praefix noch Demo-Konto hat, wird nicht angefasst."""
    fremd_email = f"fremd-{sec.secrets.token_hex(6)}@example.de"
    b = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": fremd_email},
    ).scalar_one()
    fremd = buchen.mandant_anlegen(db, b, "Echter Betrieb", None, 2026)
    _bewirtung(db, b, fremd)
    db.commit()

    demo_daten.zuruecksetzen(db)

    assert db.execute(
        text("SELECT count(*) FROM bewirtung WHERE mandant_id = :m"), {"m": fremd}
    ).scalar_one() == 1


def test_ohne_kennung_zaehlt_nur_der_name(db, demo, monkeypatch):
    """Ohne DEMO_KENNUNG gibt es kein festes Konto, an dem man erkennen duerfte."""
    benutzer_id, mandant_id, email = demo
    db.execute(
        text("UPDATE mandant SET name = 'Testbetrieb' WHERE id = :m"), {"m": mandant_id}
    )
    db.commit()
    monkeypatch.delenv("DEMO_KENNUNG")

    assert demo_daten.zuruecksetzen(db) == 0
    assert not _weg(db, mandant_id, email)


# ---------------------------------------------------------------------------
# 3 — Rueckweg
# ---------------------------------------------------------------------------
def _triggerzustand(db):
    return {
        (t, n): z for t, n, z in db.execute(
            text(
                "SELECT tgrelid::regclass::text, tgname, tgenabled::text"
                "  FROM pg_trigger WHERE NOT tgisinternal"
            )
        )
    }


def test_nach_dem_lauf_sind_alle_trigger_wieder_always(db, demo):
    vorher = _triggerzustand(db)
    demo_daten.zuruecksetzen(db)
    assert _triggerzustand(db) == vorher


def test_scheitert_die_loeschung_bleibt_alles_wie_es_war(db, demo, monkeypatch):
    """Der eigentliche Fehler muss ankommen (frueher verdeckte ihn das
    Wiedereinschalten in der abgebrochenen Transaktion), und es darf weder
    etwas geloescht noch ein Trigger aus sein."""
    _, mandant_id, email = demo
    vorher = _triggerzustand(db)
    monkeypatch.setattr(
        demo_daten, "LOESCH_REIHENFOLGE",
        [(t, b) for t, b in demo_daten.LOESCH_REIHENFOLGE if t != "wirtschaftsjahr"],
    )
    with pytest.raises(Exception, match="wirtschaftsjahr"):
        demo_daten.zuruecksetzen(db)
    assert not _weg(db, mandant_id, email)
    assert _triggerzustand(db) == vorher

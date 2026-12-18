"""Zwei Vorgaenge zur selben Zeit (AUDIT-01, Befunde 6 bis 8).

Jede Regel „das gibt es nur einmal" wurde mit einer Abfrage geprueft und danach
gebucht. Zwei gleichzeitige Anfragen kamen beide an der Abfrage vorbei, und
Buchungen sind unveraenderbar: Das Ergebnis liesse sich nur noch stornieren —
und ein doppeltes Storno nicht einmal das.

Aufbau: Die erste Sitzung fuehrt ihren Vorgang aus und haelt die Transaktion
offen. Die zweite laeuft in einem Thread. Sie muss WARTEN (sonst saehe sie die
erste nicht) und nach deren Commit abgewiesen werden.
"""
from __future__ import annotations

import os
import threading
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
from app.services import abschluss, anlage, belege, buchen, storno  # noqa: E402

PDF = b"%PDF-1.4\n% Testdatei fuer Gleichzeitigkeit\ntrailer<<>>\n%%EOF\n"
TAG = date(2026, 3, 15)


@pytest.fixture()
def sitzung():
    motor = create_engine(sqlalchemy_url(), future=True)
    fabrik = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    offene = []

    def neu():
        s = fabrik()
        offene.append(s)
        return s

    yield neu
    for s in offene:
        s.rollback()
        s.close()
    motor.dispose()


@pytest.fixture()
def mandant(sitzung):
    db = sitzung()
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": f"gleichzeitig-{sec.secrets.token_hex(6)}@example.de"},
    ).scalar_one()
    mandant_id = buchen.mandant_anlegen(db, benutzer_id, "Gleichzeitig-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _buche(db, mandant, beleg_id=None):
    benutzer_id, mandant_id = mandant
    return buchen.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, soll_konto="4930",
        haben_konto="1200", brutto=Decimal("119.00"), steuerschluessel="9",
        datum=TAG, buchungstext="Bürobedarf", beleg_id=beleg_id,
    ).buchung_id


def _nebeneinander(sitzung, erster, zweiter):
    """Fuehrt `erster` aus, haelt ihn offen, startet `zweiter`, schliesst ab.

    Liefert (Ergebnis des ersten, hat der zweite gewartet, Fehler des zweiten).
    """
    a, b = sitzung(), sitzung()
    ergebnis = erster(a)
    fehler: list[BaseException | None] = []

    def lauf():
        try:
            zweiter(b)
            b.commit()
            fehler.append(None)
        except BaseException as f:  # noqa: BLE001 — wird im Test ausgewertet
            b.rollback()
            fehler.append(f)

    faden = threading.Thread(target=lauf, daemon=True)
    faden.start()
    faden.join(1.5)
    gewartet = faden.is_alive()
    a.commit()
    faden.join(30)
    assert not faden.is_alive(), "Die zweite Sitzung haengt"
    return ergebnis, gewartet, fehler[0]


# ---------------------------------------------------------------------------
# Befund 6 — Storno
# ---------------------------------------------------------------------------
def _storniere(mandant, buchung_id):
    benutzer_id, mandant_id = mandant
    return lambda db: storno.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=buchung_id, grund="Falscher Betrag",
    )


def test_zwei_gleichzeitige_stornos_ergeben_eine_gegenbuchung(sitzung, mandant):
    db = sitzung()
    buchung_id = _buche(db, mandant)
    db.commit()

    tun = _storniere(mandant, buchung_id)
    _, gewartet, fehler = _nebeneinander(sitzung, tun, tun)

    assert db.execute(
        text("SELECT count(*) FROM buchung WHERE stornobuchung_von_id = :b"),
        {"b": buchung_id},
    ).scalar_one() == 1
    assert gewartet
    assert isinstance(fehler, buchen.BuchungsFehler) and "bereits storniert" in str(fehler)


def test_stornos_verschiedener_buchungen_gehen_beide_durch(sitzung, mandant):
    """Gegenprobe: Die Sperre gilt je Buchung, nicht fuer alle Stornos."""
    db = sitzung()
    eins, zwei = _buche(db, mandant), _buche(db, mandant)
    db.commit()
    _, _, fehler = _nebeneinander(
        sitzung, _storniere(mandant, eins), _storniere(mandant, zwei)
    )
    assert fehler is None


def test_die_datenbank_laesst_nur_ein_storno_je_buchung_zu(sitzung):
    """Der Rueckhalt unter der Sperre: auch ein Schreibweg, der sie vergisst,
    kommt nicht zu einer zweiten Gegenbuchung."""
    assert sitzung().execute(
        text(
            "SELECT count(*) FROM pg_index i"
            "  JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]"
            " WHERE i.indrelid = 'buchung'::regclass AND i.indisunique"
            "   AND i.indnatts = 1 AND a.attname = 'stornobuchung_von_id'"
        )
    ).scalar_one() == 1


# ---------------------------------------------------------------------------
# Befund 7 — Beleg loeschen gegen Buchen
# ---------------------------------------------------------------------------
@pytest.fixture()
def beleg(sitzung, mandant, archiv):  # noqa: F811
    db = sitzung()
    beleg_id = belege.hochladen(
        db, mandant_id=mandant[1], inhalt=PDF, dateiname="rechnung.pdf",
        erfasst_von=mandant[0],
    ).id
    db.commit()
    return beleg_id


def _loesche(mandant, beleg_id):
    return lambda db: belege.endgueltig_loeschen(
        db, mandant_id=mandant[1], benutzer_id=mandant[0], beleg_id=beleg_id,
        grund="Doppelt hochgeladen",
    )


def _gueltige_buchung_ohne_beleg(db, mandant_id):
    return db.execute(
        text(
            "SELECT count(*) FROM buchung b WHERE b.mandant_id = :m"
            "   AND b.beleg_id IS NOT NULL"
            "   AND NOT EXISTS (SELECT 1 FROM beleg l WHERE l.id = b.beleg_id)"
        ),
        {"m": mandant_id},
    ).scalar_one()


def test_loeschen_wartet_auf_die_laufende_buchung(sitzung, mandant, beleg, archiv):  # noqa: F811
    _, gewartet, fehler = _nebeneinander(
        sitzung, lambda db: _buche(db, mandant, beleg), _loesche(mandant, beleg)
    )
    db = sitzung()
    assert _gueltige_buchung_ohne_beleg(db, mandant[1]) == 0
    assert gewartet
    assert isinstance(fehler, belege.BelegFehler) and "aufzubewahren" in str(fehler)
    assert archiv.objekte, "Die Datei wurde trotzdem aus dem Archiv geloescht"


def test_buchen_wartet_auf_das_laufende_loeschen(sitzung, mandant, beleg):
    _, gewartet, fehler = _nebeneinander(
        sitzung, _loesche(mandant, beleg), lambda db: _buche(db, mandant, beleg)
    )
    db = sitzung()
    assert _gueltige_buchung_ohne_beleg(db, mandant[1]) == 0
    assert gewartet
    assert isinstance(fehler, buchen.BuchungsFehler)


def test_zwei_buchungen_zum_selben_beleg_warten_nicht_aufeinander_am_beleg(
    sitzung, mandant, beleg
):
    """Gegenprobe: Zwei Teilbuchungen zu einem Beleg sind erlaubt."""
    tun = lambda db: _buche(db, mandant, beleg)  # noqa: E731
    _, _, fehler = _nebeneinander(sitzung, tun, tun)
    assert fehler is None


# ---------------------------------------------------------------------------
# Befund 8 — AfA und Abschlusspauschalen
# ---------------------------------------------------------------------------
@pytest.fixture()
def laptop(sitzung, mandant, archiv):  # noqa: F811
    db = sitzung()
    gut = anlage.anlegen(
        db, mandant_id=mandant[1], benutzer_id=mandant[0], bezeichnung="Laptop",
        anschaffungsdatum=date(2026, 1, 15), ak_netto=Decimal("1200.00"),
        methode="LINEAR", nutzungsdauer_jahre=3, anlagekonto="0420",
        aufwandskonto=None,
    )
    db.commit()
    return gut


def _afa(mandant):
    return lambda db: anlage.afa_buchen(
        db, mandant_id=mandant[1], benutzer_id=mandant[0], jahr=2026
    )


def _laeufe(db, mandant_id):
    return db.execute(
        text(
            "SELECT count(*) FROM afa_lauf l JOIN anlagegut g ON g.id = l.anlagegut_id"
            " WHERE g.mandant_id = :m AND l.jahr = 2026"
        ),
        {"m": mandant_id},
    ).scalar_one()


def test_zwei_gleichzeitige_afa_laeufe_buchen_einmal(sitzung, mandant, laptop):
    _, gewartet, fehler = _nebeneinander(sitzung, _afa(mandant), _afa(mandant))
    assert _laeufe(sitzung(), mandant[1]) == 1
    assert gewartet
    assert fehler is None, "Der zweite Lauf findet nichts Offenes und ist kein Fehler"


def _abgang(mandant, gut):
    return lambda db: anlage.abgang_erfassen(
        db, mandant_id=mandant[1], benutzer_id=mandant[0], anlagegut_id=gut,
        datum=date(2026, 6, 30), grund="VERKAUF",
    )


def test_afa_lauf_und_abgang_gleichzeitig(sitzung, mandant, laptop):
    _, gewartet, fehler = _nebeneinander(sitzung, _afa(mandant), _abgang(mandant, laptop))
    assert _laeufe(sitzung(), mandant[1]) == 1
    assert gewartet
    assert isinstance(fehler, buchen.BuchungsFehler)


def test_zwei_gleichzeitige_abgaenge(sitzung, mandant, laptop):
    tun = _abgang(mandant, laptop)
    _, gewartet, fehler = _nebeneinander(sitzung, tun, tun)
    assert gewartet
    assert isinstance(fehler, buchen.BuchungsFehler) and "ausgeschieden" in str(fehler)


def _pauschale(mandant, art, tage=None):
    return lambda db: abschluss.buchen_pauschale(
        db, mandant_id=mandant[1], benutzer_id=mandant[0], art=art, jahr=2026, tage=tage
    )


@pytest.mark.parametrize("art", ["HOMEOFFICE_TAGESPAUSCHALE", "ARBEITSZIMMER_JAHRESPAUSCHALE"])
def test_pauschalen_gleichzeitig(sitzung, mandant, archiv, art):  # noqa: F811
    """Dieselbe doppelt oder die beiden, die sich ausschliessen."""
    erste = _pauschale(mandant, "HOMEOFFICE_TAGESPAUSCHALE", 100)
    zweite = _pauschale(mandant, art, 100 if art.startswith("HOME") else None)
    _, gewartet, fehler = _nebeneinander(sitzung, erste, zweite)
    assert sitzung().execute(
        text("SELECT count(*) FROM abschlussbuchung WHERE mandant_id = :m"),
        {"m": mandant[1]},
    ).scalar_one() == 1
    assert gewartet
    assert isinstance(fehler, buchen.BuchungsFehler)

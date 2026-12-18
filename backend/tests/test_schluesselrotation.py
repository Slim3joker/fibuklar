"""Der Feldschluessel laesst sich wechseln, ohne die Aufzeichnungen zu verlieren.

`SECURITY.md` Kapitel 12 verlangt je Geheimnis ein dokumentiertes
Rotationsverfahren. Seit Migration 0026 haengen am Feldschluessel die
Bewirtungs- und Geschenknachweise; ohne ihn sind sie vorhanden und unlesbar,
was in einer Betriebspruefung so viel wert ist wie gar nichts.

Worauf diese Tests zielen, ist nicht „laeuft das Skript durch". Es sind die
drei Arten, auf die eine Rotation still misslingen kann:

1. **Ein Feld bleibt auf dem alten Schluessel.** Faellt nicht auf, solange der
   alte Schluessel noch da ist — und ist unwiederbringlich, sobald er
   vernichtet wurde. Dagegen: die Katalogabfrage statt einer Feldliste, der
   Registertest und die Vorpruefung auf unlesbare Felder.

2. **Der Blindindex wandert nicht mit.** Dann findet die Freigrenze des § 4
   Abs. 5 S. 1 Nr. 1 EStG zu jedem Empfaenger keine Vorgeschenke mehr. Das
   erzeugt keinen Fehler, sondern zu niedrige Summen. Dagegen: der Test, der
   nach der Rotation wieder die Kumulierung prueft, nicht nur die Spalte.

3. **Die Rotation laeuft halb durch.** Ein Teil der Geschenke traegt den
   neuen Index, der Rest den alten, und die Kumulierung zerfaellt in zwei
   Gruppen. Dagegen: die eine Transaktion — und der Test, dass ein Abbruch
   nichts hinterlaesst.

Alle Datenbanktests rollen am Ende zurueck. Eine festgeschriebene Rotation
wuerde die gemeinsam genutzte Testdatenbank auf einen Schluessel stellen, den
die uebrigen Tests nicht kennen.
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

from app.core import db as kern_db  # noqa: E402
from app.core import sicherheit as sec  # noqa: E402
from app.services import abzug  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import mandant as mandant_dienst  # noqa: E402
from app.wartung import schluessel_rotieren as rot  # noqa: E402

TAG = date(2026, 3, 15)
EMPFAENGER = "Brennecke-Oyelaran Vertriebs KG"


def _neuer_schluessel() -> str:
    return sec.schluessel_erzeugen()


class _Einstellungen:
    """Ein Ersatz fuer `einstellungen()`, nicht fuer ihren Rueckgabewert.

    `einstellungen()` ist `lru_cache`d. Einen Schluessel in das
    zwischengespeicherte Objekt zu schreiben, bliebe fuer den Rest des
    Testlaufs stehen und verfaelschte alles, was danach kommt.
    """

    def __init__(self, aktuell: str, alt: tuple[str, ...] = ()) -> None:
        self.feld_encryption_key = aktuell
        self.feld_encryption_key_alt = ",".join(alt)
        self.feld_schluessel = [aktuell, *alt]

    def __call__(self) -> _Einstellungen:
        return self


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
    finally:
        # Nie festschreiben: siehe Modulkopf.
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def mandant(db):
    email = f"rotation-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Rotationstest", None, 2026)
    mandant_dienst.setzen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        kleinunternehmer=False,
        ust_verfahren="IST",
        gueltig_ab=date(2026, 1, 1),
        grund="Testaufbau",
        ip=None,
    )
    return benutzer_id, mandant_id


# ---------------------------------------------------------------------------
# Die Krypto-Grundlage
# ---------------------------------------------------------------------------
def test_altschluessel_entschluesselt_weiter(monkeypatch):
    """Ohne diese Eigenschaft waere jede Rotation ein Ausfall: In der Sekunde
    des Schluesselwechsels waere jedes Bestandsfeld unlesbar."""
    alt, neu = _neuer_schluessel(), _neuer_schluessel()

    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(alt))
    geheim = sec.feld_verschluesseln("Ratskeller Musterstadt")

    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu, (alt,)))
    assert sec.feld_entschluesseln(geheim) == "Ratskeller Musterstadt"


def test_neues_feld_nimmt_den_aktuellen_schluessel(monkeypatch):
    """Entschluesselt wird mit jedem, verschluesselt nur mit dem ersten —
    sonst liefe man in eine Rotation, die nie fertig wird."""
    alt, neu = _neuer_schluessel(), _neuer_schluessel()
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu, (alt,)))
    geheim = sec.feld_verschluesseln("frisch")

    # Allein mit dem neuen Schluessel lesbar: Es wurde nicht mit dem alten
    # verschluesselt.
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu))
    assert sec.feld_entschluesseln(geheim) == "frisch"


def test_umschluesseln_loest_sich_vom_altschluessel(monkeypatch):
    alt, neu = _neuer_schluessel(), _neuer_schluessel()
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(alt))
    geheim = sec.feld_verschluesseln("Zsófia Brennecke-Oyelaran")

    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu, (alt,)))
    gewandert = sec.feld_umschluesseln(geheim)

    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu))
    assert sec.feld_entschluesseln(gewandert) == "Zsófia Brennecke-Oyelaran"
    with pytest.raises(RuntimeError, match="keinem bekannten Schluessel"):
        sec.feld_entschluesseln(geheim)


def test_unbrauchbarer_schluessel_nennt_die_stelle_nicht_den_wert(monkeypatch):
    """Ein Schluessel gehoert nicht in eine Fehlermeldung — die Stelle schon,
    sonst sucht man ihn in vier Umgebungsvariablen."""
    gut = _neuer_schluessel()
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(gut, ("kein-schluessel",)))
    with pytest.raises(RuntimeError, match=r"FELD_ENCRYPTION_KEY_ALT\[0\]") as fehler:
        sec.feld_verschluesseln("egal")
    assert "kein-schluessel" not in str(fehler.value)


def test_fingerabdruck_wechselt_mit_dem_schluessel_und_gibt_ihn_nicht_preis(monkeypatch):
    a, b = _neuer_schluessel(), _neuer_schluessel()
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(a))
    erst = sec.schluessel_fingerabdruck()
    assert erst == sec.schluessel_fingerabdruck()  # stabil

    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(b))
    assert sec.schluessel_fingerabdruck() != erst

    # Der Altschluessel in ALT darf den Fingerabdruck nicht veraendern: Er
    # beschreibt den Schluessel, unter dem geschrieben wird.
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(b, (a,)))
    assert sec.schluessel_fingerabdruck() != erst
    assert sec.schluessel_fingerabdruck() == sec.schluessel_fingerabdruck()
    assert a.encode("utf-8") not in erst and b.encode("utf-8") not in erst


# ---------------------------------------------------------------------------
# Das Register der Blindindizes
# ---------------------------------------------------------------------------
def test_jeder_blindindex_ist_eingetragen(db):
    """Eine `_hmac`-Spalte, die in BLINDINDIZES fehlt, bliebe beim Rotieren
    auf dem alten Schluessel stehen und faende ihre Zeilen nicht mehr.

    Der Test fragt den Katalog und nicht eine zweite Liste — genau der Fehler
    aus Migration 0025, wo die handgepflegte Erwartungsliste drei Tabellen
    nicht kannte.
    """
    im_schema = set(rot.hmac_spalten(db.connection()))
    fehlend = sorted(f"{t}.{s}" for t, s in im_schema - set(rot.BLINDINDIZES))
    assert fehlend == [], (
        "Diese Blindindex-Spalten stehen nicht in "
        "wartung/schluessel_rotieren.BLINDINDIZES: " + ", ".join(fehlend)
    )


def test_jede_registrierte_quelle_existiert(db):
    """Die Gegenrichtung: ein Eintrag, dessen `_enc`-Spalte es nicht gibt,
    wuerde beim Lauf auf eine fehlende Spalte zugreifen."""
    vorhanden = set(rot.enc_spalten(db.connection()))
    for (tabelle, spalte), index in rot.BLINDINDIZES.items():
        assert (tabelle, index.quelle) in vorhanden, (
            f"{tabelle}.{spalte} verweist auf {tabelle}.{index.quelle}, "
            "und die Spalte gibt es nicht."
        )


# ---------------------------------------------------------------------------
# Der Lauf gegen die Datenbank
# ---------------------------------------------------------------------------
def test_rotation_traegt_die_geschenke_mit(db, mandant, monkeypatch):
    """Der Kern: Nach der Rotation muss die Freigrenze weiter kumulieren.

    Geprueft wird deshalb nicht die Spalte, sondern die Auskunft — zwei
    Schreibweisen desselben Empfaengers, die eine Gruppe bleiben muessen.
    Faellt der Blindindex bei der Rotation aus, zerfallen sie in zwei, und
    die Freigrenze rechnet zu niedrig.
    """
    benutzer_id, mandant_id = mandant
    alt = sec.einstellungen().feld_encryption_key
    for schreibweise, brutto in ((EMPFAENGER, "11.90"), (EMPFAENGER.upper(), "11.90")):
        abzug.geschenk_buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            empfaenger=schreibweise, brutto=Decimal(brutto), datum=TAG,
            zahlungsweg="1200",
        )
    db.flush()
    (vorher,) = abzug.geschenke_uebersicht(db, mandant_id, 2026)["empfaenger"]
    assert vorher["anzahl"] == 2

    neu = _neuer_schluessel()
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu, (alt,)))
    ergebnis = rot.rotieren(
        db.connection(),
        notiz="Test",
        # Die gemeinsame Testdatenbank traegt Felder aus frueheren Laeufen mit
        # laengst vergessenen Schluesseln. Sie sind nicht Gegenstand dieses
        # Tests; abgewiesen werden sie im Test darunter.
        unlesbare_ueberspringen=True,
    )
    assert ergebnis.umgeschluesselt["geschenk.empfaenger_hmac"] >= 2

    # Jetzt ohne den Altschluessel: Was jetzt noch lesbar ist, liegt wirklich
    # auf dem neuen.
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu))
    (nachher,) = abzug.geschenke_uebersicht(db, mandant_id, 2026)["empfaenger"]
    assert nachher["anzahl"] == 2
    assert nachher["summe_wert"] == vorher["summe_wert"]
    # Dieselbe Schreibweise wie vorher, nicht die zuerst erfasste: Beide
    # Geschenke entstehen hier in einer Transaktion und tragen damit denselben
    # `created_at`; welche von beiden `geschenke_uebersicht` zeigt, entscheidet
    # dann die UUID. Die Zusage dieses Tests ist ohnehin die staerkere — die
    # Rotation aendert die Anzeige nicht.
    assert nachher["empfaenger"] == vorher["empfaenger"]
    assert nachher["empfaenger"] in {EMPFAENGER, EMPFAENGER.upper()}

    # Und die Spalte selbst traegt den Index unter dem neuen Schluessel.
    hmac_roh = db.execute(
        text(
            "SELECT DISTINCT g.empfaenger_hmac FROM geschenk g"
            " WHERE g.mandant_id = :m"
        ),
        {"m": mandant_id},
    ).scalars().all()
    assert [bytes(h) for h in hmac_roh] == [abzug.empfaenger_index(EMPFAENGER)]


def test_unlesbares_feld_bricht_die_rotation_ab(db, mandant, monkeypatch):
    """Stillschweigend ueberspringen waere der teuerste Fehler des ganzen
    Verfahrens: Das Feld bliebe auf dem alten Schluessel und waere nach
    Schritt 5 — Altschluessel vernichten — fuer immer weg."""
    benutzer_id, mandant_id = mandant
    abzug.geschenk_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        empfaenger=EMPFAENGER, brutto=Decimal("11.90"), datum=TAG,
        zahlungsweg="1200",
    )
    db.flush()

    alt = sec.einstellungen().feld_encryption_key
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(_neuer_schluessel(), (alt,)))
    with pytest.raises(rot.RotationsFehler, match="keinem bekannten Schluessel auf"):
        rot.rotieren(db.connection(), notiz="Test")


def test_abbruch_laesst_nichts_halb_rotiert_zurueck(db, mandant, monkeypatch):
    """Eine halb rotierte Geschenktabelle zerfaellt in zwei Empfaengergruppen
    und rechnet die Freigrenze zu niedrig. Der Abbruch muss folgenlos sein."""
    benutzer_id, mandant_id = mandant
    abzug.geschenk_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        empfaenger=EMPFAENGER, brutto=Decimal("11.90"), datum=TAG,
        zahlungsweg="1200",
    )
    db.flush()
    vorher = db.execute(
        text("SELECT empfaenger_hmac FROM geschenk WHERE mandant_id = :m"),
        {"m": mandant_id},
    ).scalar_one()

    alt = sec.einstellungen().feld_encryption_key
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(_neuer_schluessel(), (alt,)))
    with pytest.raises(rot.RotationsFehler):
        rot.rotieren(db.connection(), notiz="Test")

    nachher = db.execute(
        text("SELECT empfaenger_hmac FROM geschenk WHERE mandant_id = :m"),
        {"m": mandant_id},
    ).scalar_one()
    assert bytes(nachher) == bytes(vorher)


def test_rotation_ohne_schluesselwechsel_wird_abgewiesen(db):
    """Ein Lauf auf demselben Schluessel sieht aus wie eine Rotation und ist
    keine. Wer ihn fuer erledigt haelt, haelt ein unveraendertes Geheimnis
    fuer gewechselt."""
    with pytest.raises(rot.RotationsFehler, match="bereits auf diesem Schluessel"):
        rot.rotieren(db.connection(), notiz="Test")


def test_trigger_stehen_nach_der_rotation_wieder_auf_always(db, monkeypatch):
    """`ENABLE TRIGGER` statt `ENABLE ALWAYS TRIGGER` setzt einen Trigger auf
    ORIGIN und macht ihn per `session_replication_role = replica` umgehbar —
    der Fallstrick aus S0.3, an dem schon demo_daten.py haengengeblieben ist.
    """
    alt = sec.einstellungen().feld_encryption_key
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(_neuer_schluessel(), (alt,)))
    rot.rotieren(db.connection(), notiz="Test", unlesbare_ueberspringen=True)

    nicht_always = db.execute(
        text(
            "SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid"
            " WHERE NOT t.tgisinternal AND p.proname = 'fibu_unveraenderbar'"
            " AND t.tgenabled <> 'A'"
        )
    ).scalar()
    assert nicht_always == 0


def test_fingerabdruck_wird_fortgeschrieben(db, monkeypatch):
    alt = sec.einstellungen().feld_encryption_key
    neu = _neuer_schluessel()
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(neu, (alt,)))
    rot.rotieren(db.connection(), notiz="planmaessig", unlesbare_ueberspringen=True)

    zeile = db.execute(
        text("SELECT fingerabdruck, notiz FROM feld_schluessel WHERE id = 1")
    ).one()
    assert bytes(zeile[0]) == sec.schluessel_fingerabdruck()
    assert zeile[1] == "planmaessig"


# ---------------------------------------------------------------------------
# Die Startpruefung
# ---------------------------------------------------------------------------
def test_startpruefung_erkennt_den_unrotierten_schluessel(monkeypatch):
    """Der eigentliche Zweck von Migration 0027. Ohne diese Pruefung liefe die
    Anwendung mit einem neuen Schluessel scheinbar normal weiter und rechnete
    die Geschenk-Freigrenze still falsch."""
    assert kern_db.feldschluessel_stand() == "passt"

    alt = sec.einstellungen().feld_encryption_key
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(_neuer_schluessel(), (alt,)))
    assert kern_db.feldschluessel_stand() == "rotation_offen"


def test_startpruefung_bricht_in_produktion_ab(monkeypatch):
    alt = sec.einstellungen().feld_encryption_key
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(_neuer_schluessel(), (alt,)))
    with pytest.raises(kern_db.SchluesselPasstNicht, match="Freigrenze"):
        kern_db.feldschluessel_pruefen(produktion=True)


def test_startpruefung_warnt_in_der_entwicklung_statt_abzubrechen(monkeypatch):
    """Dieselbe Abstufung wie bei den Rechten aus B-08: Die Entwicklung soll
    weiterlaufen, aber niemand soll sagen koennen, es habe nichts dagestanden.
    """
    alt = sec.einstellungen().feld_encryption_key
    monkeypatch.setattr(sec, "einstellungen", _Einstellungen(_neuer_schluessel(), (alt,)))
    with pytest.warns(UserWarning, match="schluessel_rotieren"):
        assert kern_db.feldschluessel_pruefen(produktion=False) == "rotation_offen"

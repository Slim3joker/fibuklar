"""Die Rechte der Anwendungsrolle — B-08.

Der Anlass: Migration 0013 legt die Rolle `fibuklar_app` an und entzieht ihr
UPDATE und DELETE auf den fuenf Tabellen mit Unveraenderbarkeits-Trigger. Sie
schreibt aber selbst in ihren Docstring, wo die Luecke bleibt:

    „Eine neue Tabelle mit Unveraenderbarkeits-Trigger braucht ihren eigenen
     REVOKE — die Vorgabe hier kennt den Unterschied nicht."

`ALTER DEFAULT PRIVILEGES` vergibt auf **jeder** kuenftigen Tabelle SELECT,
INSERT, UPDATE und DELETE. Wer in Migration 0025 eine unveraenderbare Tabelle
anlegt und den REVOKE vergisst, bekommt keinen Fehler — er bekommt eine
Tabelle, die trotz Trigger auf dem Papier aenderbar ist. Der Trigger greift
zwar; aber die Rechte sagen dann etwas anderes als die Absicht, und beim
naechsten `GRANT ... ON ALL TABLES` gewinnen die Rechte.

Diese Tests machen aus dem Kommentar eine Regel, die rot wird.

Sie pruefen die **Rechtelage**, nicht eine Verbindung. Das ist Absicht: Ob die
Anwendung im Betrieb als eingeschraenkter Benutzer verbindet, entscheidet die
Konfiguration, nicht das Schema — dafuer gibt es die Startpruefung in
`app.core.db.verbindungsrechte_pruefen`. Hier steht die Frage davor: Traegt die
Rolle ueberhaupt die richtigen Rechte, wenn jemand sie benutzt?
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import sessionmaker

from app.core.db import NUR_DELETE_VERBOTEN, NUR_UPDATE_VERBOTEN, UNVERAENDERBARE_TABELLEN
from tests.conftest import sqlalchemy_url

ROLLE = "fibuklar_app"

# Alembic fuehrt sein eigenes Verzeichnis. Die Anwendung liest es nicht und
# schreibt es nicht — Migration 0020 entzieht ihr deshalb alle Rechte darauf.
OHNE_ANWENDUNGSRECHTE = {"alembic_version"}

# Die Anwendung liest sie beim Start und schreibt sie nie — geschrieben wird
# sie allein von `app/wartung/schluessel_rotieren.py` als Eigentuemerin
# (Migration 0027). Der Grund steht dort ausfuehrlich: Die Zeile ist der
# Riegel, gegen den die Startpruefung prueft. Duerfte die Anwendung ihn
# verstellen, ginge die Pruefung kuenftig gruen aus, ohne dass je etwas
# rotiert wurde.
NUR_LESEND = {"feld_schluessel"}


def _rolle_vorhanden(db) -> bool:
    return bool(
        db.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": ROLLE}
        ).first()
    )


def _tabellen(db) -> list[str]:
    return [
        z[0]
        for z in db.execute(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                " ORDER BY tablename"
            )
        )
    ]


def _tabellen_mit_unveraenderbarkeits_trigger(db) -> set[str]:
    """Aus `pg_trigger` gelesen, nicht aus einer Liste im Quelltext.

    Genau darin liegt der Wert dieses Tests: Eine Tabelle, die jemand kuenftig
    mit `fibu_unveraenderbar()` versieht, taucht hier automatisch auf — auch
    wenn niemand daran gedacht hat, sie irgendwo einzutragen.

    Seit Migration 0029 gilt das nur noch fuer die Tabellen mit dem
    **pauschalen** Trigger. `beleg` und `beleg_extraktion` haben eigene
    Funktionen bekommen, die das DELETE Zeile fuer Zeile entscheiden; sie
    tauchen hier deshalb nicht mehr auf und werden von
    `test_belegtabellen_duerfen_nicht_geaendert_aber_geloescht_werden`
    geprueft.
    """
    return {
        z[0]
        for z in db.execute(
            text(
                """
                SELECT c.relname
                  FROM pg_trigger t
                  JOIN pg_class c ON c.oid = t.tgrelid
                  JOIN pg_proc p ON p.oid = t.tgfoid
                 WHERE NOT t.tgisinternal
                   AND p.proname = 'fibu_unveraenderbar'
                """
            )
        )
    }


@pytest.fixture()
def db():
    """Nur lesend. Diese Datei fasst keine Daten an — sie befragt den Katalog."""
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture
def rolle(db):
    if not _rolle_vorhanden(db):
        pytest.fail(
            f"Die Rolle {ROLLE} fehlt. Migration 0013 legt sie an — ist die "
            "Testdatenbank auf dem aktuellen Stand?"
        )
    return ROLLE


def test_rolle_kann_sich_nicht_selbst_anmelden(db, rolle):
    """`fibuklar_app` ist eine Gruppe, kein Konto.

    Ein Login-Benutzer bekommt sie verliehen. Duerfte sie sich selbst anmelden,
    haetten alle Installationen denselben Benutzernamen — und ein Passwort,
    das irgendwo stehen muesste.
    """
    zeile = db.execute(
        text("SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"),
        {"r": rolle},
    ).first()
    assert zeile.rolcanlogin is False, f"{rolle} darf sich anmelden"
    assert zeile.rolsuper is False, f"{rolle} ist Superuser — dann gilt kein REVOKE"
    assert zeile.rolbypassrls is False


def test_kein_update_und_kein_delete_auf_unveraenderbaren_tabellen(db, rolle):
    """Der eigentliche Waechter.

    Die Liste kommt aus `pg_trigger`, nicht aus dem Quelltext. Wird eine neue
    Tabelle unveraenderbar gemacht und der REVOKE vergessen, wird dieser Test
    rot — genau der Fall, den der Docstring von 0013 benennt.

    Sollte der Test rot werden, gehoert in die neue Migration:

        REVOKE UPDATE, DELETE ON <tabelle> FROM fibuklar_app;
    """
    mit_trigger = _tabellen_mit_unveraenderbarkeits_trigger(db)
    assert mit_trigger, (
        "Keine einzige Tabelle traegt fibu_unveraenderbar() — das kann nicht "
        "stimmen und hiesse, dieser Test prueft nichts."
    )

    zu_weit = []
    for tabelle in sorted(mit_trigger):
        for recht in ("UPDATE", "DELETE"):
            darf = db.execute(
                text("SELECT has_table_privilege(:r, :t, :p)"),
                {"r": rolle, "t": tabelle, "p": recht},
            ).scalar()
            if darf:
                zu_weit.append(f"{tabelle}.{recht}")

    assert zu_weit == [], (
        f"Die Rolle {rolle} darf auf unveraenderbaren Tabellen aendern: "
        f"{zu_weit}. In die naechste Migration gehoert der passende REVOKE."
    )


def test_die_fuenf_bekannten_sind_noch_da(db, rolle):
    """Gegenprobe zum Test darueber.

    Der liest die Liste aus der Datenbank. Faellt ein Trigger versehentlich
    weg, findet er die Tabelle nicht mehr und wird gruen — grueneres Gruen bei
    schlechterem Zustand. Deshalb hier die fuenf namentlich.
    """
    mit_trigger = _tabellen_mit_unveraenderbarkeits_trigger(db)
    fehlend = [t for t in UNVERAENDERBARE_TABELLEN if t not in mit_trigger]
    assert fehlend == [], (
        f"Diese Tabellen haben ihren Unveraenderbarkeits-Trigger verloren: "
        f"{fehlend}"
    )


def test_belegtabellen_duerfen_nicht_geaendert_aber_geloescht_werden(db, rolle):
    """Die zweite Klasse, seit Migration 0029.

    `beleg` und `beleg_extraktion` tragen nicht mehr den pauschalen Trigger:
    Ein Fehlupload — die AGB des Lieferanten statt seiner Rechnung — ist keine
    Aufzeichnung im Sinne des § 147 AO und liess sich trotzdem nicht mehr
    entfernen. Was bleibt, ist das UPDATE-Verbot; ob ein DELETE durchgeht,
    entscheidet der Trigger je Zeile.

    Die Rechtelage muss das abbilden: UPDATE entzogen, DELETE vergeben. Waere
    DELETE weiter entzogen, scheiterte das Loeschen an den Rechten statt an
    der Sache — und die Meldung waere eine ueber Datenbankrechte statt eine
    ueber Aufbewahrung.
    """
    falsch = []
    for tabelle in NUR_UPDATE_VERBOTEN:
        if db.execute(
            text("SELECT has_table_privilege(:r, :t, 'UPDATE')"),
            {"r": rolle, "t": tabelle},
        ).scalar():
            falsch.append(f"{tabelle}: UPDATE ist vergeben, soll entzogen sein")
        # `beleg_verworfen` braucht DELETE, um ein Verwerfen zurueckzunehmen;
        # die beiden anderen, um einen Fehlupload zu entfernen.
        if not db.execute(
            text("SELECT has_table_privilege(:r, :t, 'DELETE')"),
            {"r": rolle, "t": tabelle},
        ).scalar():
            falsch.append(f"{tabelle}: DELETE fehlt, wird aber gebraucht")
    assert falsch == [], "; ".join(falsch)


def test_die_belegtabellen_haben_ihren_eigenen_waechter(db):
    """Gegenprobe: Der pauschale Trigger ist gegen einen eigenen getauscht
    worden — nicht ersatzlos gefallen.

    Ohne diesen Test waere „Trigger entfernt" von „Trigger ersetzt" nicht zu
    unterscheiden, und beides saehe in `test_kein_update_und_kein_delete...`
    gleich gruen aus.
    """
    erwartet = {
        "beleg": "fibu_beleg_unveraenderbar",
        "beleg_extraktion": "fibu_extraktion_folgt_beleg",
        "beleg_verworfen": "fibu_kein_update",
        # Migration 0041: Woher ein Beleg kam, wird nicht umgeschrieben.
        "beleg_herkunft": "fibu_kein_update",
        "agent_zugang": "fibu_agent_zugang_schuetzen",
    }
    ist = {
        z[0]: z[1]
        for z in db.execute(
            text(
                """
                SELECT c.relname, p.proname
                  FROM pg_trigger t
                  JOIN pg_class c ON c.oid = t.tgrelid
                  JOIN pg_proc p ON p.oid = t.tgfoid
                 WHERE NOT t.tgisinternal
                   AND c.relname = ANY(:tabellen)
                """
            ),
            {"tabellen": list(erwartet)},
        )
    }
    assert ist == erwartet


def test_die_belegwaechter_stehen_auf_always(db):
    """Der Fallstrick aus S0.3: `ENABLE TRIGGER` setzt auf ORIGIN zurueck und
    macht den Trigger per `session_replication_role = replica` umgehbar.
    Migration 0029 legt drei neue an — sie muessen denselben Stand haben wie
    die uebrigen."""
    offen = db.execute(
        text(
            """
            SELECT string_agg(c.relname || '.' || t.tgname, ', ')
              FROM pg_trigger t
              JOIN pg_class c ON c.oid = t.tgrelid
              JOIN pg_proc p ON p.oid = t.tgfoid
             WHERE NOT t.tgisinternal
               AND p.proname IN ('fibu_beleg_unveraenderbar',
                                 'fibu_extraktion_folgt_beleg',
                                 'fibu_kein_update',
                                 'fibu_agent_zugang_schuetzen')
               AND t.tgenabled <> 'A'
            """
        )
    ).scalar()
    assert offen is None, f"Nicht auf ALWAYS: {offen}"


def test_agent_zugang_wird_widerrufen_nicht_geloescht(db, rolle):
    """Migration 0041. Ein Token wird widerrufen, nicht geloescht — das
    Protokoll verweist auf den Zugang. Aendern darf die Anwendung nur die
    letzte Benutzung und den Widerruf; Token, Mandant, Rechte und Laufzeit
    sind die Identitaet des Zugangs.

    Dieselbe Sorge wie ueberall in dieser Datei: `ALTER DEFAULT PRIVILEGES`
    vergibt auf jeder neuen Tabelle DELETE und UPDATE, und ein vergessener
    REVOKE faellt sonst niemandem auf.
    """
    assert NUR_DELETE_VERBOTEN == ("agent_zugang",)
    falsch = []
    for tabelle in NUR_DELETE_VERBOTEN:
        if db.execute(
            text("SELECT has_table_privilege(:r, :t, 'DELETE')"),
            {"r": rolle, "t": tabelle},
        ).scalar():
            falsch.append(f"{tabelle}: DELETE ist vergeben")
    erlaubt = {"zuletzt_benutzt_am", "widerrufen_am", "widerrufen_grund"}
    for spalte in db.execute(
        text(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'agent_zugang'"
        )
    ).scalars():
        darf = db.execute(
            text("SELECT has_column_privilege(:r, 'agent_zugang', :s, 'UPDATE')"),
            {"r": rolle, "s": spalte},
        ).scalar()
        if darf != (spalte in erlaubt):
            falsch.append(f"agent_zugang.{spalte}: UPDATE {'vergeben' if darf else 'fehlt'}")
    assert falsch == [], "; ".join(falsch)


def test_die_anwendung_kann_ueberall_lesen_und_schreiben(db, rolle):
    """Die Gegenrichtung: zu enge Rechte legen die Anwendung lahm.

    Ein fehlendes GRANT faellt sonst erst auf, wenn ein Nutzer auf eine Seite
    klickt, die dieselbe Tabelle anfasst — und dann als „interner Fehler".
    """
    fehlend = []
    for tabelle in _tabellen(db):
        if tabelle in OHNE_ANWENDUNGSRECHTE:
            continue
        rechte = ("SELECT",) if tabelle in NUR_LESEND else ("SELECT", "INSERT")
        for recht in rechte:
            darf = db.execute(
                text("SELECT has_table_privilege(:r, :t, :p)"),
                {"r": rolle, "t": tabelle, "p": recht},
            ).scalar()
            if not darf:
                fehlend.append(f"{tabelle}.{recht}")

    assert fehlend == [], (
        f"Der Rolle {rolle} fehlen Rechte, die die Anwendung braucht: {fehlend}"
    )


def test_die_anwendung_darf_den_schluesselriegel_nicht_verstellen(db, rolle):
    """Gegenprobe zu NUR_LESEND — und dieselbe Sorge wie ueberall hier:
    Ein REVOKE, das nicht greift, sieht aus wie eines, das greift.

    Die Rechte auf neue Tabellen kommen aus `ALTER DEFAULT PRIVILEGES` (0013)
    und werden automatisch vergeben. Wer die Tabelle spaeter neu anlegt und
    den REVOKE aus 0027 vergisst, bekommt stillschweigend eine schreibende
    Anwendung zurueck.
    """
    zu_weit = [
        f"feld_schluessel.{recht}"
        for recht in ("INSERT", "UPDATE", "DELETE")
        if db.execute(
            text("SELECT has_table_privilege(:r, 'feld_schluessel', :p)"),
            {"r": rolle, "p": recht},
        ).scalar()
    ]
    assert zu_weit == [], (
        f"Die Rolle {rolle} darf den Schluessel-Fingerabdruck aendern: "
        f"{zu_weit}. Er ist der Riegel, gegen den die Startpruefung prueft."
    )


def test_das_migrationsverzeichnis_gehoert_der_anwendung_nicht(db, rolle):
    """`alembic_version` haelt fest, welche Migrationen gelaufen sind.

    Die Anwendung liest das nicht. Duerfte sie es schreiben, koennte ein Fehler
    im Code eine Migration als ausgefuehrt markieren, die nie lief — und die
    naechste Bereitstellung wuerde sie stillschweigend ueberspringen. Migration 0020
    entzieht die Rechte.
    """
    for recht in ("INSERT", "UPDATE", "DELETE"):
        darf = db.execute(
            text("SELECT has_table_privilege(:r, 'alembic_version', :p)"),
            {"r": rolle, "p": recht},
        ).scalar()
        assert not darf, f"{rolle} darf {recht} auf alembic_version"


def test_sequenzen_sind_benutzbar(db, rolle):
    """Ohne USAGE auf der Sequenz schlaegt jedes INSERT mit `serial` fehl."""
    fehlend = [
        z[0]
        for z in db.execute(
            text("SELECT sequencename FROM pg_sequences WHERE schemaname = 'public'")
        )
        if not db.execute(
            text("SELECT has_sequence_privilege(:r, :s, 'USAGE')"),
            {"r": rolle, "s": z[0]},
        ).scalar()
    ]
    assert fehlend == [], f"Sequenzen ohne USAGE fuer {rolle}: {fehlend}"


# ---------------------------------------------------------------------------
# Der Nachweis mit einer echten Verbindung
# ---------------------------------------------------------------------------
#
# Alles oben prueft die Rechtelage im Katalog. Das ist die Voraussetzung, nicht
# der Beweis: Eine Rolle kann tadellos belegt sein und trotzdem niemand sie
# benutzen — genau das war B-08 zwei Migrationen lang.
#
# Dieser Test verbindet als eingeschraenkter Benutzer und versucht, was er
# nicht duerfen soll. Er braucht dafuer eine Zugangsdatei und wird sonst
# uebersprungen; ein uebersprungener Test beweist nichts, deshalb steht die
# Voraussetzung in `backend/.env.example`.


def _anwendungs_url() -> str | None:
    from tests.conftest import _lade_env

    _lade_env()
    return os.environ.get("TEST_DATABASE_URL_ANWENDUNG")


@pytest.fixture()
def anwendungsverbindung():
    url = _anwendungs_url()
    if not url:
        pytest.skip(
            "TEST_DATABASE_URL_ANWENDUNG nicht gesetzt — der Nachweis mit einer "
            "echten eingeschraenkten Verbindung entfaellt. Anleitung in "
            "backend/.env.example."
        )
    if not url.rstrip("/").endswith("_test"):
        pytest.fail(
            "TEST_DATABASE_URL_ANWENDUNG zeigt nicht auf eine _test-Datenbank."
        )
    motor = create_engine(url, future=True)
    with motor.connect() as verbindung:
        yield verbindung


VERBOTEN = [
    # Der Kern: eine gebuchte Zeile aendern oder entfernen.
    ("UPDATE buchung SET buchungstext = 'x' WHERE false", "buchung aendern"),
    ("DELETE FROM buchung WHERE false", "buchung loeschen"),
    ("UPDATE buchungsposition SET betrag = 0 WHERE false", "position aendern"),
    # Seit Migration 0029 NICHT mehr das Loeschen, sondern das Aendern: Ein
    # Fehlupload darf entfernt werden, ein Beleg aendert sich nie. Was ueber
    # ihn bekannt wird, steht in `beleg_extraktion`.
    ("UPDATE beleg SET typ = 'PDF' WHERE false", "beleg aendern"),
    ("UPDATE beleg_extraktion SET status = 'x' WHERE false", "lesart aendern"),
    ("UPDATE audit_log SET aktion = 'x' WHERE false", "audit_log aendern"),
    # Und der Weg drumherum: den Trigger abschalten oder loeschen. Das ist der
    # Punkt, an dem sich Eigentum von blossen Rechten unterscheidet.
    (
        "ALTER TABLE buchung DISABLE TRIGGER trg_buchung_unveraenderbar",
        "trigger abschalten",
    ),
    ("DROP TRIGGER trg_buchung_unveraenderbar ON buchung", "trigger loeschen"),
    # Der Schemastand gehoert Alembic.
    ("UPDATE alembic_version SET version_num = '0001'", "schemastand umschreiben"),
    # Migration 0041: Herkunft nicht umschreiben, Zugang nicht loeschen und
    # sein Token nicht austauschen.
    ("UPDATE beleg_herkunft SET quelle_ref = 'x' WHERE false", "herkunft aendern"),
    ("DELETE FROM agent_zugang WHERE false", "agent-zugang loeschen"),
    ("UPDATE agent_zugang SET token_hash = 'x' WHERE false", "agent-token austauschen"),
]


@pytest.mark.parametrize("anweisung,name", VERBOTEN, ids=[v[1] for v in VERBOTEN])
def test_die_anwendungsverbindung_wird_abgewiesen(anwendungsverbindung, anweisung, name):
    """Jede Anweisung muss an der BERECHTIGUNG scheitern, nicht am Trigger.

    Die Bedingung `WHERE false` trifft absichtlich keine Zeile: Geprueft wird,
    ob PostgreSQL die Anweisung ueberhaupt zulaesst — nicht, ob der Trigger
    danach noch etwas abfaengt. Beides zusammen sind zwei Riegel; hier steht
    der aeussere zur Pruefung.
    """
    with pytest.raises(ProgrammingError) as fehler:
        anwendungsverbindung.execute(text(anweisung))
    anwendungsverbindung.rollback()

    meldung = str(fehler.value.orig).lower()
    assert "permission denied" in meldung or "must be owner" in meldung, (
        f"{name}: abgewiesen, aber nicht wegen fehlender Rechte — {meldung}"
    )


def test_die_anwendungsverbindung_kann_arbeiten(anwendungsverbindung):
    """Gegenprobe. Zu enge Rechte waeren derselbe Fehler in die andere
    Richtung — nur dass er sofort auffiele."""
    assert anwendungsverbindung.execute(text("SELECT count(*) FROM buchung")).scalar() is not None
    assert anwendungsverbindung.execute(text("SELECT count(*) FROM konto")).scalar() is not None
    wer = anwendungsverbindung.execute(text("SELECT current_user")).scalar()
    ist_super = anwendungsverbindung.execute(
        text("SELECT usesuper FROM pg_user WHERE usename = current_user")
    ).scalar()
    assert ist_super is False, f"{wer} ist Superuser — dann gilt kein einziges REVOKE"


def test_startpruefung_uebersteht_tabellen_die_es_noch_nicht_gibt(monkeypatch):
    """Beim Deploy startet das Backend vor der Migration. Eine geschützte
    Tabelle, die erst die Migration anlegt, darf den Start nicht abbrechen —
    sonst läuft die Migration nie (Deploy von 0041 am 20.10.2026)."""
    from app.core import db as kern

    monkeypatch.setattr(kern, "NUR_UPDATE_VERBOTEN", (*kern.NUR_UPDATE_VERBOTEN, "gibt_es_noch_nicht"))
    monkeypatch.setattr(kern, "NUR_DELETE_VERBOTEN", (*kern.NUR_DELETE_VERBOTEN, "auch_noch_nicht"))
    offen = kern.zu_weite_rechte()
    assert "gibt_es_noch_nicht" not in offen and "auch_noch_nicht" not in offen

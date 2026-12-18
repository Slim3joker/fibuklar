"""Die Unveraenderbarkeit gegen Umgehung absichern (S0.3).

`test_kern_schema.py` prueft, dass die Trigger im Normalbetrieb greifen. Diese
Datei prueft das, was danach kommt: dass sie sich nicht **umgehen** lassen.

Der Unterschied ist der ganze Punkt. Ein Trigger steht standardmaessig auf
ORIGIN und feuert dann nur in gewoehnlichen Sitzungen. Ein

    SET session_replication_role = replica;

hebt ihn auf — ein Einzeiler, kein Eingriff ins Schema, nichts, was in einem
Audit-Log auffiele. Vor Migration 0013 ging genau das durch. Gegenueber einer
Betriebspruefung lautet das Versprechen aber „unveraenderbar" (§ 146 Abs. 4 AO,
GoBD Rz. 107 ff.), nicht „unveraenderbar, solange sich niemand Muehe gibt".

Diese Tests sind bewusst Zustandstests an der Datenbank und nicht am Code:
Die Haertung ist eine Eigenschaft der Datenbank, und sie laesst sich von
ausserhalb der Anwendung zuruecknehmen — durch eine Migration, ein Skript oder
von Hand. Genau deshalb wird hier der Ist-Zustand abgefragt und nicht die
Absicht im Quelltext.
"""
from __future__ import annotations

from decimal import Decimal

import psycopg
import pytest

from conftest import psycopg_url as _url

# Tabelle und Trigger — die namentlich bekannten. Sie stehen hier noch einmal
# und werden nicht importiert: Ein Test, der seine Erwartung aus dem
# geprueften Gegenstand bezieht, prueft nichts. Faellt ein Trigger weg, faellt
# es nur hier auf — die Katalogabfrage wuerde ihn schlicht nicht mehr finden
# und gruen werden.
#
# Diese Liste ist aber bewusst nur noch die UNTERGRENZE. Ob der Zustand
# stimmt, entscheidet `test_jeder_unveraenderbarkeits_trigger_steht_auf_always`
# aus dem Katalog — denn eine gepflegte Liste ist viermal nicht gepflegt
# worden: 0021, 0022, 0023 und 0024 kamen hinzu, ohne dass sie jemand hier
# nachtrug. Drei der neuen Trigger standen dadurch unbemerkt auf ORIGIN, bis
# Migration 0025 sie nachgezogen hat.
TRIGGER = [
    ("abschlussbuchung", "trg_abschlussbuchung_unveraenderbar"),
    ("afa_lauf", "trg_afa_lauf_unveraenderbar"),
    ("audit_log", "trg_audit_unveraenderbar"),
    ("beleg", "trg_beleg_unveraenderbar"),
    ("beleg_extraktion", "trg_beleg_extraktion_unveraenderbar"),
    ("bewirtung", "trg_bewirtung_unveraenderbar"),
    ("buchung", "trg_buchung_unveraenderbar"),
    ("buchungsposition", "trg_position_unveraenderbar"),
    ("buchungsposition", "trg_buchung_ausgeglichen"),
    ("geschenk", "trg_geschenk_unveraenderbar"),
]

UNVERAENDERBAR = [
    "buchung",
    "buchungsposition",
    "audit_log",
    "afa_lauf",
    "abschlussbuchung",
    "bewirtung",
    "geschenk",
]

# Kein UPDATE, aber DELETE — seit Migration 0029.
#
# `beleg` und `beleg_extraktion` standen bis dahin in der Liste darueber. Der
# pauschale Trigger war dort strenger als die Regel: § 147 AO schuetzt
# Aufzeichnungen, und eine Datei wird zur Aufzeichnung, wenn eine Buchung,
# ein Anlagegut, eine Abschlussbuchung, ein AfA-Lauf oder eine E-Rechnung auf
# sie zeigt. Ein Fehlupload — die AGB des Lieferanten statt seiner Rechnung —
# ist nichts davon und liess sich trotzdem nicht mehr entfernen.
#
# Dass ein DELETE nur im erlaubten Fall durchgeht, prueft jetzt der Trigger
# `fibu_beleg_unveraenderbar()` Zeile fuer Zeile. Die Rechte koennen das
# nicht: Sie kennen nur „darf" und „darf nicht", nicht „darf, wenn nichts
# darauf zeigt".
NUR_UPDATE_VERBOTEN = ["beleg", "beleg_extraktion"]

ROLLE = "fibuklar_app"


@pytest.fixture()
def conn():
    with psycopg.connect(_url(), connect_timeout=10) as c:
        yield c
        c.rollback()


def _buchung_anlegen(conn) -> str:
    """Eine vollstaendige Buchung, die am Ende zurueckgerollt wird.

    Buchungen lassen sich nicht loeschen — das ist der Sinn der Sache. In den
    Tests bleibt deshalb nur die Transaktion.
    """
    m = conn.execute(
        "INSERT INTO mandant (name, rechtsform) VALUES ('Haertungstest', 'Einzelunternehmen')"
        " RETURNING id"
    ).fetchone()[0]
    wj = conn.execute(
        "INSERT INTO wirtschaftsjahr (mandant_id, jahr, beginnt_am, endet_am)"
        " VALUES (%s, 2026, '2026-01-01', '2026-12-31') RETURNING id",
        (m,),
    ).fetchone()[0]
    b = conn.execute(
        "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, buchungstext)"
        " VALUES (%s, %s, 1, '2026-03-15', 'Unangetastet') RETURNING id",
        (m, wj),
    ).fetchone()[0]
    for nr, konto, sh in ((1, "4980", "S"), (2, "1200", "H")):
        conn.execute(
            "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben,"
            " betrag) VALUES (%s,%s,%s,%s,%s)",
            (b, nr, konto, sh, Decimal("100.00")),
        )
    return b


# ---------------------------------------------------------------------------
# Der Zustand der Trigger
# ---------------------------------------------------------------------------
def test_alle_unveraenderbarkeits_trigger_stehen_auf_always(conn):
    """`tgenabled = 'A'` heisst: feuert in jedem Modus.

    Dieser Test hat eine zweite Aufgabe. Der Zustand ist eine Eigenschaft der
    Datenbank und kann von aussen zurueckgesetzt werden — `demo_daten.py`
    schaltet die Trigger zum Aufraeumen ab und wieder an. Stellte es sie mit
    einem schlichten ENABLE wieder her, stuenden sie danach auf ORIGIN, und
    die Haertung waere still verloren. Hier wuerde es auffallen.
    """
    zustaende = {
        (r[0], r[1]): r[2]
        for r in conn.execute(
            """
            SELECT c.relname, t.tgname, t.tgenabled
              FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
             WHERE NOT t.tgisinternal
            """
        ).fetchall()
    }
    for tabelle, trigger in TRIGGER:
        assert (tabelle, trigger) in zustaende, f"{trigger} fehlt auf {tabelle}"
        assert zustaende[(tabelle, trigger)] == "A", (
            f"{tabelle}.{trigger} steht auf '{zustaende[(tabelle, trigger)]}' statt 'A'. "
            "Bei 'O' laesst sich der Trigger mit einer einzigen Zeile umgehen: "
            "SET session_replication_role = replica"
        )


def test_jeder_unveraenderbarkeits_trigger_steht_auf_always(conn):
    """Derselbe Zustand, aber ohne Liste — und deshalb der wichtigere Test.

    Der Test darueber prueft die namentlich bekannten Trigger. Er hat vier
    Tabellen nicht geprueft, weil niemand sie eingetragen hat: 0021, 0022,
    0023 und 0024 kamen hinzu, die Liste blieb auf dem Stand von 0013. Drei
    der neuen Trigger standen dadurch auf ORIGIN und waren mit einer einzigen
    Zeile zu umgehen — unbemerkt, weil die Testsuite gruen war.

    Dieser Test fragt stattdessen den Katalog: JEDER Trigger, der
    `fibu_unveraenderbar()` ausfuehrt, muss auf 'A' stehen. Eine Tabelle, die
    jemand kuenftig damit versieht, wird automatisch mitgeprueft; vergessenes
    `ENABLE ALWAYS` faellt beim ersten Lauf auf. Dieselbe Bauart nutzt
    `test_rechte.py` bereits fuer die Rechte — dort hat sie sich bewaehrt.

    Die beiden Tests ergaenzen sich und ersetzen einander nicht: Dieser
    uebersieht einen geloeschten Trigger (er findet ihn dann gar nicht), der
    obige faengt genau das.
    """
    auf_origin = conn.execute(
        """
        SELECT c.relname, t.tgname, t.tgenabled
          FROM pg_trigger t
          JOIN pg_class c ON c.oid = t.tgrelid
          JOIN pg_proc p ON p.oid = t.tgfoid
         WHERE NOT t.tgisinternal
           AND p.proname = 'fibu_unveraenderbar'
           AND t.tgenabled <> 'A'
         ORDER BY c.relname
        """
    ).fetchall()

    assert auf_origin == [], (
        "Diese Unveraenderbarkeits-Trigger stehen nicht auf ALWAYS und sind "
        "mit `SET session_replication_role = replica` zu umgehen: "
        + ", ".join(f"{t}.{n} ({z})" for t, n, z in auf_origin)
        + ". In die naechste Migration gehoert das passende "
        "`ALTER TABLE ... ENABLE ALWAYS TRIGGER`."
    )


def test_replikationsmodus_hebelt_die_unveraenderbarkeit_nicht_aus(conn):
    """Der Angriff, der vor Migration 0013 funktioniert hat.

    Er braucht keine Rechte am Schema und hinterlaesst keine Spur — die Zeile
    stuende danach einfach anders da. Deshalb ist er der gefaehrlichste
    Umgehungsweg und nicht der unwahrscheinlichste.
    """
    b = _buchung_anlegen(conn)
    conn.execute("SET session_replication_role = replica")
    with pytest.raises(psycopg.Error, match="unveraenderbar"):
        conn.execute(
            "UPDATE buchung SET buchungstext = 'manipuliert' WHERE id = %s", (b,)
        )
    conn.rollback()


def test_replikationsmodus_hebelt_auch_das_delete_nicht_aus(conn):
    b = _buchung_anlegen(conn)
    conn.execute("SET session_replication_role = replica")
    with pytest.raises(psycopg.Error, match="unveraenderbar"):
        conn.execute("DELETE FROM buchungsposition WHERE buchung_id = %s", (b,))
    conn.rollback()


def test_replikationsmodus_hebelt_die_ausgeglichenheit_nicht_aus(conn):
    """Soll gleich Haben ist § 238 HGB, keine Formalie fuer Schoenwetterlagen."""
    m = conn.execute(
        "INSERT INTO mandant (name) VALUES ('Haertungstest schief') RETURNING id"
    ).fetchone()[0]
    wj = conn.execute(
        "INSERT INTO wirtschaftsjahr (mandant_id, jahr, beginnt_am, endet_am)"
        " VALUES (%s, 2026, '2026-01-01', '2026-12-31') RETURNING id",
        (m,),
    ).fetchone()[0]
    b = conn.execute(
        "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, buchungstext)"
        " VALUES (%s, %s, 1, '2026-03-15', 'Schief') RETURNING id",
        (m, wj),
    ).fetchone()[0]
    conn.execute("SET session_replication_role = replica")
    for nr, konto, sh, betrag in (
        (1, "4980", "S", Decimal("100.00")),
        (2, "1200", "H", Decimal("90.00")),
    ):
        conn.execute(
            "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben,"
            " betrag) VALUES (%s,%s,%s,%s,%s)",
            (b, nr, konto, sh, betrag),
        )
    # Der Trigger ist DEFERRABLE INITIALLY DEFERRED und prueft erst beim
    # Commit — waehrend des Erfassens darf der Satz voruebergehend schief sein,
    # sonst liesse sich nach der ersten Position keine zweite anlegen.
    with pytest.raises(psycopg.Error) as fehler:
        conn.commit()
    assert "nicht ausgeglichen" in str(fehler.value).lower()
    conn.rollback()


# ---------------------------------------------------------------------------
# Die Anwendungsrolle
# ---------------------------------------------------------------------------
def test_anwendungsrolle_existiert_und_meldet_sich_nicht_selbst_an(conn):
    """Eine reine Gruppenrolle: kein Login, kein Superuser.

    Duerfte sie sich anmelden, brauchte sie ein Passwort — und das stuende
    dann in einer Migration, also im Versionsverwaltungssystem.
    """
    zeile = conn.execute(
        "SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s",
        (ROLLE,),
    ).fetchone()
    assert zeile is not None, f"Rolle {ROLLE} fehlt — Migration 0013 nicht eingespielt?"
    assert zeile[0] is False, "Die Gruppenrolle darf sich nicht selbst anmelden"
    assert zeile[1] is False, "Ein Superuser uebergeht jede Rechtepruefung"
    assert zeile[2] is False


@pytest.mark.parametrize("tabelle", UNVERAENDERBAR)
def test_anwendungsrolle_darf_nicht_aendern_und_nicht_loeschen(conn, tabelle):
    """Der zweite Riegel neben dem Trigger.

    Der Trigger schuetzt vor dem Versehen und vor dem Umweg; der Rechteentzug
    davor, dass die Anwendung es ueberhaupt versuchen kann. Zwei Riegel, weil
    einer immer der ist, den jemand umlegt.
    """
    rechte = {
        p: conn.execute(
            "SELECT has_table_privilege(%s, %s, %s)", (ROLLE, tabelle, p)
        ).fetchone()[0]
        for p in ("SELECT", "INSERT", "UPDATE", "DELETE")
    }
    assert rechte["SELECT"] is True, "Lesen muss die Anwendung duerfen"
    assert rechte["INSERT"] is True, "Buchen ist ein INSERT — das muss bleiben"
    assert rechte["UPDATE"] is False, f"{tabelle} ist unveraenderbar"
    assert rechte["DELETE"] is False, f"{tabelle} ist unveraenderbar"


@pytest.mark.parametrize("tabelle", NUR_UPDATE_VERBOTEN)
def test_belegtabellen_duerfen_geloescht_aber_nicht_geaendert_werden(conn, tabelle):
    """Die zweite Klasse, seit Migration 0029.

    Hier tragen die Rechte nur noch die Haelfte: UPDATE bleibt entzogen, weil
    ein Beleg sich nie aendert — was ueber ihn bekannt wird, steht in
    `beleg_extraktion`. Ueber das DELETE entscheidet der Trigger je Zeile,
    denn die Frage ist nicht „darf diese Rolle loeschen", sondern „zeigt eine
    Aufzeichnung auf diesen Beleg".

    Waere DELETE weiter entzogen, scheiterte das Entfernen eines Fehluploads
    an den Rechten statt an der Sache — und der Nutzer bekaeme eine Meldung
    ueber Datenbankrechte statt eine ueber Aufbewahrung.
    """
    rechte = {
        p: conn.execute(
            "SELECT has_table_privilege(%s, %s, %s)", (ROLLE, tabelle, p)
        ).fetchone()[0]
        for p in ("SELECT", "INSERT", "UPDATE", "DELETE")
    }
    assert rechte["SELECT"] is True
    assert rechte["INSERT"] is True
    assert rechte["UPDATE"] is False, f"{tabelle} aendert sich nie"
    assert rechte["DELETE"] is True, (
        f"{tabelle}: ohne DELETE scheitert das Entfernen eines Fehluploads an "
        "den Rechten, bevor der Trigger ueberhaupt gefragt wird"
    )


@pytest.mark.parametrize(
    "tabelle", ["benutzer", "sitzung", "konto", "nummernkreis", "hint_regel", "erech_rechnung"]
)
def test_anwendungsrolle_darf_ueberall_sonst_arbeiten(conn, tabelle):
    """Die Gegenprobe. Ein zu weiter Rechteentzug faellt erst im Betrieb auf —
    und dann als Anmeldung, die nicht mehr geht, oder als Belegnummer, die sich
    nicht weiterzaehlen laesst."""
    for p in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        assert (
            conn.execute(
                "SELECT has_table_privilege(%s, %s, %s)", (ROLLE, tabelle, p)
            ).fetchone()[0]
            is True
        ), f"Die Anwendung braucht {p} auf {tabelle}"


def test_unter_der_anwendungsrolle_scheitert_das_update_wirklich(conn):
    """Nicht nur laut Katalog, sondern beim Versuch.

    `has_table_privilege` beantwortet eine Frage an die Systemtabellen. Dieser
    Test stellt sie an die Datenbank selbst: SET ROLE, und dann derselbe
    UPDATE, den die Anwendung nie ausfuehren koennen soll. Er scheitert am
    Recht, nicht erst am Trigger — der Riegel greift also frueher.
    """
    b = _buchung_anlegen(conn)
    conn.execute(f"SET ROLE {ROLLE}")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "UPDATE buchung SET buchungstext = 'manipuliert' WHERE id = %s", (b,)
            )
    finally:
        conn.rollback()
        conn.execute("RESET ROLE")

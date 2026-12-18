"""Regressionstests fuer das Kern-Schema.

Diese Tests sichern genau die Befunde ab, die der Spec-Review vom 24.08.2026
gefunden hat. Wenn einer davon rot wird, ist eine der Korrekturen verlorengegangen.

  ARCH-01 — Der Bewirtungs-Buchungssatz aus SPEC § 7 muss als EIN Vorgang
            mit vier Positionen speicherbar sein. Im urspruenglichen Modell
            (ein Soll- und ein Habenkonto je Buchung) ging das nicht.
  GOBD-03 — Unveraenderbarkeit ohne Ausnahme: kein UPDATE, kein DELETE.
            Der Stornostatus wird abgeleitet, nicht gesetzt.
  § 238 HGB — Soll gleich Haben.
"""
from decimal import Decimal

import psycopg
import pytest


from conftest import psycopg_url as _url


@pytest.fixture()
def conn():
    with psycopg.connect(_url(), connect_timeout=10) as c:
        yield c
        c.rollback()


@pytest.fixture()
def mandant(conn):
    """Testmandant samt Wirtschaftsjahr. Wird am Ende zurueckgerollt."""
    m = conn.execute(
        "INSERT INTO mandant (name, rechtsform) VALUES ('Testmandant', 'Einzelunternehmen')"
        " RETURNING id"
    ).fetchone()[0]
    wj = conn.execute(
        "INSERT INTO wirtschaftsjahr (mandant_id, jahr, beginnt_am, endet_am)"
        " VALUES (%s, 2026, '2026-01-01', '2026-12-31') RETURNING id",
        (m,),
    ).fetchone()[0]
    return m, wj


def _bewirtung(conn, mandant_id, wj_id, beleg_nr=1):
    """Der Buchungssatz aus SPEC § 7 — 100 EUR netto Bewirtung, 19 % Vorsteuer.

        4650 Bewirtungskosten 70 %          70,00 S
        4654 Bewirtungskosten 30 % n. abz.  30,00 S
        1576 Abziehbare Vorsteuer 19 %      19,00 S
                                    an 1200 Bank 119,00 H
    """
    b = conn.execute(
        "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, belegdatum,"
        " leistungsdatum, buchungstext) VALUES (%s, %s, %s, '2026-03-15', '2026-03-15',"
        " '2026-03-15', 'Geschaeftsessen Kunde Meyer') RETURNING id",
        (mandant_id, wj_id, beleg_nr),
    ).fetchone()[0]
    positionen = [
        (1, "4650", "S", Decimal("70.00"), None, None, None),
        (2, "4654", "S", Decimal("30.00"), None, None, None),
        (3, "1576", "S", Decimal("19.00"), "9", Decimal("19.00"), Decimal("19.00")),
        (4, "1200", "H", Decimal("119.00"), None, None, None),
    ]
    for nr, konto, sh, betrag, sk, satz, steuer in positionen:
        conn.execute(
            "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben,"
            " betrag, steuerschluessel, steuersatz, steuerbetrag)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (b, nr, konto, sh, betrag, sk, satz, steuer),
        )
    return b


# ----------------------------------------------------------------------
# ARCH-01 — der Kernbefund des Reviews
# ----------------------------------------------------------------------
def test_bewirtung_ist_ein_vorgang_mit_vier_positionen(conn, mandant):
    """Das Vorzeigebeispiel des Produkts muss buchbar sein."""
    m, wj = mandant
    b = _bewirtung(conn, m, wj)
    conn.commit()

    anzahl = conn.execute(
        "SELECT count(*) FROM buchungsposition WHERE buchung_id = %s", (b,)
    ).fetchone()[0]
    assert anzahl == 4, "Der Bewirtungssatz braucht vier Positionen unter einem Kopf"

    soll, haben = conn.execute(
        "SELECT coalesce(sum(betrag) FILTER (WHERE soll_haben='S'),0),"
        "       coalesce(sum(betrag) FILTER (WHERE soll_haben='H'),0)"
        "  FROM buchungsposition WHERE buchung_id = %s",
        (b,),
    ).fetchone()
    assert soll == Decimal("119.00")
    assert haben == Decimal("119.00")


def test_gemischte_steuersaetze_in_einer_buchung(conn, mandant):
    """Eine Rechnung mit 7 % und 19 % zugleich — im alten Modell unmoeglich,
    weil Steuerschluessel und Steuerbetrag am Kopf hingen."""
    m, wj = mandant
    b = conn.execute(
        "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, buchungstext)"
        " VALUES (%s,%s,2,'2026-04-01','Buerobedarf und Fachbuch') RETURNING id",
        (m, wj),
    ).fetchone()[0]
    for nr, konto, sh, betrag, sk, satz, steuer in [
        (1, "4930", "S", Decimal("100.00"), "9", Decimal("19.00"), Decimal("19.00")),
        (2, "4940", "S", Decimal("50.00"), "8", Decimal("7.00"), Decimal("3.50")),
        (3, "1576", "S", Decimal("19.00"), None, None, None),
        (4, "1571", "S", Decimal("3.50"), None, None, None),
        (5, "1200", "H", Decimal("172.50"), None, None, None),
    ]:
        conn.execute(
            "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben,"
            " betrag, steuerschluessel, steuersatz, steuerbetrag) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (b, nr, konto, sh, betrag, sk, satz, steuer),
        )
    conn.commit()

    saetze = conn.execute(
        "SELECT DISTINCT steuersatz FROM buchungsposition"
        " WHERE buchung_id=%s AND steuersatz IS NOT NULL ORDER BY 1",
        (b,),
    ).fetchall()
    assert [s[0] for s in saetze] == [Decimal("7.00"), Decimal("19.00")]


# ----------------------------------------------------------------------
# GOBD-03 — Unveraenderbarkeit
# ----------------------------------------------------------------------
def test_update_auf_buchung_wird_abgewiesen(conn, mandant):
    m, wj = mandant
    b = _bewirtung(conn, m, wj)
    conn.commit()

    with pytest.raises(psycopg.Error) as exc:
        conn.execute("UPDATE buchung SET buchungstext = 'manipuliert' WHERE id = %s", (b,))
    assert "unveraenderbar" in str(exc.value).lower()
    conn.rollback()


def test_delete_auf_buchung_wird_abgewiesen(conn, mandant):
    m, wj = mandant
    b = _bewirtung(conn, m, wj)
    conn.commit()

    with pytest.raises(psycopg.Error):
        conn.execute("DELETE FROM buchung WHERE id = %s", (b,))
    conn.rollback()


def test_update_auf_position_wird_abgewiesen(conn, mandant):
    m, wj = mandant
    b = _bewirtung(conn, m, wj)
    conn.commit()

    with pytest.raises(psycopg.Error):
        conn.execute("UPDATE buchungsposition SET betrag = 999 WHERE buchung_id = %s", (b,))
    conn.rollback()


def test_stornostatus_wird_abgeleitet_nicht_gesetzt(conn, mandant):
    """Kein storniert-Flag: der Status ergibt sich aus der Existenz der Stornobuchung.
    Damit braucht ein Storno keinen UPDATE auf die Originalbuchung."""
    m, wj = mandant
    original = _bewirtung(conn, m, wj, beleg_nr=1)
    conn.commit()

    vorher = conn.execute(
        "SELECT storniert FROM buchung_status WHERE id = %s", (original,)
    ).fetchone()[0]
    assert vorher is False

    storno = conn.execute(
        "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, buchungstext,"
        " stornobuchung_von_id) VALUES (%s,%s,2,'2026-03-16','Storno Geschaeftsessen',%s)"
        " RETURNING id",
        (m, wj, original),
    ).fetchone()[0]
    for nr, konto, sh, betrag in [
        (1, "1200", "S", Decimal("119.00")),
        (2, "4650", "H", Decimal("70.00")),
        (3, "4654", "H", Decimal("30.00")),
        (4, "1576", "H", Decimal("19.00")),
    ]:
        conn.execute(
            "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben, betrag)"
            " VALUES (%s,%s,%s,%s,%s)",
            (storno, nr, konto, sh, betrag),
        )
    conn.commit()

    nachher = conn.execute(
        "SELECT storniert FROM buchung_status WHERE id = %s", (original,)
    ).fetchone()[0]
    assert nachher is True, "Storno muss ohne UPDATE auf das Original wirken"


# ----------------------------------------------------------------------
# § 238 HGB — doppelte Buchfuehrung
# ----------------------------------------------------------------------
def test_unausgeglichene_buchung_wird_abgewiesen(conn, mandant):
    m, wj = mandant
    b = conn.execute(
        "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, buchungstext)"
        " VALUES (%s,%s,3,'2026-05-01','Schief') RETURNING id",
        (m, wj),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben, betrag)"
        " VALUES (%s,1,'4980','S',100.00)",
        (b,),
    )
    conn.execute(
        "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben, betrag)"
        " VALUES (%s,2,'1200','H',90.00)",
        (b,),
    )
    with pytest.raises(psycopg.Error) as exc:
        conn.commit()
    assert "nicht ausgeglichen" in str(exc.value).lower()
    conn.rollback()


def test_einzelne_position_wird_abgewiesen(conn, mandant):
    """Ein Geschaeftsvorfall mit nur einer Kontozeile ist kein Buchungssatz."""
    m, wj = mandant
    b = conn.execute(
        "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, buchungstext)"
        " VALUES (%s,%s,4,'2026-05-02','Halb') RETURNING id",
        (m, wj),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben, betrag)"
        " VALUES (%s,1,'4980','S',100.00)",
        (b,),
    )
    with pytest.raises(psycopg.Error):
        conn.commit()
    conn.rollback()


# ----------------------------------------------------------------------
# Steuerschluessel-Stammdaten
# ----------------------------------------------------------------------
def test_kein_konto_traegt_zwei_steuersaetze(conn):
    """Genau der Fehler aus dem Review: 1776 war als 7 % UND als 19 % beschriftet."""
    treffer = conn.execute(
        "SELECT konto_steuer, count(DISTINCT steuersatz) FROM steuerschluessel"
        " WHERE konto_steuer IS NOT NULL AND gueltig_bis IS NULL"
        " GROUP BY konto_steuer HAVING count(DISTINCT steuersatz) > 1"
    ).fetchall()
    assert treffer == [], f"Konto mit widerspruechlichen Steuersaetzen: {treffer}"


def test_betraege_sind_exakt_keine_gleitkommazahlen(conn, mandant):
    """Decimal statt float — ein Rundungsfehler ist ein GoBD-Verstoss."""
    m, wj = mandant
    b = _bewirtung(conn, m, wj)
    conn.commit()
    werte = conn.execute(
        "SELECT betrag FROM buchungsposition WHERE buchung_id=%s ORDER BY position_nr", (b,)
    ).fetchall()
    for (wert,) in werte:
        assert isinstance(wert, Decimal)
    assert sum(w[0] for w in werte[:3]) == Decimal("119.00")

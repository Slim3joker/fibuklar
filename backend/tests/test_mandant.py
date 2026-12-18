"""Tests des Umsatzsteuer-Status (S6.4).

Der Status wurde bei der Ersteinrichtung einmal auf `SOLL, false` geschrieben
und war danach unerreichbar. Drei Auswertungen hingen an einem Wert, den
niemand setzen konnte: die Anlage EÜR (Zeile 12 statt 15), die
Umsatzsteuer-Voranmeldung und die Erfassungsmaske.

Der zweite Teil dieser Datei ist der wichtigere: **§ 19 Abs. 1 Satz 4 UStG
schließt den Vorsteuerabzug aus.** Ohne diese Sperre lief die gebuchte
Vorsteuer einer Kleinunternehmerin in die Zahllast und in Kennziffer 66 — die
Voranmeldung wies dann eine Erstattung aus, auf die kein Anspruch besteht. Das
ist kein Anzeigefehler, das ist eine falsche Steueranmeldung.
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

from app.core import sicherheit as sec  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import eur as eur_dienst  # noqa: E402
from app.services import mandant as mandant_dienst  # noqa: E402
from app.services import ustva as ustva_dienst  # noqa: E402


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
    email = f"ust-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "USt-Status-Test", None, 2025)
    db.commit()
    return benutzer_id, mandant_id


def _setze(db, mandant, **abweichend):
    benutzer_id, mandant_id = mandant
    daten = {
        "kleinunternehmer": True,
        "ust_verfahren": "SOLL",
        "gueltig_ab": date(2025, 1, 1),
        "grund": "Umsatz unter der Grenze des § 19 UStG",
    }
    daten.update(abweichend)
    ergebnis = mandant_dienst.setzen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, **daten
    )
    db.commit()
    return ergebnis


# ---------------------------------------------------------------------------
# Setzen und Historisieren
# ---------------------------------------------------------------------------
def test_wechsel_zum_selben_tag_ersetzt_den_ersteinrichtungssatz(db, mandant):
    """Der häufigste Fall — und der, an dem die Prüfbedingung zuschlägt.

    Die Ersteinrichtung legt einen Satz zum 1. Januar an. Stellt die Nutzerin
    unmittelbar danach fest, dass sie Kleinunternehmerin ist — ebenfalls zum
    1. Januar —, liesse sich der alte Satz nicht „am Vortag beenden":
    `CHECK (gueltig_bis >= gueltig_ab)` verbietet es.
    """
    _, mandant_id = mandant
    ergebnis = _setze(db, mandant)

    assert ergebnis["ersetzte_saetze"] == 1
    verlauf = mandant_dienst.verlauf(db, mandant_id)
    assert len(verlauf) == 1, "Der überholte Satz bleibt nicht daneben stehen"
    assert verlauf[0]["kleinunternehmer"] is True


def test_wechsel_zu_einem_spaeteren_tag_beendet_den_alten_satz(db, mandant):
    """Historisiert statt überschrieben: Die Zeit davor bleibt, wie sie war.

    Eine Voranmeldung aus dem Vorjahr muss auch nach dem Wechsel noch
    erklärbar sein.
    """
    _, mandant_id = mandant
    _setze(db, mandant, gueltig_ab=date(2025, 7, 1))

    verlauf = mandant_dienst.verlauf(db, mandant_id)
    assert len(verlauf) == 2
    neu, alt = verlauf
    assert neu["gueltig_ab"] == "2025-07-01" and neu["gueltig_bis"] is None
    assert alt["gueltig_bis"] == "2025-06-30", "Der alte Satz endet am Vortag"
    assert alt["kleinunternehmer"] is False


def test_status_zu_einem_stichtag(db, mandant):
    """Für einen alten Zeitraum gilt der Status von damals, nicht der von heute."""
    _, mandant_id = mandant
    _setze(db, mandant, gueltig_ab=date(2025, 7, 1))

    vorher = mandant_dienst.status(db, mandant_id, date(2025, 3, 15))
    nachher = mandant_dienst.status(db, mandant_id, date(2025, 9, 15))
    assert vorher is not None and vorher.kleinunternehmer is False
    assert nachher is not None and nachher.kleinunternehmer is True


def test_ohne_grund_wird_abgelehnt(db, mandant):
    """Der Wechsel verändert die Zuordnung sämtlicher Erlöse in der Anlage EÜR.
    Wer das in zwei Jahren nachvollziehen muss, braucht mehr als ein Häkchen."""
    with pytest.raises(mandant_dienst.MandantFehler, match="Grund"):
        _setze(db, mandant, grund="  ")


def test_unbekanntes_verfahren_wird_abgelehnt(db, mandant):
    with pytest.raises(mandant_dienst.MandantFehler, match="Besteuerungsverfahren"):
        _setze(db, mandant, ust_verfahren="VIELLEICHT")


def test_der_ersetzte_satz_steht_im_protokoll(db, mandant):
    """Ein Ersetzen löscht Wissen. Es gehört ins Audit-Log (§ 147 Abs. 1 Nr. 1 AO)."""
    _, mandant_id = mandant
    _setze(db, mandant)

    eintrag = db.execute(
        text(
            "SELECT aktion, objekt_typ, payload FROM audit_log"
            " WHERE mandant_id = :m AND aktion = 'AENDERE_UST_STATUS'"
            " ORDER BY zeitstempel DESC LIMIT 1"
        ),
        {"m": mandant_id},
    ).first()
    assert eintrag is not None, "Der Wechsel wurde nicht protokolliert"
    assert eintrag[1] == "MANDANT_UST_STATUS"
    nutzlast = eintrag[2]
    assert nutzlast["neu"]["kleinunternehmer"] is True
    assert nutzlast["ersetzt"], "Der überschriebene Satz fehlt im Protokoll"
    assert nutzlast["ersetzt"][0]["kleinunternehmer"] is False


# ---------------------------------------------------------------------------
# Was daran hängt
# ---------------------------------------------------------------------------
def test_der_schalter_erreicht_die_anlage_euer(db, mandant):
    """Der Grund, warum S6.4 nach S6.7 kommen musste: Die Zuordnung war
    richtig, aber nur über die Datenbank erreichbar."""
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="1200",
        haben_konto="8400",
        brutto=Decimal("1000.00"),
        steuerschluessel="0",
        datum=date(2025, 6, 15),
        buchungstext="Honorar",
    )
    db.commit()

    vorher = eur_dienst.berechnen(db, mandant_id=mandant_id, jahr=2025)
    _setze(db, mandant)
    nachher = eur_dienst.berechnen(db, mandant_id=mandant_id, jahr=2025)

    def zeile(a, nummer):
        return next(z.betrag for z in a.zeilen if z.zeile == nummer)

    assert zeile(vorher, "15") == Decimal("1000.00")
    assert zeile(vorher, "12") == Decimal("0.00")
    assert zeile(nachher, "12") == Decimal("1000.00")
    assert zeile(nachher, "15") == Decimal("0.00")


def test_kleinunternehmer_bekommt_keine_vorsteuer_in_die_voranmeldung(db, mandant):
    """Der schwerwiegendste Teil von S6.4.

    § 19 Abs. 1 Satz 4 UStG schließt den Vorsteuerabzug aus. Ohne Sperre lief
    die gebuchte Vorsteuer in die Zahllast und in Kennziffer 66 — die
    Voranmeldung wies eine Erstattung aus, auf die kein Anspruch besteht. Das
    wäre keine Anzeigefrage, sondern eine falsche Steueranmeldung.
    """
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4930",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2025, 6, 15),
        buchungstext="Bürobedarf",
    )
    db.commit()

    vorher = ustva_dienst.berechnen(db, mandant_id, 2025, monat=6)
    assert vorher["summen"]["vorsteuer"] == "19.00"
    assert any(z["kennziffer"] == "66" for z in vorher["zeilen"])
    assert vorher["summen"]["erstattung"] is True

    _setze(db, mandant)
    nachher = ustva_dienst.berechnen(db, mandant_id, 2025, monat=6)

    assert nachher["kleinunternehmer"] is True
    assert nachher["summen"]["vorsteuer"] == "0.00"
    assert not any(z["kennziffer"] == "66" for z in nachher["zeilen"]), (
        "Kennziffer 66 trägt den Vorsteuerabzug und bleibt bei § 19 UStG leer"
    )
    assert nachher["summen"]["zahllast"] == "0.00"
    assert nachher["summen"]["erstattung"] is False


def test_die_gesperrte_vorsteuer_wird_benannt_statt_verschwiegen(db, mandant):
    """Ein Betrag, der ohne Erklärung verschwindet, sieht nach einem Fehler
    aus. Er ist nicht verloren — er gehört als Teil der Anschaffungskosten auf
    das Aufwandskonto."""
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4930",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2025, 6, 15),
        buchungstext="Bürobedarf",
    )
    db.commit()
    _setze(db, mandant)

    a = ustva_dienst.berechnen(db, mandant_id, 2025, monat=6)

    assert a["nicht_abziehbare_vorsteuer"] == "19.00"
    assert len(a["gesperrt"]) == 1
    assert a["gesperrt"][0]["steuerschluessel"] == "9"
    zusammen = " ".join(a["hinweise"])
    assert "§ 19 Abs. 1 Satz 4 UStG" in zusammen
    assert "Aufwandskonto" in zusammen, "Wo der Betrag hingehört, gehört dazugesagt"


def test_bei_regelbesteuerung_bleibt_alles_wie_es_war(db, mandant):
    """Die Gegenprobe. Eine zu weit gefasste Sperre würde jedem
    Regelbesteuerer den Vorsteuerabzug nehmen — und das fiele erst auf, wenn
    das Finanzamt weniger erstattet als erwartet."""
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4930",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2025, 6, 15),
        buchungstext="Bürobedarf",
    )
    db.commit()

    a = ustva_dienst.berechnen(db, mandant_id, 2025, monat=6)
    assert a["kleinunternehmer"] is False
    assert a["summen"]["vorsteuer"] == "19.00"
    assert a["gesperrt"] == []
    assert a["nicht_abziehbare_vorsteuer"] == "0.00"

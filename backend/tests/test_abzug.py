"""Tests zu Bewirtung und Geschenken (S6.14, § 4 Abs. 5 S. 1 Nr. 1 und 2 EStG).

Schwerpunkte, an denen die Sache still falsch wuerde:

- **Der USt-Status entscheidet die Bemessung.** Regelunternehmer: 70 % vom
  Netto, Vorsteuer ganz. Kleinunternehmer: 70 % vom Brutto, keine Vorsteuer.
  Das Bewirtungsbeispiel aus SPEC § 7 in beiden Fassungen.
- **Die Summe geht immer auf** — fuer jeden Bruttobetrag, in beiden Welten
  (hypothesis).
- **Der Nachweis ist Pflicht** bei geschaeftlichem Anlass; ohne ihn wird nicht
  gebucht, weil die Buchung danach unveraenderbar waere.
- **Die Freigrenze kumuliert je Empfaenger und Jahr** — und ein Storno gibt
  den Betrag wieder frei.
- **Ueber der Grenze faellt auch die Vorsteuer weg** (§ 15 Abs. 1a UStG).
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import abzug  # noqa: E402
from app.services import eur  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import mandant as mandant_dienst  # noqa: E402
from app.services import storno as storno_dienst  # noqa: E402
from app.services.buchen import BuchungsFehler  # noqa: E402

TAG = date(2026, 3, 15)
NACHWEIS = abzug.Nachweis(
    ort="Ratskeller Musterstadt",
    teilnehmer="A. Kunde (Kunde GmbH), M. Muster",
    anlass="Abstimmung Projektangebot Webshop 2026",
)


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


def _mandant_anlegen(db, kleinunternehmer: bool):
    email = f"abzug-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Abzug-Test", None, 2026)
    mandant_dienst.setzen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        kleinunternehmer=kleinunternehmer,
        ust_verfahren="IST",
        gueltig_ab=date(2026, 1, 1),
        grund="Testaufbau",
        ip=None,
    )
    db.commit()
    return benutzer_id, mandant_id


@pytest.fixture()
def regel(db):
    return _mandant_anlegen(db, kleinunternehmer=False)


@pytest.fixture()
def klein(db):
    return _mandant_anlegen(db, kleinunternehmer=True)


def _positionen(db, buchung_id) -> list[tuple[str, str, Decimal]]:
    zeilen = db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
            " WHERE buchung_id = :b ORDER BY position_nr"
        ),
        {"b": buchung_id},
    ).all()
    return [(z[0], z[1], Decimal(z[2]).quantize(Decimal("0.01"))) for z in zeilen]


# ---------------------------------------------------------------------------
# Bewirtung — das Beispiel aus SPEC § 7 in beiden Welten
# ---------------------------------------------------------------------------
def test_bewirtung_regelunternehmer_ist_der_spec_satz(db, regel):
    benutzer_id, mandant_id = regel
    e = abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("119.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
        zahlungsweg="1200", nachweis=NACHWEIS,
    )
    pos = _positionen(db, e["buchung_id"])
    # Ein Kopf, vier Positionen: 70 / 19 / 30 / 119.
    assert sorted(pos) == sorted([
        ("4650", "S", Decimal("70.00")),
        ("1576", "S", Decimal("19.00")),
        ("4654", "S", Decimal("30.00")),
        ("1200", "H", Decimal("119.00")),
    ])
    assert e["abziehbar"] == "83.30" and e["nicht_abziehbar"] == "35.70"


def test_bewirtung_kleinunternehmer_teilt_das_brutto(db, klein):
    benutzer_id, mandant_id = klein
    e = abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("119.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
        zahlungsweg="1200", nachweis=NACHWEIS,
    )
    pos = _positionen(db, e["buchung_id"])
    # Kein 1576 — die Umsatzsteuer ist Betriebsausgabe (§ 9b Abs. 1 EStG).
    assert sorted(pos) == sorted([
        ("4650", "S", Decimal("83.30")),
        ("4654", "S", Decimal("35.70")),
        ("1200", "H", Decimal("119.00")),
    ])
    assert not any(k == "1576" for k, _, _ in pos)


def test_mitarbeiterbewirtung_wird_nicht_gekuerzt(db, regel):
    benutzer_id, mandant_id = regel
    v = abzug.bewirtung_vorschlag(
        db, mandant_id=mandant_id, brutto=Decimal("119.00"), datum=TAG,
        anlass_art="MITARBEITER", zahlungsweg="1200",
    )
    assert v["abziehbar"] == "119.00" and v["nicht_abziehbar"] == "0.00"
    assert [z["konto"] for z in v["zeilen"]] == ["4650", "1200"]
    # Das Konto ist ausdruecklich offen (SPEC ESTG-04) — der Vorbehalt muss da sein.
    assert any("ESTG-04" in s for s in v["vorbehalte"])


def test_nachweis_ist_pflicht_bei_geschaeftlichem_anlass(db, regel):
    benutzer_id, mandant_id = regel
    with pytest.raises(BuchungsFehler, match="Teilnehmer"):
        abzug.bewirtung_buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            brutto=Decimal("50.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
            zahlungsweg="1200",
            nachweis=abzug.Nachweis(ort="Ratskeller", teilnehmer=" ", anlass="Projektbesprechung Q2"),
        )
    # Und nichts gebucht:
    anzahl = db.execute(
        text("SELECT count(*) FROM bewirtung WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar()
    assert anzahl == 0


def test_anlass_muss_konkret_sein(db, regel):
    benutzer_id, mandant_id = regel
    with pytest.raises(BuchungsFehler, match="konkret"):
        abzug.bewirtung_buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            brutto=Decimal("50.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
            zahlungsweg="1200",
            nachweis=abzug.Nachweis(ort="Ratskeller", teilnehmer="A, B", anlass="Essen"),
        )


def test_mitarbeiterbewirtung_braucht_keinen_nachweis(db, regel):
    benutzer_id, mandant_id = regel
    e = abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("80.00"), datum=TAG, anlass_art="MITARBEITER",
        zahlungsweg="1000", nachweis=abzug.Nachweis(None, None, None),
    )
    art = db.execute(
        text("SELECT anlass_art FROM bewirtung WHERE buchung_id = :b"),
        {"b": e["buchung_id"]},
    ).scalar_one()
    assert art == "MITARBEITER"


def test_bewirtungen_verschwinden_mit_dem_storno(db, regel):
    benutzer_id, mandant_id = regel
    e = abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("119.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
        zahlungsweg="1200", nachweis=NACHWEIS,
    )
    assert len(abzug.bewirtungen(db, mandant_id, 2026)) == 1
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=e["buchung_id"], grund="Rechnung war privat",
    )
    assert abzug.bewirtungen(db, mandant_id, 2026) == []


def test_bewirtungsprotokoll_ist_unveraenderbar(db, regel):
    benutzer_id, mandant_id = regel
    e = abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("119.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
        zahlungsweg="1200", nachweis=NACHWEIS,
    )
    db.commit()
    with pytest.raises(Exception):
        db.execute(
            text("UPDATE bewirtung SET anlass = 'nachträglich' WHERE buchung_id = :b"),
            {"b": e["buchung_id"]},
        )
    db.rollback()


# ---------------------------------------------------------------------------
# Die Summe geht immer auf — ohne Datenbank, reine Rechnung
# ---------------------------------------------------------------------------
@settings(max_examples=300, deadline=None)
@given(
    cent=st.integers(min_value=1, max_value=100_000_000),
    prozent=st.sampled_from([Decimal("70.00"), Decimal("80.00"), Decimal("100.00")]),
)
def test_teilung_geht_cent_genau_auf(cent, prozent):
    brutto = Decimal(cent) / 100
    a, n = abzug.bewirtung_teilen(brutto, prozent)
    assert a + n == brutto
    assert a >= 0 and n >= 0
    assert a == a.quantize(Decimal("0.01")) and n == n.quantize(Decimal("0.01"))


@pytest.mark.parametrize("brutto", ["0.01", "0.03", "1.19", "119.00", "1234.57", "99999.99"])
def test_bewirtungssatz_geht_in_beiden_welten_auf(db, regel, klein, brutto):
    for _, mandant_id in (regel, klein):
        v = abzug.bewirtung_vorschlag(
            db, mandant_id=mandant_id, brutto=Decimal(brutto), datum=TAG,
            anlass_art="GESCHAEFTLICH", zahlungsweg="1200",
        )
        assert v["vorschau"]["ausgeglichen"], (brutto, v["vorschau"])
        assert v["vorschau"]["summe_soll"] == v["vorschau"]["summe_haben"]
        assert Decimal(v["abziehbar"]) + Decimal(v["nicht_abziehbar"]) == Decimal(brutto)


# ---------------------------------------------------------------------------
# Geschenke — Freigrenze je Empfaenger und Jahr
# ---------------------------------------------------------------------------
def _geschenk(db, wer, empfaenger, brutto, tag=TAG, **rest):
    benutzer_id, mandant_id = wer
    return abzug.geschenk_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        empfaenger=empfaenger, brutto=Decimal(brutto), datum=tag,
        zahlungsweg="1200", **rest,
    )


def test_geschenk_unter_der_grenze_ist_abziehbar_mit_vorsteuer(db, regel):
    e = _geschenk(db, regel, "Müller GmbH", "47.60")  # 40,00 netto
    assert e["abziehbar"] is True and e["konto"] == "4630"
    assert e["wert"] == "40.00"
    pos = _positionen(db, e["buchung_id"])
    assert ("1576", "S", Decimal("7.60")) in pos
    assert ("4630", "S", Decimal("40.00")) in pos


def test_zweites_geschenk_reisst_die_grenze_und_nennt_das_erste(db, regel):
    erstes = _geschenk(db, regel, "Müller GmbH", "47.60")           # 40,00
    zweites = _geschenk(db, regel, "  müller   gmbh ", "23.80")     # + 20,00 = 60 > 50
    assert zweites["abziehbar"] is False and zweites["konto"] == "4635"
    assert zweites["summe_neu"] == "60.00"
    pos = _positionen(db, zweites["buchung_id"])
    # Kein Vorsteuerabzug ueber der Grenze (§ 15 Abs. 1a UStG): voller Brutto.
    assert ("4635", "S", Decimal("23.80")) in pos
    assert not any(k == "1576" for k, _, _ in pos)
    # Das erste steht noch als abziehbar und muss genannt werden.
    assert any("früheren Geschenke" in w for w in zweites["warnungen"])
    assert erstes["abziehbar"] is True


def test_anderer_empfaenger_zaehlt_getrennt(db, regel):
    _geschenk(db, regel, "Müller GmbH", "47.60")
    e = _geschenk(db, regel, "Schulze KG", "47.60")
    assert e["abziehbar"] is True


def test_storno_gibt_die_grenze_wieder_frei(db, regel):
    benutzer_id, mandant_id = regel
    erstes = _geschenk(db, regel, "Müller GmbH", "47.60")
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=erstes["buchung_id"], grund="Doppelt erfasst",
    )
    e = _geschenk(db, regel, "Müller GmbH", "47.60")
    assert e["abziehbar"] is True and e["summe_neu"] == "40.00"


def test_kleinunternehmer_misst_brutto(db, klein):
    # 47,60 brutto: beim Regelunternehmer 40,00 netto (unter 50), beim
    # Kleinunternehmer 47,60 — noch darunter. 59,50 brutto = 50,00 netto:
    # Regel abziehbar (Freigrenze nicht ueberschritten), KU nicht.
    e = _geschenk(db, klein, "Müller GmbH", "59.50")
    assert e["wert"] == "59.50"
    assert e["abziehbar"] is False


def test_genau_die_grenze_ist_noch_abziehbar(db, regel):
    e = _geschenk(db, regel, "Müller GmbH", "59.50")  # exakt 50,00 netto
    assert e["abziehbar"] is True


def test_freigrenze_ist_jahresbezogen(db, regel):
    benutzer_id, mandant_id = regel
    # 2023: 35 EUR. 47,60 brutto = 40,00 netto > 35 → nicht abziehbar.
    buch.aktuelles_wirtschaftsjahr(db, mandant_id, 2023)
    v = abzug.geschenk_vorschlag(
        db, mandant_id=mandant_id, empfaenger="Müller GmbH",
        brutto=Decimal("47.60"), datum=date(2023, 6, 1), zahlungsweg="1200",
    )
    assert v["freigrenze"] == "35.00" and v["abziehbar"] is False


def test_geschenk_ohne_empfaenger_wird_abgewiesen(db, regel):
    with pytest.raises(BuchungsFehler, match="Empfänger"):
        _geschenk(db, regel, "   ", "10.00")


def test_uebersicht_zeigt_korrekturbedarf(db, regel):
    _, mandant_id = regel
    _geschenk(db, regel, "Müller GmbH", "47.60")
    _geschenk(db, regel, "Müller GmbH", "23.80")
    u = abzug.geschenke_uebersicht(db, mandant_id, 2026)
    assert u["freigrenze"] == "50.00"
    (m,) = [e for e in u["empfaenger"] if e["empfaenger"].casefold().startswith("müller")]
    assert m["anzahl"] == 2 and m["summe_wert"] == "60.00"
    assert m["ueberschritten"] is True and m["korrektur_noetig"] is True


def test_vorbehalt_wird_durchgereicht(db, regel):
    e = _geschenk(db, regel, "Müller GmbH", "10.00")
    assert any("noch nicht gegen" in w for w in e["warnungen"])


# ---------------------------------------------------------------------------
# Der Durchstich in die Anlage EÜR
# ---------------------------------------------------------------------------
def test_die_euer_zeigt_nur_den_abziehbaren_anteil(db, regel):
    """Der Befund vom 20.09.2026, als Test.

    Die Teilung oben stimmte immer — sie landete nur anschliessend wieder in
    einem Topf. `eur_2025.csv` ordnete den Bereich `4650;4659` geschlossen
    der Zeile 54 zu, und damit stand der nicht abziehbare Anteil (4654) neben
    dem abziehbaren (4650) in derselben Formularzeile. Der ausgewiesene
    Gewinn war um genau diesen Anteil zu niedrig.

    Unsichtbar war es, weil nichts danach aussah: Die Kontrollrechnung ging
    auf, das Formular war vollstaendig, die Summen stimmten in sich. Nur die
    Zahl, die ans Finanzamt geht, war falsch.

    Dieser Test prueft nicht die Zuordnungsdatei (das tut `test_lade_eur.py`),
    sondern die Wirkung: buchen, rechnen, nachsehen.
    """
    # 2025 und nicht TAG (2026): Eine Zuordnung gibt es bisher nur fuer den
    # Formularjahrgang 2025 — `eur_2025.csv` ist die einzige. Fuer 2026 wirft
    # `eur.berechnen` bewusst einen Fehler, statt mit den Zeilennummern des
    # Vorjahres zu rechnen. Das ist richtig so und zugleich der Grund, warum
    # dieser Test ein Jahr zurueckgeht.
    tag = date(2025, 3, 15)
    benutzer_id, mandant_id = _mandant_anlegen(db, kleinunternehmer=False)
    # Der Status aus dem Fixture gilt erst ab 2026; ohne einen fuer 2025
    # wuerde die Besteuerungsart nur angenommen und gewarnt.
    mandant_dienst.setzen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        kleinunternehmer=False, ust_verfahren="IST",
        gueltig_ab=date(2025, 1, 1), grund="Durchstich-Test", ip=None,
    )
    abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("119.00"), datum=tag, anlass_art="GESCHAEFTLICH",
        zahlungsweg="1200", nachweis=NACHWEIS,
    )
    db.commit()

    ergebnis = eur.berechnen(db, mandant_id=mandant_id, jahr=tag.year)
    zeile54 = next((z for z in ergebnis.zeilen if z.zeile == "63"), None)
    assert zeile54 is not None, "Zeile 63 (Bewirtung) fehlt in der Anlage EÜR"

    # 70,00 netto auf 4650 — nicht 100,00 und nicht 119,00.
    assert zeile54.betrag == Decimal("70.00"), (
        f"Zeile 63 weist {zeile54.betrag} aus. Erwartet sind 70,00 — der "
        "abziehbare Anteil. Steht hier 100,00, ist 4654 wieder mit "
        "zugeordnet und der Gewinn zu niedrig."
    )

    # Der nicht abziehbare Anteil verschwindet nicht: Er steht, wie im
    # amtlichen Vordruck, in der Spalte „nicht abziehbar" derselben Zeile
    # (Migration 0034) — erklaert, aber nicht in der Summe.
    assert zeile54.nicht_abziehbar == Decimal("30.00"), (
        "Die 30 % gehören in Zeile 63, Spalte „nicht abziehbar“"
    )
    assert ergebnis.gewinn == Decimal("-89.00"), "70,00 + 19,00 Vorsteuer, nicht 119,00"
    assert "4654" not in {k["konto_nr"] for k in ergebnis.nicht_zugeordnet}
    assert ergebnis.kontrolle["nicht_abziehbar"] == "30.00"
    # Bis zum 25.09.2026 meldete die Kontrollrechnung hier „geht um 60,00 €
    # nicht auf" — ein Fehlalarm bei jeder Bewirtung (Vorzeichen des Blocks
    # „nicht zugeordnet"). Der ausgewiesene Gewinn stimmte dabei.
    assert ergebnis.kontrolle["stimmt"] is True, ergebnis.kontrolle



def test_geschenk_ueber_der_freigrenze_steht_in_zeile_62_nicht_abziehbar(db):
    """Das Gegenstueck fuer Geschenke (§ 4 Abs. 5 S. 1 Nr. 1 EStG).

    Ueber der Freigrenze ist das Geschenk nicht abziehbar — und mit ihm die
    Vorsteuer. Es mindert den Gewinn nicht, wird aber im Vordruck erklaert:
    Zeile 62, Spalte „nicht abziehbar" (Migration 0034). Bis dahin stand es
    im Block der nicht zugeordneten Konten.
    """
    tag = date(2025, 5, 20)
    benutzer_id, mandant_id = _mandant_anlegen(db, kleinunternehmer=False)
    mandant_dienst.setzen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        kleinunternehmer=False, ust_verfahren="IST",
        gueltig_ab=date(2025, 1, 1), grund="Durchstich-Test", ip=None,
    )
    e = abzug.geschenk_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        empfaenger="Kunde GmbH", brutto=Decimal("119.00"), datum=tag,
        zahlungsweg="1200", gegenstand="Weinpräsent",
    )
    db.commit()
    assert e["abziehbar"] is False

    ergebnis = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    z62 = next(z for z in ergebnis.zeilen if z.zeile == "62")
    assert z62.betrag == Decimal("0.00"), "Nichts davon ist abziehbar"
    assert z62.nicht_abziehbar == Decimal("119.00"), "brutto — auch die Vorsteuer ist verloren"
    assert ergebnis.gewinn == Decimal("0.00"), "Ein nicht abziehbares Geschenk mindert nichts"
    assert "4635" not in {k["konto_nr"] for k in ergebnis.nicht_zugeordnet}
    assert ergebnis.kontrolle["stimmt"] is True, ergebnis.kontrolle

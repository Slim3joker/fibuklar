"""Tests der BWA.

Der Schwerpunkt liegt auf den Stellen, an denen eine Auswertung still falsch
wird: Vorzeichen, Kaskade, Storno und Vollstaendigkeit. Ein falscher Betrag
faellt auf. Ein Konto, das gar nicht mitgezaehlt wird, faellt nicht auf — die
Kaskade sieht dann vollstaendig aus und ist es nicht.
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
    email = f"bwa-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "BWA-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _buche(db, mandant, *, soll, haben, brutto, schluessel="0", tag=15, monat=3,
           text_="Test"):
    benutzer_id, mandant_id = mandant
    return buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=soll,
        haben_konto=haben,
        brutto=Decimal(brutto),
        steuerschluessel=schluessel,
        datum=date(2026, monat, tag),
        buchungstext=text_,
    ).buchung_id


def _zeile(a, schluessel):
    for z in a.zeilen:
        if z.schluessel == schluessel:
            return z
    return None


# ---------------------------------------------------------------------------
# Vorzeichen und Kaskade
# ---------------------------------------------------------------------------
def test_erloes_und_aufwand_ergeben_das_betriebsergebnis(db, mandant):
    """Der einfachste vollstaendige Fall: 1.000 rein, 400 raus, 600 uebrig."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3")
    _buche(db, mandant, soll="4930", haben="1200", brutto="476", schluessel="9")
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)

    # Netto, nicht brutto: 1190 / 1,19 = 1000; 476 / 1,19 = 400
    assert _zeile(a, "UMSATZ").periode == Decimal("1000.00")
    assert _zeile(a, "SONST_KOSTEN").periode == Decimal("400.00")
    assert _zeile(a, "GESAMTLEISTUNG").periode == Decimal("1000.00")
    assert _zeile(a, "BETRIEBSERGEBNIS").periode == Decimal("600.00")


def test_aufwand_mindert_das_ergebnis_statt_es_zu_erhoehen(db, mandant):
    """Das Vorzeichen der Aufwandsseite — die klassische Fehlerquelle.

    Wird der Aufwand addiert statt subtrahiert, sieht die BWA glaenzend aus
    und ist wertlos. Deshalb ein Fall, in dem das Ergebnis negativ sein MUSS.
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="119", schluessel="3")
    _buche(db, mandant, soll="4930", haben="1200", brutto="595", schluessel="9")
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    assert _zeile(a, "BETRIEBSERGEBNIS").periode == Decimal("-400.00"), (
        "100 Umsatz minus 500 Kosten muss -400 ergeben"
    )


def test_wareneinsatz_wird_vom_umsatz_abgezogen_und_ergibt_den_rohertrag(db, mandant):
    """Der Wareneinsatz ist genau der Block, der bisher fehlte: Die Klasse 3
    stand komplett auf NEUTRAL und waere nirgends aufgetaucht."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3")
    _buche(db, mandant, soll="3400", haben="1200", brutto="714", schluessel="9")
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    assert _zeile(a, "WARENEINSATZ").periode == Decimal("600.00")
    assert _zeile(a, "ROHERTRAG").periode == Decimal("400.00")
    # Rohertragsquote: 400 von 1000 = 40 %
    assert _zeile(a, "ROHERTRAG").quote == Decimal("40.00")


def test_deckungsbeitrag_zieht_die_variablen_kosten_ab(db, mandant):
    """S5.4: Zwischen betrieblichem Rohertrag und Betriebsergebnis steht der
    Deckungsbeitrag — betrieblicher Rohertrag minus die variablen Kosten
    (hier Fahrzeug), die festen Kosten (hier Personal) kommen erst danach.

    1000 Umsatz − 200 Fahrzeug (variabel) = 800 Deckungsbeitrag;
    800 − 300 Personal (fest) = 500 Betriebsergebnis.
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3")
    _buche(db, mandant, soll="4530", haben="1200", brutto="238", schluessel="9")  # Fahrzeug, variabel
    _buche(db, mandant, soll="4120", haben="1200", brutto="300", schluessel="0")  # Gehälter, fest
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    assert _zeile(a, "FAHRZEUG").periode == Decimal("200.00")
    assert _zeile(a, "DECKUNGSBEITRAG").periode == Decimal("800.00")
    assert _zeile(a, "BETRIEBSERGEBNIS").periode == Decimal("500.00")

    # Die variable Kostenzeile steht ÜBER dem Deckungsbeitrag, die feste
    # DARUNTER. Läge Personal über der DB-Linie, wäre der Deckungsbeitrag
    # falsch, obwohl das Betriebsergebnis stimmte.
    idx = {z.schluessel: i for i, z in enumerate(a.zeilen)}
    assert idx["FAHRZEUG"] < idx["DECKUNGSBEITRAG"] < idx["PERSONAL"] < idx["BETRIEBSERGEBNIS"]


def test_deckungsbeitrag_aendert_das_betriebsergebnis_nicht(db, mandant):
    """Die neue Stufe ist eine Einfügung, keine Umrechnung: Dieselben Buchungen
    ergeben dasselbe Betriebsergebnis wie vor S5.4 — nur mit einer
    Zwischensumme mehr."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3")
    _buche(db, mandant, soll="4530", haben="1200", brutto="238", schluessel="9")
    _buche(db, mandant, soll="4120", haben="1200", brutto="300", schluessel="0")
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    # Betriebsergebnis = Umsatz − alle Kosten, unabhängig von der DB-Linie.
    assert _zeile(a, "BETRIEBSERGEBNIS").periode == Decimal("500.00")


def test_storno_landet_im_monat_der_korrektur_nicht_rueckwirkend(db, mandant):
    """Ein Storno wird auf heute datiert, nicht auf das Datum des Originals.

    Das ist Absicht und der Grund, warum die BWA keinen Storno-Filter braucht:
    Der abgeschlossene Monat bleibt, wie er war — sonst waere eine einmal
    herausgegebene Auswertung nachtraeglich eine andere. Erst die kumulierte
    Spalte, die beide Monate umfasst, zeigt die Korrektur.
    """
    benutzer_id, mandant_id = mandant
    heute = date.today()
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3")
    zu_stornieren = _buche(
        db, mandant, soll="1200", haben="8400", brutto="2380", schluessel="3"
    )
    db.commit()

    maerz = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    assert _zeile(maerz, "UMSATZ").periode == Decimal("3000.00")

    storno_dienst.stornieren(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        buchung_id=zu_stornieren,
        grund="Test",
    )
    db.commit()

    maerz_danach = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    assert _zeile(maerz_danach, "UMSATZ").periode == Decimal("3000.00"), (
        "Der Maerz darf sich rueckwirkend nicht aendern"
    )

    # Der Storno steht im laufenden Monat und mindert dort den Umsatz.
    laufend = bwa_dienst.bwa(
        db, mandant_id=mandant_id, jahr=heute.year, monat=heute.month
    )
    assert _zeile(laufend, "UMSATZ").periode == Decimal("-2000.00")
    assert _zeile(laufend, "UMSATZ").kumuliert == Decimal("1000.00"), (
        "Kumuliert bleiben 3000 minus 2000 uebrig"
    )


def test_kumuliert_summiert_ab_jahresbeginn(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3", monat=1)
    _buche(db, mandant, soll="1200", haben="8400", brutto="2380", schluessel="3", monat=3)
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    assert _zeile(a, "UMSATZ").periode == Decimal("2000.00"), "nur Maerz"
    assert _zeile(a, "UMSATZ").kumuliert == Decimal("3000.00"), "Januar bis Maerz"


def test_ohne_vorjahr_bleibt_die_vergleichsspalte_leer(db, mandant):
    """Eine Null waere hier eine Falschaussage: Sie hiesse 'nichts umgesetzt'
    statt 'kein Vorjahr vorhanden'."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3")
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    assert _zeile(a, "UMSATZ").vorjahr is None


# ---------------------------------------------------------------------------
# Vormonatsvergleich (S5.5)
# ---------------------------------------------------------------------------
def test_vormonat_zeigt_den_vormonat(db, mandant):
    """Die Spalte Vormonat traegt den Umsatz des unmittelbar vorangehenden
    Monats — nicht den kumulierten Stand und nicht das Vorjahr."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3", monat=2)
    _buche(db, mandant, soll="1200", haben="8400", brutto="2380", schluessel="3", monat=3)
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    umsatz = _zeile(a, "UMSATZ")
    assert umsatz.periode == Decimal("2000.00")   # Maerz netto
    assert umsatz.vormonat == Decimal("1000.00")  # Februar netto
    assert umsatz.kumuliert == Decimal("3000.00")  # Jan-Maerz
    # Auch die Zwischensumme fuehrt den Vormonat mit.
    assert _zeile(a, "BETRIEBSERGEBNIS").vormonat == Decimal("1000.00")


def test_ohne_vormonat_bleibt_die_spalte_leer(db, mandant):
    """Im Januar ist der Vormonat der Dezember des Vorjahres. Gibt es dieses
    Wirtschaftsjahr nicht, ist die Spalte leer — eine Null hiesse 'nichts
    umgesetzt' statt 'kein Vormonat vorhanden'."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3", monat=1)
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=1)
    assert _zeile(a, "UMSATZ").vormonat is None


def test_januar_vergleicht_mit_dezember_des_vorjahres(db, mandant):
    """Der Sonderfall Januar: Der Vormonat liegt im vorigen Wirtschaftsjahr.
    Wird der falsch aus dem laufenden Jahr geholt, bleibt er leer oder falsch."""
    benutzer_id, mandant_id = mandant
    # Vorjahr anlegen und im Dezember 2025 buchen.
    buch.aktuelles_wirtschaftsjahr(db, mandant_id, 2025)
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="1200",
        haben_konto="8400",
        brutto=Decimal("1190"),
        steuerschluessel="3",
        datum=date(2025, 12, 15),
        buchungstext="Dezember-Umsatz",
    )
    _buche(db, mandant, soll="1200", haben="8400", brutto="2380", schluessel="3", monat=1)
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=1)
    umsatz = _zeile(a, "UMSATZ")
    assert umsatz.periode == Decimal("2000.00")    # Januar 2026
    assert umsatz.vormonat == Decimal("1000.00")   # Dezember 2025
    # Der Dezember 2025 ist der Vormonat, aber nicht das Vorjahr (das waere
    # Januar 2025 — dort steht nichts).
    assert umsatz.vorjahr == Decimal("0.00")


# ---------------------------------------------------------------------------
# Vollstaendigkeit
# ---------------------------------------------------------------------------
def test_jedes_erfolgskonto_ist_einer_gruppe_zugeordnet(db):
    """Was hier durchfaellt, fehlt spaeter in jeder Auswertung."""
    offen = db.execute(
        text(
            "SELECT count(*) FROM konto"
            " WHERE art IN ('ERTRAG','AUFWAND') AND bwa_position IS NULL"
            "   AND mandant_id IS NULL"
        )
    ).scalar()
    assert offen == 0, f"{offen} Erfolgskonten ohne BWA-Gruppe"


def test_kein_konto_liegt_in_zwei_gruppen(db):
    """Ueberschneidende Bereiche wuerden Betraege doppelt zaehlen. Die Summen
    saehen dabei plausibel aus — deshalb hier gegen die geladenen Daten."""
    doppelt = db.execute(
        text(
            """
            SELECT count(*) FROM bwa_bereich a
              JOIN bwa_bereich b
                ON a.id <> b.id
               AND length(a.von) = length(b.von)
               AND a.von <= b.bis AND b.von <= a.bis
            """
        )
    ).scalar()
    assert doppelt == 0, "Kontenbereiche ueberschneiden sich"


def test_wareneingang_und_zinsen_sind_erfolgswirksam(db):
    """Die Berichtigung der zu groben Ziffernkarte — Klasse 2 und 3 standen
    vollstaendig auf NEUTRAL."""
    def art(nummer):
        return db.execute(
            text("SELECT art FROM konto WHERE nummer = :n AND mandant_id IS NULL"),
            {"n": nummer},
        ).scalar()

    assert art("3400") == "AUFWAND", "Wareneingang ist Aufwand"
    assert art("2100") == "AUFWAND", "Zinsaufwand ist Aufwand"
    assert art("2650") == "ERTRAG", "Zinsertrag ist Ertrag"
    assert art("3970") == "AKTIV", "Bestaende sind Vermoegen, kein Aufwand"


def test_konto_ohne_gruppe_verschwindet_nicht(db, mandant):
    """Eine Luecke in der Gliederung darf Betraege nicht verschlucken.

    Erreichbar wird dieser Fall, sobald jemand `bwa_gliederung.csv` aendert
    und dabei einen Bereich verkleinert. Hier wird die Luecke kuenstlich
    erzeugt und danach wieder geschlossen.
    """
    _, mandant_id = mandant
    vorher = db.execute(
        text("SELECT bwa_position FROM konto WHERE nummer = '4930' AND mandant_id IS NULL")
    ).scalar()
    db.execute(
        text("UPDATE konto SET bwa_position = NULL"
             " WHERE nummer = '4930' AND mandant_id IS NULL")
    )
    db.commit()
    try:
        _buche(db, mandant, soll="4930", haben="1200", brutto="119", schluessel="9")
        db.commit()

        a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
        treffer = [z for z in a.nicht_zugeordnet if z["konto_nr"] == "4930"]
        assert treffer, "Das Konto darf nicht stillschweigend verschwinden"
        assert treffer[0]["betrag"] == "100.00"
        assert any("keinem Block zugeordnet" in h for h in a.hinweise)
        assert _zeile(a, "SONST_KOSTEN") is None, (
            "Ohne Gruppe darf der Betrag auch nicht heimlich in einer Gruppe landen"
        )
    finally:
        db.execute(
            text("UPDATE konto SET bwa_position = :p"
                 " WHERE nummer = '4930' AND mandant_id IS NULL"),
            {"p": vorher},
        )
        db.commit()


def test_hinweise_nennen_die_grenzen_der_zahl(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190", schluessel="3")
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=3)
    text_alle = " ".join(a.hinweise)
    assert "Anlage EÜR" in text_alle, "Der Unterschied zum steuerlichen Gewinn fehlt"
    assert "§ 4 Abs. 5 EStG" in text_alle, "Die Abzugsbeschraenkungen fehlen"
    assert "§ 11 EStG" in text_alle, "Die zeitliche Zuordnung fehlt"
    assert a.gliederung_verifiziert is False


def test_ohne_wirtschaftsjahr_klare_fehlermeldung(db, mandant):
    _, mandant_id = mandant
    with pytest.raises(ValueError, match="kein Wirtschaftsjahr"):
        bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2019, monat=3)


# ---------------------------------------------------------------------------
# Monatsverlauf fuer die Startseite
# ---------------------------------------------------------------------------
def test_monatsverlauf_stimmt_mit_der_bwa_ueberein(db, mandant):
    """Der Verlauf darf keine zweite Wahrheit sein.

    `monatsverlauf` rechnet nicht selbst: Es benutzt `_summen` und
    `_kaskadensaldo` — dieselben Bausteine, aus denen `bwa()` seine
    Zwischensummen bildet. Dieser Test haelt fest, dass das so bleibt, und
    zwar fuer JEDEN Monat: Ein Verlauf, der im November von der BWA abweicht,
    faellt sonst niemandem auf.

    Das ist die Zusicherung, mit der der Docstring von `dashboard.py`
    ueberhaupt stimmt: „Alle Zahlen kommen aus den bestehenden Diensten. Hier
    wird nichts neu gerechnet."
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="2380.00",
           schluessel="3", monat=2, text_="Erlös Februar")
    _buche(db, mandant, soll="4980", haben="1200", brutto="119.00",
           schluessel="9", monat=2, text_="Aufwand Februar")
    _buche(db, mandant, soll="1200", haben="8400", brutto="5950.00",
           schluessel="3", monat=7, text_="Erlös Juli")
    _buche(db, mandant, soll="4930", haben="1200", brutto="357.00",
           schluessel="9", monat=7, text_="Aufwand Juli")
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190.00",
           schluessel="3", monat=12, tag=28, text_="Erlös Dezember")
    db.commit()

    verlauf = bwa_dienst.monatsverlauf(db, mandant_id=mandant_id, jahr=2026)
    assert len(verlauf) == 12, "Der Verlauf hat nicht zwölf Monate"

    for eintrag in verlauf:
        monat = eintrag["monat"]
        a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=monat)
        # Als Decimal verglichen, nicht als Zeichenkette: Die BWA laesst
        # ihre Zwischensummen unquantisiert (ein leerer Monat ergibt dort
        # Decimal("0"), hier "0.00"). Der Wert ist derselbe, die Schreibweise
        # nicht — und geprueft wird der Wert.
        assert Decimal(eintrag["umsatz"]) == _zeile_wert(a, "UMSATZ"), (
            f"Umsatz weicht im Monat {monat} von der BWA ab"
        )
        assert Decimal(eintrag["ergebnis"]) == _zeile_wert(a, "BETRIEBSERGEBNIS"), (
            f"Betriebsergebnis weicht im Monat {monat} von der BWA ab"
        )

    # Und die Werte sind nicht durchweg null — sonst wuerde der Vergleich oben
    # trivial gruen.
    assert any(e["umsatz"] != "0.00" for e in verlauf)
    assert verlauf[1]["umsatz"] == "2000.00", "Februar fehlt im Verlauf"
    assert verlauf[6]["umsatz"] == "5000.00", "Juli fehlt im Verlauf"
    assert verlauf[11]["umsatz"] == "1000.00", "Dezember fehlt im Verlauf"


def _zeile_wert(a, schluessel):
    z = _zeile(a, schluessel)
    return z.periode if z else Decimal("0.00")


def test_monatsverlauf_ohne_wirtschaftsjahr_ist_leer(db, mandant):
    """Ein Jahr ohne Wirtschaftsjahr ist kein Fehler, sondern der Zustand
    eines frisch angelegten Mandanten. Die Startseite darf daran nicht
    scheitern."""
    _, mandant_id = mandant
    assert bwa_dienst.monatsverlauf(db, mandant_id=mandant_id, jahr=2019) == []


# ---------------------------------------------------------------------------
# B-16: kaufmaennisch runden
# ---------------------------------------------------------------------------
def test_quote_rundet_kaufmaennisch(db, mandant):
    """`quantize()` ohne Rundungsmodus nimmt den Kontext-Standard, und der ist
    ROUND_HALF_EVEN — Python rundet 0,5 zur GERADEN Zahl.

    Bei den Summen aus der Datenbank ist das folgenlos: Sie kommen als SUM
    ueber NUMERIC(15,2) schon zweistellig an, quantize ist dort ein
    Nulleingriff. Bei den Quoten ist es das nicht — eine Division hat beliebig
    viele Stellen, und dort entscheidet der Modus ueber die letzte.

    Der Fall ist so gewaehlt, dass beide Modi auseinandergehen:
    987,60 / 8.000,00 * 100 = 12,345 genau.
      ROUND_HALF_EVEN -> 12,34   (die 4 davor ist gerade)
      ROUND_HALF_UP   -> 12,35   (kaufmaennisch, und so rechnet dieses Projekt
                                  ueberall sonst: steuerlogik.py, anlage.py,
                                  eur.py)
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="8000.00",
           schluessel="0", monat=5, text_="Erlös")
    _buche(db, mandant, soll="4980", haben="1200", brutto="987.60",
           schluessel="0", monat=5, text_="Aufwand mit krummer Quote")
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=5)
    aufwand = next(
        (z for z in a.zeilen if not z.ist_summe and z.periode == Decimal("987.60")),
        None,
    )
    assert aufwand is not None, "Die Aufwandszeile fehlt in der BWA"
    assert aufwand.quote == Decimal("12.35"), (
        f"Quote {aufwand.quote} statt 12.35 — es wird wieder zur geraden Zahl "
        "gerundet statt kaufmännisch"
    )

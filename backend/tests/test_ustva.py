"""Tests der Umsatzsteuer-Voranmeldung.

Der wichtigste Test ist test_fehlende_kennziffer_faellt_auf: Ein Betrag, der
keiner Formularzeile zugeordnet werden kann, darf NICHT stillschweigend in
einer beliebigen Zeile landen. Eine sichtbare Lücke ist in einer Voranmeldung
erheblich harmloser als eine stille Falschzuordnung.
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
from app.services import buchen as buch  # noqa: E402
from app.services import ustva as dienst  # noqa: E402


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
    email = f"ustva-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "UStVA-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _aufwand(db, benutzer_id, mandant_id, brutto="119.00", tag=15):
    return buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal(brutto),
        steuerschluessel="9", datum=date(2026, 3, tag), buchungstext="Aufwand",
    ).buchung_id


def _erloes(db, benutzer_id, mandant_id, brutto="2380.00", tag=20):
    return buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="1200", haben_konto="8400", brutto=Decimal(brutto),
        steuerschluessel="3", datum=date(2026, 3, tag), buchungstext="Erlös",
    ).buchung_id


# ---------------------------------------------------------------------------
# Zeiträume
# ---------------------------------------------------------------------------
def test_zeitraum_monat():
    von, bis = dienst.zeitraum_grenzen(2026, 3, None)
    assert von == date(2026, 3, 1) and bis == date(2026, 4, 1)


def test_zeitraum_dezember_geht_ins_folgejahr():
    von, bis = dienst.zeitraum_grenzen(2026, 12, None)
    assert von == date(2026, 12, 1) and bis == date(2027, 1, 1)


def test_zeitraum_quartal():
    von, bis = dienst.zeitraum_grenzen(2026, None, 1)
    assert von == date(2026, 1, 1) and bis == date(2026, 4, 1)


def test_zeitraum_viertes_quartal():
    von, bis = dienst.zeitraum_grenzen(2026, None, 4)
    assert von == date(2026, 10, 1) and bis == date(2027, 1, 1)


def test_ungueltiger_monat():
    with pytest.raises(dienst.UStVAFehler):
        dienst.zeitraum_grenzen(2026, 13, None)


# ---------------------------------------------------------------------------
# Berechnung
# ---------------------------------------------------------------------------
def test_zahllast_aus_umsatz_minus_vorsteuer(db, mandant):
    benutzer_id, mandant_id = mandant
    _aufwand(db, benutzer_id, mandant_id)      # 19,00 Vorsteuer
    _erloes(db, benutzer_id, mandant_id)       # 380,00 Umsatzsteuer
    db.commit()

    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert e["summen"]["umsatzsteuer"] == "380.00"
    assert e["summen"]["vorsteuer"] == "19.00"
    assert e["summen"]["zahllast"] == "361.00"
    assert e["summen"]["erstattung"] is False


def test_erstattung_wird_als_solche_erkannt(db, mandant):
    """Mehr Vorsteuer als Umsatzsteuer: Das Finanzamt zahlt."""
    benutzer_id, mandant_id = mandant
    _aufwand(db, benutzer_id, mandant_id, brutto="1190.00")  # 190,00 Vorsteuer
    _erloes(db, benutzer_id, mandant_id, brutto="119.00")    # 19,00 Umsatzsteuer
    db.commit()

    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert e["summen"]["zahllast"] == "-171.00"
    assert e["summen"]["erstattung"] is True


def test_kennziffern_kommen_aus_den_stammdaten(db, mandant):
    benutzer_id, mandant_id = mandant
    _erloes(db, benutzer_id, mandant_id)
    _aufwand(db, benutzer_id, mandant_id)
    db.commit()

    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    kennziffern = {z["kennziffer"] for z in e["zeilen"]}
    # 81 = Bemessungsgrundlage 19 % Umsatz, 66 = Vorsteuerbetrag
    assert "81" in kennziffern
    assert "66" in kennziffern


def test_buchungen_ausserhalb_des_zeitraums_zaehlen_nicht(db, mandant):
    benutzer_id, mandant_id = mandant
    _erloes(db, benutzer_id, mandant_id, tag=20)  # März
    db.commit()

    april = dienst.berechnen(db, mandant_id, 2026, monat=4)
    assert april["summen"]["umsatzsteuer"] == "0.00"
    maerz = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert maerz["summen"]["umsatzsteuer"] == "380.00"


def test_quartal_fasst_die_monate_zusammen(db, mandant):
    benutzer_id, mandant_id = mandant
    _erloes(db, benutzer_id, mandant_id, tag=20)
    db.commit()
    q1 = dienst.berechnen(db, mandant_id, 2026, quartal=1)
    assert q1["summen"]["umsatzsteuer"] == "380.00"
    assert q1["zeitraum"]["bezeichnung"] == "Q1/2026"


def test_storno_mindert_die_zahllast(db, mandant):
    """Storno und Original heben sich auf — auch in der Voranmeldung."""
    from app.services import storno as storno_dienst

    benutzer_id, mandant_id = mandant
    b = _erloes(db, benutzer_id, mandant_id, tag=20)
    db.commit()
    vorher = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert vorher["summen"]["umsatzsteuer"] == "380.00"

    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=b, grund="Test"
    )
    db.commit()

    # Das Storno wird auf HEUTE gebucht, nicht rückwirkend — der März bleibt
    # deshalb unverändert. Das ist Absicht: eine bereits gemeldete Periode darf
    # sich nicht nachträglich ändern.
    maerz = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert maerz["summen"]["umsatzsteuer"] == "380.00"

    heute = date.today()
    laufend = dienst.berechnen(db, mandant_id, heute.year, monat=heute.month)
    assert Decimal(laufend["summen"]["umsatzsteuer"]) <= Decimal("0.00")


# ---------------------------------------------------------------------------
# Der wichtigste Fall: fehlende Zuordnung
# ---------------------------------------------------------------------------
def test_fehlende_kennziffer_faellt_auf(db, mandant):
    """Ein Steuerschlüssel ohne hinterlegte Kennziffer darf nicht still in
    irgendeiner Zeile landen. Er erscheint separat und mit Hinweis."""
    benutzer_id, mandant_id = mandant

    # Schlüssel mit Steuersatz, aber ohne Kennziffernzuordnung
    db.execute(
        text(
            "INSERT INTO steuerschluessel (schluessel, bezeichnung, art, steuersatz,"
            " konto_steuer, vorsteuerabzug, rechtsgrundlage, gueltig_ab, verifiziert)"
            " VALUES ('77', 'Testschlüssel ohne Kennziffer', 'VST', 19.00, '1576',"
            " true, 'nur für Tests', '2020-01-01', false)"
            " ON CONFLICT (schluessel, gueltig_ab) DO NOTHING"
        )
    )
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="77", datum=date(2026, 3, 10), buchungstext="Ohne Kennziffer",
    )
    db.commit()

    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    offene = [o["steuerschluessel"] for o in e["nicht_zugeordnet"]]
    assert "77" in offene, "Fehlende Zuordnung muss sichtbar sein"
    # Der Betrag zählt trotzdem in die Zahllast — sonst wäre die Summe falsch
    assert e["summen"]["vorsteuer"] == "19.00"
    assert any("zuordnen" in h for h in e["hinweise"])


def test_ungeprueft_zugeordnete_kennziffer_wird_gemeldet(db, mandant):
    benutzer_id, mandant_id = mandant
    db.execute(
        text(
            "INSERT INTO steuerschluessel (schluessel, bezeichnung, art, steuersatz,"
            " konto_steuer, vorsteuerabzug, ustva_kz_steuer, rechtsgrundlage,"
            " gueltig_ab, verifiziert)"
            " VALUES ('78', 'Ungeprüft zugeordnet', 'VST', 19.00, '1576', true, '66',"
            " 'nur für Tests', '2020-01-01', false)"
            " ON CONFLICT (schluessel, gueltig_ab) DO NOTHING"
        )
    )
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="78", datum=date(2026, 3, 11), buchungstext="Ungeprüft",
    )
    db.commit()

    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert any("nicht gegen den amtlichen Vordruck geprüft" in h for h in e["hinweise"])


# ---------------------------------------------------------------------------
# Kleinunternehmer (Befund UST-05)
# ---------------------------------------------------------------------------
def test_kleinunternehmer_ohne_reverse_charge_braucht_keine_voranmeldung(db, mandant):
    benutzer_id, mandant_id = mandant
    db.execute(
        text("UPDATE mandant_ust_status SET kleinunternehmer = true WHERE mandant_id = :m"),
        {"m": mandant_id},
    )
    db.commit()

    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert e["kleinunternehmer"] is True
    assert any("keine Voranmeldung abzugeben" in h for h in e["hinweise"])


def test_die_vorschau_sagt_dass_sie_nicht_uebermittelt(db, mandant):
    _, mandant_id = mandant
    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert "übermittelt nichts" in e["abgabe"]


def test_gleiche_kennziffer_wird_zusammengefasst(db, mandant):
    """Das Formular hat je Kennziffer genau eine Zeile. Vorsteuer aus 7 % und
    19 % laufen beide in Kennziffer 66 — stünden sie getrennt da, würde der
    zweite Wert beim Abtippen den ersten überschreiben."""
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="9", datum=date(2026, 3, 15), buchungstext="19 Prozent",
    )
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4930", haben_konto="1200", brutto=Decimal("107.00"),
        steuerschluessel="8", datum=date(2026, 3, 16), buchungstext="7 Prozent",
    )
    db.commit()

    e = dienst.berechnen(db, mandant_id, 2026, monat=3)
    kz66 = [z for z in e["zeilen"] if z["kennziffer"] == "66"]
    assert len(kz66) == 1, "Kennziffer 66 darf nur einmal erscheinen"
    assert kz66[0]["betrag"] == "26.00", "7,00 + 19,00 müssen summiert sein"


# ---------------------------------------------------------------------------
# Zeitliche Zuordnung — S6.3, erste Teilaufgabe
#
# Der Befund: Die UStVA grenzte den Meldezeitraum ueber das Buchungsdatum ab.
# Nach § 13 Abs. 1 Nr. 1a S. 1 UStG entsteht die Steuer bei Soll-Besteuerung
# aber mit Ablauf des Voranmeldungszeitraums, in dem die LEISTUNG ausgefuehrt
# wurde (Fundstelle im Projekt: docs/EUR_MVP0.md:135).
# ---------------------------------------------------------------------------
def _erloes_mit(db, benutzer_id, mandant_id, datum, leistungsdatum, brutto="2380.00"):
    return buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="1200", haben_konto="8400", brutto=Decimal(brutto),
        steuerschluessel="3", datum=datum, leistungsdatum=leistungsdatum,
        buchungstext="Erlös",
    ).buchung_id


def _aufwand_mit(db, benutzer_id, mandant_id, datum, leistungsdatum, brutto="119.00"):
    return buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal(brutto),
        steuerschluessel="9", datum=datum, leistungsdatum=leistungsdatum,
        buchungstext="Aufwand",
    ).buchung_id


def _ust(ergebnis):
    return Decimal(ergebnis["summen"]["umsatzsteuer"])


def _vst(ergebnis):
    return Decimal(ergebnis["summen"]["vorsteuer"])


def test_leistung_im_juni_erfasst_im_juli_meldet_juni(db, mandant):
    """Der Beispielfall des Befunds, und der eigentliche Regressionsschutz.

    Eine am 30.06. erbrachte, am 03.07. erfasste Leistung gehoert in die
    Voranmeldung Juni. Vorher stand sie im Juli — periodenfremd, und beim
    Jahreswechsel im falschen Veranlagungszeitraum.

    Beide Richtungen im selben Test: Der Juni muss sie haben UND der Juli darf
    sie nicht haben. Ein Test, der nur die erste Haelfte prueft, bliebe gruen,
    wenn die Buchung in beiden Zeitraeumen erschiene.
    """
    benutzer_id, mandant_id = mandant
    _erloes_mit(db, benutzer_id, mandant_id, date(2026, 7, 3), date(2026, 6, 30))
    db.commit()

    juni = dienst.berechnen(db, mandant_id, 2026, monat=6)
    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)

    assert _ust(juni) == Decimal("380.00"), "Die Leistung fehlt im Juni"
    assert _ust(juli) == Decimal("0.00"), "Die Leistung steht noch im Juli"


def test_vorsteuer_bleibt_am_buchungsdatum(db, mandant):
    """Die Vorsteuer wandert bewusst NICHT mit.

    § 15 Abs. 1 S. 1 Nr. 1 UStG stellt auf den SPAETEREN der beiden Zeitpunkte
    Leistungsbezug und ordnungsgemaesse Rechnung ab (docs/EUR_MVP0.md:138) —
    eine andere Regel als § 13 Abs. 1 Nr. 1a S. 1 UStG. Das Leistungsdatum ist
    im Regelfall der FRUEHERE; eine pauschale Umstellung zoege die Vorsteuer
    eine Periode nach vorn. Das waere keine Korrektur, sondern eine neue
    Falschzuordnung — und sie traefe den Regelfall.

    Dieser Test haelt die bewusste Nichtumsetzung fest. Ohne ihn sieht der
    Unterschied zwischen UST und VST wie ein vergessener Zweig aus.
    """
    benutzer_id, mandant_id = mandant
    _aufwand_mit(db, benutzer_id, mandant_id, date(2026, 7, 3), date(2026, 6, 30))
    db.commit()

    assert _vst(dienst.berechnen(db, mandant_id, 2026, monat=6)) == Decimal("0.00")
    assert _vst(dienst.berechnen(db, mandant_id, 2026, monat=7)) == Decimal("19.00")


def test_gemischter_beleg_teilt_sich_auf_zwei_zeitraeume(db, mandant):
    """Ein Buchungskopf, zwei Entstehungszeitpunkte.

    Das ist der Fall, der belegt, warum das Ergebnis NICHT in ein Kopffeld
    `ust_periode` passt (docs/EUR_MVP0.md:139): Der Zeitpunkt haengt an der
    Position, weil er von der Art des Steuerschluessels abhaengt. Dieselbe
    Begruendung, mit der Befund ARCH-01 den Steuerschluessel an die Position
    verschoben hat.
    """
    benutzer_id, mandant_id = mandant
    buch.buchen_zeilen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        zeilen=[
            buch.ZeileEingabe(konto_nr="1200", soll_haben="S", betrag=Decimal("2380.00")),
            buch.ZeileEingabe(
                konto_nr="8400", soll_haben="H", betrag=Decimal("2380.00"),
                steuerschluessel="3",
            ),
        ],
        datum=date(2026, 7, 3), leistungsdatum=date(2026, 6, 30),
        buchungstext="Erlös mit Leistung im Juni",
    )
    buch.buchen_zeilen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        zeilen=[
            buch.ZeileEingabe(
                konto_nr="4980", soll_haben="S", betrag=Decimal("119.00"),
                steuerschluessel="9",
            ),
            buch.ZeileEingabe(konto_nr="1200", soll_haben="H", betrag=Decimal("119.00")),
        ],
        datum=date(2026, 7, 3), leistungsdatum=date(2026, 6, 30),
        buchungstext="Aufwand mit Leistung im Juni",
    )
    db.commit()

    juni = dienst.berechnen(db, mandant_id, 2026, monat=6)
    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)

    assert _ust(juni) == Decimal("380.00") and _vst(juni) == Decimal("0.00")
    assert _ust(juli) == Decimal("0.00") and _vst(juli) == Decimal("19.00")


def test_verschiebung_wird_in_beiden_zeitraeumen_benannt(db, mandant):
    """Die Sonde muss beide Richtungen sehen.

    Der Zeitraum, der eine Buchung GEWINNT, faellt auf. Der Zeitraum, der eine
    VERLIERT, sinkt lautlos — und genau dessen Zahl hat der Nutzer
    moeglicherweise schon ins ELSTER-Portal getippt. Ein Aggregat ueber die
    Ergebnismenge der Hauptabfrage kann die zweite Richtung baulich nicht
    sehen; deshalb eine eigene Abfrage mit einer ODER-Klammer.
    """
    benutzer_id, mandant_id = mandant
    _erloes_mit(db, benutzer_id, mandant_id, date(2026, 7, 3), date(2026, 6, 30))
    db.commit()

    juni = dienst.berechnen(db, mandant_id, 2026, monat=6)
    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)

    assert any("zählen in diesen Zeitraum" in h for h in juni["hinweise"]), (
        "Der Juni sagt nicht, dass eine Buchung zugewandert ist"
    )
    assert any("zählen aber in einen anderen" in h for h in juli["hinweise"]), (
        "Der Juli sagt nicht, dass eine Buchung abgewandert ist"
    )


def test_ohne_leistungsdatum_zaehlt_der_buchungsmonat_und_wird_benannt(db, mandant):
    """Ein fehlendes Leistungsdatum darf nicht dazu fuehren, dass eine Buchung
    aus JEDEM Meldezeitraum herausfaellt — lautlos waere das der teuerste
    Ausgang. Der Ersatzwert ist das Buchungsdatum, und die App sagt, wie oft
    sie ihn benutzt hat."""
    benutzer_id, mandant_id = mandant
    _erloes_mit(db, benutzer_id, mandant_id, date(2026, 7, 3), None)
    db.commit()

    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)
    assert _ust(juli) == Decimal("380.00")
    assert _ust(dienst.berechnen(db, mandant_id, 2026, monat=6)) == Decimal("0.00")
    assert any("kein Leistungsdatum erfasst" in h for h in juli["hinweise"])


def test_storno_folgt_dem_leistungsdatum_des_originals(db, mandant):
    """Der Korrekturweg darf die Meldung nicht selbst zerreissen.

    Original mit Leistungsdatum 30.06., erfasst und storniert am selben Tag im
    Juli: Buchte das Storno auf „heute" als Leistungsdatum, meldete der Juni
    einen Umsatz, den es nie gab, und der Juli eine negative
    Bemessungsgrundlage. Mit dem geerbten Leistungsdatum stehen beide im
    selben Zeitraum und heben sich auf.
    """
    from app.services import storno as storno_dienst

    benutzer_id, mandant_id = mandant
    buchung_id = _erloes_mit(
        db, benutzer_id, mandant_id, date(2026, 7, 3), date(2026, 6, 30)
    )
    db.commit()
    assert _ust(dienst.berechnen(db, mandant_id, 2026, monat=6)) == Decimal("380.00")

    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=buchung_id, grund="Betrag war falsch",
    )
    db.commit()

    juni = dienst.berechnen(db, mandant_id, 2026, monat=6)
    assert _ust(juni) == Decimal("0.00"), "Original und Storno heben sich nicht auf"

    heute = date.today()
    laufend = dienst.berechnen(db, mandant_id, heute.year, monat=heute.month)
    assert _ust(laufend) >= Decimal("0.00"), (
        "Der laufende Monat traegt eine negative Bemessungsgrundlage aus dem Storno"
    )


def _ist_besteuerung(db, benutzer_id, mandant_id):
    from app.services import mandant as mandant_dienst

    mandant_dienst.setzen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        kleinunternehmer=False, ust_verfahren="IST",
        gueltig_ab=date(2026, 1, 1),
        grund="Antrag nach § 20 UStG bewilligt",
    )
    db.commit()


def _erloes_auf_forderung(db, benutzer_id, mandant_id, datum):
    """Ein Erlös, an dem keine Zahlung hängt — „Forderungen an Erlöse"."""
    return buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="1400", haben_konto="8400", brutto=Decimal("2380.00"),
        steuerschluessel="3", datum=datum, buchungstext="Rechnung ohne Zahlung",
    ).buchung_id


def _beleg_nr(db, buchung_id):
    return db.execute(
        text("SELECT beleg_nr FROM buchung WHERE id = :b"), {"b": buchung_id}
    ).scalar_one()


def test_ist_besteuerung_zaehlt_die_zahlung_nicht_die_leistung(db, mandant):
    """Leistung im Juni, Geld auf der Bank im Juli: Die Steuer gehoert in den Juli.

    Das ist der Kern von § 13 Abs. 1 Nr. 1b UStG. Eine Buchung gegen die Bank
    ist eine Zahlung, ihr Buchungsdatum die Vereinnahmung. Das Leistungsdatum
    darf hier NICHT wirken — es zoege die Steuer genau in den Monat, in dem
    noch kein Geld da war.

    Und still muss es dabei sein: Der Hinweis in jeder Voranmeldung, dass die
    Ist-Besteuerung nicht gerechnet werde, war bis hierhin die Wahrheit
    (Befund B-10) und waere ab jetzt eine Falschaussage. Ebenso die Hinweise
    zum Leistungsdatum, die nur bei Soll-Besteuerung etwas bedeuten.
    """
    benutzer_id, mandant_id = mandant
    _ist_besteuerung(db, benutzer_id, mandant_id)
    _erloes_mit(db, benutzer_id, mandant_id, date(2026, 7, 3), None)
    _erloes_mit(db, benutzer_id, mandant_id, date(2026, 7, 10), date(2026, 6, 30))
    db.commit()

    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)
    assert juli["ust_verfahren"] == "IST"
    assert _ust(juli) == Decimal("760.00")
    assert _ust(dienst.berechnen(db, mandant_id, 2026, monat=6)) == Decimal("0.00")
    assert juli["ohne_zahlung"] == []
    assert not any("Ist-Besteuerung" in h for h in juli["hinweise"])
    assert not any("Leistungsdatum" in h for h in juli["hinweise"])


def test_ist_besteuerung_benennt_den_erloes_ohne_zahlung(db, mandant):
    """Ein Erlös gegen Forderungen: Wann gezahlt wurde, weiss niemand.

    Er bleibt in der Summe — herausnehmen hiesse, ihn aus jeder Voranmeldung
    zu streichen — und wird mit Belegnummer benannt, damit man ihn findet. Die
    Buchung gegen die Bank im selben Monat steht NICHT in der Liste; sonst
    waere die Liste die Menge aller Erloese und sagte nichts.
    """
    benutzer_id, mandant_id = mandant
    _ist_besteuerung(db, benutzer_id, mandant_id)
    ohne = _erloes_auf_forderung(db, benutzer_id, mandant_id, date(2026, 7, 8))
    _erloes_mit(db, benutzer_id, mandant_id, date(2026, 7, 9), None)
    db.commit()

    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)
    assert _ust(juli) == Decimal("760.00")
    assert [z["buchung_id"] for z in juli["ohne_zahlung"]] == [str(ohne)]
    nr = _beleg_nr(db, ohne)
    hinweis = next(h for h in juli["hinweise"] if "Ist-Besteuerung" in h)
    assert f"Beleg {nr}" in hinweis
    assert "1 Buchung(en)" in hinweis


def test_ist_besteuerung_storno_ohne_zahlung_wird_mitbenannt(db, mandant):
    """Das Storno eines Erloeses ohne Zahlung hat ebenfalls keine Zahlung.

    Beide gehoeren in die Liste ihres Zeitraums. Wuerde nur das Original
    benannt, saehe die Korrektur aus wie ein Erloes, der nie geklaert wurde.
    """
    from app.services import storno as storno_dienst

    benutzer_id, mandant_id = mandant
    _ist_besteuerung(db, benutzer_id, mandant_id)
    heute = date.today()
    ohne = _erloes_auf_forderung(db, benutzer_id, mandant_id, heute)
    db.commit()
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=ohne, grund="Rechnung falsch",
    )
    db.commit()

    zeitraum = dienst.berechnen(db, mandant_id, heute.year, monat=heute.month)
    storno_id = db.execute(
        text("SELECT id FROM buchung WHERE stornobuchung_von_id = :b"), {"b": ohne}
    ).scalar_one()
    benannt = {z["buchung_id"] for z in zeitraum["ohne_zahlung"]}
    assert benannt == {str(ohne), str(storno_id)}
    assert _ust(zeitraum) == Decimal("0.00")


def test_ist_besteuerung_wertabgabe_braucht_keine_zahlung(db, mandant, archiv):
    """Die Wertabgabe hat nie eine Zahlung — ihre Steuer entsteht mit der
    Ausfuehrung, auch bei Ist-Besteuerung (§ 13 Abs. 1 Nr. 2 UStG).

    Sie laeuft „Privat an Erloes" und beruehrt kein Geldkonto. Ohne die
    Ausnahme stuende jede Privatnutzung als ungeklaerter Fall in der Liste.
    Die Steuer selbst muss aber in genau diesem Monat stehen.
    """
    from app.services import wertabgabe as wa

    benutzer_id, mandant_id = mandant
    _ist_besteuerung(db, benutzer_id, mandant_id)
    wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2026, 7, 15),
        betrag=Decimal("100.00"), eingabeart="NETTO",
        beschreibung="Warenentnahme",
    )
    db.commit()

    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)
    assert _ust(juli) == Decimal("19.00")
    assert juli["ohne_zahlung"] == []


def test_soll_besteuerung_kennt_keine_liste_ohne_zahlung(db, mandant):
    """Bei Soll-Besteuerung ist die Zahlung gleichgueltig — dieselbe Buchung
    gegen Forderungen ist dort der Normalfall und kein Befund."""
    benutzer_id, mandant_id = mandant
    _erloes_auf_forderung(db, benutzer_id, mandant_id, date(2026, 7, 8))
    db.commit()

    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)
    assert juli["ust_verfahren"] == "SOLL"
    assert juli["ohne_zahlung"] == []
    assert not any("Ist-Besteuerung" in h for h in juli["hinweise"])


def test_geldkonten_sind_gekennzeichnet(db):
    """Die Liste im Lader und die Datenbank sagen dasselbe.

    Stuende das Kennzeichen nirgends — etwa weil der Lader nach Migration 0035
    nicht lief —, benennte die UStVA bei Ist-Besteuerung JEDEN Erloes als
    „ohne Zahlung". Laut, aber falsch.
    """
    from app.seed.lade_skr03 import GELDKONTEN

    gekennzeichnet = set(
        db.execute(
            text("SELECT nummer FROM konto WHERE mandant_id IS NULL AND geldkonto")
        ).scalars()
    )
    assert gekennzeichnet == set(GELDKONTEN)
    for kein_geld in ("1360", "1390", "1400", "1600", "1800"):
        assert kein_geld not in gekennzeichnet


def test_ohne_hinterlegten_status_bleibt_es_beim_buchungsdatum(db, mandant):
    """Fuer ein Jahr vor der Ersteinrichtung gibt es keinen USt-Status.

    Die Abfrage lieferte dort frueher schlicht None. Seit sie zwei Spalten
    liest, wuerde ein unbedachtes Entpacken einen TypeError werfen — und die
    Route nimmt jedes Jahr entgegen. Geraten wird auch nicht: ohne Status
    bleibt es beim Buchungsdatum, und ein Hinweis sagt es.
    """
    benutzer_id, mandant_id = mandant
    frueher = dienst.berechnen(db, mandant_id, 2019, monat=7)
    assert frueher["ust_verfahren"] is None
    assert any("kein Umsatzsteuer-Status" in h for h in frueher["hinweise"])


def test_bestandszeile_ohne_leistungsdatum_faellt_nicht_heraus(db, mandant):
    """Zeilen, die per rohem SQL ohne Leistungsdatum entstanden sind, muessen
    im Meldezeitraum ihres Buchungsdatums erscheinen. Regressionsschutz gegen
    einen spaeteren Umbau, der den COALESCE fuer entbehrlich haelt."""
    benutzer_id, mandant_id = mandant
    wj_id = db.execute(
        text("SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = 2026"),
        {"m": mandant_id},
    ).scalar_one()
    nr = db.execute(
        text(
            "UPDATE nummernkreis SET naechste_nr = naechste_nr + 1"
            " WHERE wj_id = :wj AND art = 'BELEG' RETURNING naechste_nr - 1"
        ),
        {"wj": wj_id},
    ).scalar_one()
    b_id = db.execute(
        text(
            "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum,"
            " buchungstext, created_by)"
            " VALUES (:m, :wj, :nr, :d, 'Rohzeile ohne Leistungsdatum', :u)"
            " RETURNING id"
        ),
        {"m": mandant_id, "wj": wj_id, "nr": nr, "d": date(2026, 7, 3), "u": benutzer_id},
    ).scalar_one()
    for pos, konto, sh, betrag, schl, satz, stb in (
        (1, "1200", "S", "2380.00", None, None, None),
        (2, "8400", "H", "2000.00", "3", "19.00", "380.00"),
        (3, "1776", "H", "380.00", None, None, None),
    ):
        db.execute(
            text(
                "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr,"
                " soll_haben, betrag, steuerschluessel, steuersatz, steuerbetrag)"
                " VALUES (:b, :p, :k, :sh, :be, :s, :sa, :st)"
            ),
            {"b": b_id, "p": pos, "k": konto, "sh": sh, "be": betrag,
             "s": schl, "sa": satz, "st": stb},
        )
    db.commit()

    assert db.execute(
        text("SELECT leistungsdatum FROM buchung WHERE id = :b"), {"b": b_id}
    ).scalar() is None

    juli = dienst.berechnen(db, mandant_id, 2026, monat=7)
    assert _ust(juli) == Decimal("380.00"), "Die Rohzeile ist aus dem Zeitraum gefallen"


def test_summe_der_monate_gleich_dem_jahr(db, mandant):
    """Keine Buchung darf durch die Umstellung doppelt oder gar nicht zaehlen.

    Beispielbasiert statt hypothesis, weil die Faelle eine Datenbank brauchen:
    Monatsgrenze, Jahresgrenze und der Normalfall.
    """
    benutzer_id, mandant_id = mandant
    faelle = [
        (date(2026, 7, 3), date(2026, 6, 30)),   # ueber die Monatsgrenze
        (date(2026, 3, 15), date(2026, 3, 15)),  # Normalfall
        (date(2026, 1, 5), None),                # ohne Leistungsdatum
        (date(2026, 12, 28), date(2026, 12, 28)),
    ]
    for datum, ld in faelle:
        _erloes_mit(db, benutzer_id, mandant_id, datum, ld, brutto="1190.00")
    db.commit()

    jahr = _ust(dienst.berechnen(db, mandant_id, 2026))
    monate = sum(
        _ust(dienst.berechnen(db, mandant_id, 2026, monat=m)) for m in range(1, 13)
    )
    assert jahr == monate, f"Jahr {jahr} != Summe der Monate {monate}"
    assert jahr == Decimal("760.00"), "Es sind nicht alle vier Buchungen enthalten"


# ---------------------------------------------------------------------------
# Zwei Fälle, die nicht dasselbe sind
# ---------------------------------------------------------------------------
def test_die_beiden_offenen_faelle_sagen_was_mit_der_zahllast_geschieht(db, mandant):
    """Die Seite behauptete für beide Fälle dasselbe, und für einen war es falsch.

    `nicht_zugeordnet` sammelt zwei verschiedene Zustände:

    (a) Der Steuerschlüssel ist für das Buchungsdatum nicht hinterlegt. Die
        Berechnung überspringt dann per `continue` die Summenbildung — der
        Betrag fehlt im Formular UND in der Zahllast, die Vorschau ist um ihn
        zu niedrig.
    (b) Der Schlüssel ist hinterlegt, hat aber keine Kennziffer. Der Betrag
        zählt in die Zahllast und fehlt nur im Formular.

    Der Unterschied ist genau die Frage, die den Nutzer interessiert, und die
    Oberfläche hat pauschal (b) für beide behauptet — auf dem Bildschirm, von
    dem er ins ELSTER-Portal abschreibt. `in_zahllast` trägt die Unterscheidung
    jetzt bis zur Anzeige.

    Der Schlüssel wird je Lauf neu gewürfelt: Steuerschlüssel sind global, und
    die Testdatenbank räumt nach Bauart nicht auf (conftest: Buchungen sind
    unveränderbar, es gibt kein DELETE). Ein fester Schlüssel träfe beim
    zweiten Lauf auf seine eigene Hinterlassenschaft.
    """
    benutzer_id, mandant_id = mandant
    schluessel = f"T{sec.secrets.token_hex(3)}"

    try:
        # Fall (b): Schlüssel mit Art, ohne Kennziffer.
        db.execute(
            text(
                "INSERT INTO steuerschluessel (schluessel, bezeichnung, art,"
                " steuersatz, konto_steuer, vorsteuerabzug, rechtsgrundlage,"
                " gueltig_ab, verifiziert)"
                " VALUES (:s, 'Ohne Kennziffer', 'VST', 19.00, '1576',"
                " true, 'nur für Tests', '2020-01-01', false)"
            ),
            {"s": schluessel},
        )
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
            steuerschluessel=schluessel, datum=date(2026, 5, 10),
            buchungstext="Fall b",
        )
        db.commit()

        e = dienst.berechnen(db, mandant_id, 2026, monat=5)
        fall_b = next(
            o for o in e["nicht_zugeordnet"] if o["steuerschluessel"] == schluessel
        )
        assert fall_b["in_zahllast"] is True
        assert Decimal(e["summen"]["vorsteuer"]) == Decimal("19.00"), (
            "Fall (b) muss in der Zahllast stehen"
        )

        # Fall (a): Der Schlüssel wird NACH dem Buchen ungültig gestellt, sodass
        # der LEFT JOIN in der Auswertung keine Art mehr findet. Denselben
        # Zustand erzeugt ein zurückgezogener Schlüssel oder ein
        # Jahrgangswechsel.
        db.execute(
            text(
                "UPDATE steuerschluessel SET gueltig_bis = '2020-12-31'"
                " WHERE schluessel = :s"
            ),
            {"s": schluessel},
        )
        db.commit()

        e2 = dienst.berechnen(db, mandant_id, 2026, monat=5)
        fall_a = next(
            o for o in e2["nicht_zugeordnet"] if o["steuerschluessel"] == schluessel
        )
        assert fall_a["in_zahllast"] is False, (
            "Ein Schlüssel ohne hinterlegte Art fällt aus der Summenbildung heraus"
        )
        assert Decimal(e2["summen"]["vorsteuer"]) == Decimal("0.00"), (
            "Der Betrag darf jetzt NICHT mehr in der Zahllast stehen"
        )
        assert "zu niedrig" in fall_a["grund"], (
            "Der Grund muss sagen, dass die Vorschau um diesen Betrag zu niedrig ist"
        )
    finally:
        db.rollback()
        db.execute(
            text("DELETE FROM steuerschluessel WHERE schluessel = :s"),
            {"s": schluessel},
        )
        db.commit()

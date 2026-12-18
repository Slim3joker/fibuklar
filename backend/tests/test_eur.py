"""Tests der Anlage EÜR.

Der Schwerpunkt liegt auf der Bruttomethode. Sie ist der Unterschied zwischen
der Buchhaltung und dem, was das Finanzamt sehen will, und die Stelle, an der
eine EÜR still falsch wird: Die Umsatzsteuer ist hier kein durchlaufender
Posten, und Zahlung und Erstattung stehen auf demselben Konto.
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
from app.services import anlage as anl  # noqa: E402
from app.services import auswertung as bwa_dienst  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import eur  # noqa: E402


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
    email = f"eur-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "EÜR-Test", None, 2025)
    db.commit()
    return benutzer_id, mandant_id


def _buche(db, mandant, *, soll, haben, brutto, schluessel="0", monat=6, tag=15,
           text_="Test", jahr=2025):
    benutzer_id, mandant_id = mandant
    return buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=soll,
        haben_konto=haben,
        brutto=Decimal(brutto),
        steuerschluessel=schluessel,
        datum=date(jahr, monat, tag),
        buchungstext=text_,
    )


def _zeile(a, nummer):
    for z in a.zeilen:
        if z.zeile == nummer:
            return z
    return None


# ---------------------------------------------------------------------------
# Der Pflichtfall: Erstattung UND Zahlung im selben Jahr
# ---------------------------------------------------------------------------
def test_erstattung_und_zahlung_werden_nicht_saldiert(db, mandant):
    """Der von der Spezifikation ausdrücklich verlangte Testfall.

    Wer im selben Jahr 1.000 € an das Finanzamt gezahlt und 300 € erstattet
    bekommen hat, trägt 1.000 € in Zeile 58 und 300 € in Zeile 18. Wer
    saldiert, füllt beide Zeilen falsch — und das Ergebnis stimmt trotzdem,
    weshalb es sonst niemandem auffällt.
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1780", haben="1200", brutto="1000.00",
           monat=2, text_="USt-Vorauszahlung Januar")
    _buche(db, mandant, soll="1200", haben="1780", brutto="300.00",
           monat=5, text_="USt-Erstattung April")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "58").betrag == Decimal("1000.00"), "Zeile 58: gezahlt"
    assert _zeile(a, "18").betrag == Decimal("300.00"), "Zeile 18: erstattet"
    assert _zeile(a, "58").betrag != Decimal("700.00"), "Nicht saldieren"


def test_umsatzsteuer_vorjahr_zaehlt_wie_die_vorauszahlungen(db, mandant):
    """Am 15.11.2026 im Abgleich mit der übermittelten EÜR gefunden: Die
    USt-Erstattung für das Vorjahr stand auf 1790 „Umsatzsteuerverbindlichkeiten
    Vorjahr" und kam in keiner Zeile vor. Die App wies 653,39 € zu wenig aus,
    und die Kontrollrechnung ging trotzdem auf, weil sie die Umsatzsteuerzeilen
    aus demselben Mapping nimmt. 1790 und 1791 laufen wie 1780 bis 1789: im
    Haben erstattet (Zeile 18), im Soll gezahlt (Zeile 58)."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="1790", brutto="653.39",
           monat=9, text_="USt-Erstattung Vorjahr")
    _buche(db, mandant, soll="1790", haben="1200", brutto="200.00",
           monat=3, text_="USt-Nachzahlung Vorjahr")
    _buche(db, mandant, soll="1200", haben="1791", brutto="50.00",
           monat=4, text_="USt-Erstattung frühere Jahre")
    _buche(db, mandant, soll="1791", haben="1200", brutto="25.00",
           monat=5, text_="USt-Nachzahlung frühere Jahre")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "18").betrag == Decimal("703.39"), "Zeile 18: erstattet (1790, 1791)"
    assert _zeile(a, "58").betrag == Decimal("225.00"), "Zeile 58: gezahlt (1790, 1791)"
    assert a.gewinn == Decimal("478.39")
    assert a.kontrolle["stimmt"] is True, a.kontrolle


def test_zuordnung_traegt_eine_echte_fundstelle(db):
    """Keine Schein-Fundstelle. Am 15.11.2026 gefunden: Der Lader schrieb den
    Platzhalter „eur_$1.csv“ statt „eur_2025.csv“. Seit A1a (Entscheidung
    06.12.2026) schreibt er auch keinen Dateinamen mehr: Eine Fundstelle ist
    entweder eine echte Quelle aus der CSV-Spalte 11 oder NULL. Ein Dateiname
    belegt nichts und ließe die Zuordnung geprüft aussehen."""
    zeilen = db.execute(
        text("SELECT veranlagungszeitraum, fundstelle FROM eur_mapping")
    ).all()
    assert zeilen, "Keine Zuordnung geladen"
    for jahr, fundstelle in zeilen:
        assert fundstelle is None or (
            ".csv" not in fundstelle and "$1" not in fundstelle
        ), (jahr, fundstelle)


def test_vereinnahmte_umsatzsteuer_ist_betriebseinnahme(db, mandant):
    """Bruttomethode: Die 1.900 € Umsatzsteuer aus einer Rechnung über
    11.900 € brutto sind Betriebseinnahme, nicht durchlaufender Posten."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="11900.00", schluessel="3")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "15").betrag == Decimal("10000.00"), "netto in Zeile 15"
    assert _zeile(a, "17").betrag == Decimal("1900.00"), "USt in Zeile 17"
    assert _zeile(a, "90").betrag == Decimal("11900.00"), (
        "Der Überschuss enthält die Umsatzsteuer — das ist die Bruttomethode"
    )


def test_gezahlte_vorsteuer_ist_betriebsausgabe(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, soll="4930", haben="1200", brutto="1190.00", schluessel="9")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "51").betrag == Decimal("1000.00"), "netto, Bürobedarf in Zeile 51 (Arbeitsmittel)"
    assert _zeile(a, "57").betrag == Decimal("190.00"), "Vorsteuer gesondert"
    assert _zeile(a, "90").betrag == Decimal("-1190.00")


def test_eur_gewinn_weicht_vom_bwa_ergebnis_ab_und_das_ist_richtig(db, mandant):
    """Die beiden Zahlen sind verschieden, und beide stimmen. Genau der
    Unterschied, den der Hinweis unter der Auswertung erklärt."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="11900.00", schluessel="3")
    _buche(db, mandant, soll="4930", haben="1200", brutto="1190.00", schluessel="9")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    b = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2025, monat=12)
    betriebsergebnis = [z for z in b.zeilen if z.schluessel == "BETRIEBSERGEBNIS"][0]

    assert betriebsergebnis.kumuliert == Decimal("9000.00"), "netto"
    assert _zeile(a, "90").betrag == Decimal("10710.00"), "brutto"
    # 9.000 netto + 1.900 vereinnahmte USt − 190 gezahlte Vorsteuer = 10.710
    assert _zeile(a, "90").betrag == (
        betriebsergebnis.kumuliert + Decimal("1900.00") - Decimal("190.00")
    )


# ---------------------------------------------------------------------------
# Kontrollrechnung und Vollstaendigkeit
# ---------------------------------------------------------------------------
def test_kontrollrechnung_geht_auf(db, mandant):
    """Eine nachrechenbare Identität statt eines guten Gefühls."""
    benutzer_id, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="23800.00", schluessel="3")
    _buche(db, mandant, soll="3400", haben="1200", brutto="5950.00", schluessel="9", monat=3)
    _buche(db, mandant, soll="4210", haben="1200", brutto="1190.00", schluessel="9", monat=4)
    _buche(db, mandant, soll="1780", haben="1200", brutto="2000.00", monat=7)
    anl.anlegen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        bezeichnung="Laptop", anschaffungsdatum=date(2025, 1, 5),
        ak_netto=Decimal("1200.00"), methode="LINEAR",
        nutzungsdauer_jahre=3, anlagekonto="0420",
    )
    db.commit()
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2025)
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert a.kontrolle["stimmt"] is True, (
        f"Kontrollrechnung geht nicht auf: {a.kontrolle}"
    )
    assert Decimal(a.kontrolle["differenz"]) == Decimal("0.00")
    assert _zeile(a, "33").betrag == Decimal("400.00"), "Die AfA muss im Formular stehen"


def test_konto_ohne_zeile_verschwindet_nicht(db, mandant):
    """Eine Lücke im Mapping darf keinen Betrag verschlucken. Beim Finanzamt
    fällt so etwas erst in der Prüfung auf."""
    _, mandant_id = mandant
    # 2700 ist ein Ertragskonto der neutralen Klasse und in eur_2025.csv
    # keiner Zeile zugeordnet.
    _buche(db, mandant, soll="1200", haben="2700", brutto="500.00", monat=8)
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    treffer = [o for o in a.nicht_zugeordnet if o["konto_nr"] == "2700"]
    assert treffer, "Das Konto darf nicht stillschweigend fehlen"
    assert treffer[0]["betrag"] == "500.00"
    assert any("keiner Formularzeile" in h for h in a.hinweise)
    # Trotz der Lücke muss die Kontrollrechnung aufgehen — sie rechnet den
    # nicht zugeordneten Betrag ausdrücklich heraus.
    assert a.kontrolle["stimmt"] is True


def test_nicht_zugeordneter_aufwand_bricht_die_kontrollrechnung_nicht(db, mandant):
    """Das Gegenstueck zum Test darueber — und der Fall, den er nicht abdeckte.

    Bis zum 25.09.2026 zog die Kontrollrechnung den Block „nicht zugeordnet"
    ohne Vorzeichen ab. Fuer einen Ertrag stimmt das; ein Aufwand steht dort
    aber ebenfalls positiv und muss dem Gewinn wieder HINZUgerechnet werden.
    Seit 4654 (30 % der Bewirtung) keiner Zeile mehr zugeordnet ist, meldete
    die Anlage EÜR deshalb bei JEDER Bewirtung „Die Kontrollrechnung geht um
    60,00 € nicht auf" — das Doppelte des Betrags, obwohl der ausgewiesene
    Gewinn stimmte. Eine Kontrolle, die grundlos anschlaegt, wird ignoriert.
    """
    _, mandant_id = mandant
    # 2300 „Sonstige Aufwendungen" — nach der Kontenart-Berichtigung ein
    # Aufwandskonto, und bewusst keiner Zeile zugeordnet (Klasse 2).
    _buche(db, mandant, soll="2300", haben="1200", brutto="30.00", monat=3)
    _buche(db, mandant, soll="1200", haben="8400", brutto="119.00", schluessel="3", monat=4)
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert [o["konto_nr"] for o in a.nicht_zugeordnet] == ["2300"]
    assert a.gewinn == Decimal("119.00"), "Der Aufwand ohne Zeile mindert den Gewinn nicht"
    assert a.kontrolle["stimmt"] is True, f"Fehlalarm: {a.kontrolle}"
    assert not any("Kontrollrechnung geht" in h for h in a.hinweise)


def test_leere_zeilen_bleiben_stehen(db, mandant):
    """Beim Abschreiben ins Formular ist eine leere Zeile eine Information:
    Sie sagt, dass hier nichts hingehört, und nicht, dass sie vergessen
    wurde."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190.00", schluessel="3")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "30") is not None, "Personalkosten fehlen als Zeile"
    assert _zeile(a, "30").betrag == Decimal("0.00")


# ---------------------------------------------------------------------------
# Jahrgangsbindung und Vorbehalt
# ---------------------------------------------------------------------------
def test_mapping_haengt_am_veranlagungszeitraum(db):
    """Der Grund, warum das Jahr im Schlüssel steht: Was 2025 Zeile 15 ist,
    kann 2026 Zeile 16 sein. Ein Jahrgang ohne Formular darf nicht
    stillschweigend das Schema eines anderen Jahres benutzen."""
    jahre = set(
        db.execute(text("SELECT DISTINCT veranlagungszeitraum FROM eur_zeile")).scalars()
    )
    assert {2025, 2026} <= jahre

    # Keine Zuordnung ohne eigenen Formularjahrgang — und kein Jahrgang, der
    # mehr Zuordnungen trägt, als seine Datei hat (2025 und 2026 je 113: die 111
    # von früher und die zwei Zeilen für 1790/1791, EUR-18-01).
    mit_zuordnung = set(
        db.execute(text("SELECT DISTINCT veranlagungszeitraum FROM eur_mapping")).scalars()
    )
    assert mit_zuordnung <= jahre
    for jahr in (2025, 2026):
        assert db.execute(
            text("SELECT count(*) FROM eur_mapping WHERE veranlagungszeitraum = :j"),
            {"j": jahr},
        ).scalar() == 113


def test_fehlender_jahrgang_meldet_sich_deutlich(db, mandant):
    _, mandant_id = mandant
    db.execute(
        text(
            "INSERT INTO wirtschaftsjahr (mandant_id, jahr, beginnt_am, endet_am)"
            " VALUES (:m, 2019, '2019-01-01', '2019-12-31')"
        ),
        {"m": mandant_id},
    )
    db.commit()
    with pytest.raises(ValueError, match="kein Formular hinterlegt"):
        eur.berechnen(db, mandant_id=mandant_id, jahr=2019)


def test_hinweise_nennen_die_grenzen(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190.00", schluessel="3")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    alle = " ".join(a.hinweise)
    # Zwei Aussagen, getrennt: Die Zeilennummern sind gegen den amtlichen
    # Vordruck 2025 geprueft — die Kontenzuordnung nicht. Faellt der zweite
    # Vorbehalt weg, sieht die Auswertung geprueft aus, obwohl niemand
    # nachgesehen hat, ob 4930 wirklich in Zeile 51 gehoert.
    assert a.verifiziert is True, "Die Zeilen 2025 sind gegen den Vordruck geprüft"
    assert a.zuordnung_verifiziert is False
    assert "NICHT gegen DATEV" in alle, "Der Vorbehalt zur Kontenzuordnung fehlt"
    assert "§ 4 Abs. 5 Satz 1 Nr. 2 EStG" in alle, "Die Bewirtungskürzung fehlt"
    assert "Übermittelt wird nichts" in alle


def test_kein_wirtschaftsjahr_klare_meldung(db, mandant):
    _, mandant_id = mandant
    with pytest.raises(ValueError, match="kein Wirtschaftsjahr"):
        eur.berechnen(db, mandant_id=mandant_id, jahr=2099)


# ---------------------------------------------------------------------------
# Der Kontenbereich der unentgeltlichen Wertabgaben (8900 ff.)
#
# Die Zeilennummern 20 und 21 sind seit dem 25.09.2026 gegen den amtlichen
# Vordruck 2025 geprueft (BMF-Schreiben vom 29.08.2025; siehe Kopf von
# app/seed/eur_2025.csv). Gesichert wird hier die KONTENZUORDNUNG: welche
# Konten in dieselbe Zeile fallen und welche nicht — die ist weiterhin nicht
# gegen DATEV geprueft.
# ---------------------------------------------------------------------------
def test_nicht_steuerbare_umsaetze_erhoehen_die_entnahmen_nicht(db, mandant):
    """8950 ist kein Entnahmekonto und darf nicht als Entnahme gezaehlt werden.

    Die alte Zuordnung `MAP;2025;21;8900;8999` zog den gesamten Kontenbereich
    in die Entnahmezeile. Darin liegt aber auch 8950 (nicht steuerbare
    Umsaetze, § 24 UStG). Ein Mandant mit Innenumsaetzen bekam damit eine
    still zu hohe Entnahme ausgewiesen — zu hohe Betriebseinnahmen, zu hoher
    Gewinn, und nichts im Formular, das darauf hingewiesen haette. Genau das
    macht den Fehler gefaehrlich: Er faellt nicht auf, weil die Summen
    weiterhin plausibel aussehen.
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8950", brutto="700.00",
           monat=3, text_="Nicht steuerbarer Innenumsatz")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "21").betrag == Decimal("0.00"), (
        "8950 ist in der Entnahmezeile gelandet — der Bereich 8900-8999 ist zurück"
    )
    offen = [o for o in a.nicht_zugeordnet if o["konto_nr"] == "8950"]
    assert offen, (
        "Ohne Zuordnung muss das Konto im Block der nicht zugeordneten Konten "
        "auftauchen — verschwiegen werden darf der Betrag nicht"
    )
    assert offen[0]["betrag"] == "700.00"
    assert a.kontrolle["stimmt"] is True


def test_bestandsveraenderung_erhoeht_die_entnahmen_nicht(db, mandant):
    """8960 ist eine Bestandsveraenderung, keine Entnahme.

    Zweiter Teil desselben Fehlers wie bei 8950: Der Bereich 8950-8999
    enthaelt neben den nicht steuerbaren Umsaetzen auch die
    Bestandsveraenderungen (8960/8970/8975) und die aktivierten
    Eigenleistungen (8980-8994). Der alte Bereich zog sie alle in Zeile 21.
    Wer unfertige Erzeugnisse bucht, haette die Bestandsveraenderung als
    Sachentnahme im Formular wiedergefunden.
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8960", brutto="1250.00",
           monat=11, text_="Bestandsveränderung unfertige Erzeugnisse")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "21").betrag == Decimal("0.00"), (
        "Eine Bestandsveränderung ist als Entnahme ausgewiesen"
    )
    offen = [o for o in a.nicht_zugeordnet if o["konto_nr"] == "8960"]
    assert offen and offen[0]["betrag"] == "1250.00"
    assert a.kontrolle["stimmt"] is True


def test_echte_entnahmen_stehen_weiter_in_zeile_21(db, mandant):
    """Die Gegenprobe: Der engere Bereich darf nicht zu eng geraten sein.

    Beim Herausschneiden von 8950 aufwaerts und der Kfz-Konten zerfiel der
    eine Bereich in drei (8900-8920, 8922-8923, 8925-8949). Eine falsch
    gesetzte Grenze wuerde echte Entnahmen aus dem Formular kippen — sie
    wuerden dann still im Block der nicht zugeordneten Konten landen und im
    Ueberschuss fehlen. Das waere der umgekehrte Fehler und genauso wenig
    sichtbar. Geprueft werden deshalb der erste Bereich (8905 ohne USt,
    8910 mit 19 %) und die beiden Bereiche dahinter (8922 Telefonnutzung,
    8940 unentgeltliche Zuwendung).
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1800", haben="8905", brutto="500.00",
           monat=4, text_="Entnahme von Gegenständen ohne USt")
    _buche(db, mandant, soll="1800", haben="8910", brutto="1190.00",
           schluessel="3", monat=5, text_="Warenentnahme 19 %")
    _buche(db, mandant, soll="1800", haben="8922", brutto="238.00",
           schluessel="3", monat=6, text_="Private Telefonnutzung")
    _buche(db, mandant, soll="1800", haben="8940", brutto="119.00",
           schluessel="3", monat=7, text_="Unentgeltliche Zuwendung von Waren")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    # 500 ohne USt + 1.000 + 200 + 100 netto = 1.800
    assert _zeile(a, "21").betrag == Decimal("1800.00"), (
        "Ein echtes Entnahmekonto fehlt in der Entnahmezeile"
    )
    entnahmekonten = {"8905", "8910", "8922", "8940"}
    verirrt = entnahmekonten & {o["konto_nr"] for o in a.nicht_zugeordnet}
    assert not verirrt, f"Entnahmekonten ohne Zuordnung: {sorted(verirrt)}"
    assert a.kontrolle["stimmt"] is True


def test_private_kfz_nutzung_steht_getrennt_von_den_uebrigen_entnahmen(db, mandant):
    """8921 gehoert in die eigene Kfz-Zeile, nicht in die Sammelzeile.

    Vorher gab es die Zeile fuer die private Kfz-Nutzung ueberhaupt nicht;
    der Nutzungswert lief in der Sammelzeile der sonstigen Entnahmen mit.
    Das Formular verlangt ihn getrennt, und wer die Aufstellung abschreibt,
    haette den Betrag in der falschen Zeile eingetragen, ohne es zu merken.
    8921 und 8922 sind Nachbarn im Kontenrahmen und trennen Fahrzeug- von
    Telefonnutzung — eine um eins verrutschte Bereichsgrenze vertauscht die
    beiden Zeilen lautlos, deshalb wird hier beides zusammen gebucht.
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1800", haben="8921", brutto="2380.00",
           schluessel="3", monat=8, text_="Private Kfz-Nutzung")
    _buche(db, mandant, soll="1800", haben="8922", brutto="119.00",
           schluessel="3", monat=8, text_="Private Telefonnutzung")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "20") is not None, "Die Zeile für die Kfz-Nutzung fehlt"
    assert _zeile(a, "20").betrag == Decimal("2000.00"), "8921 gehört in die Kfz-Zeile"
    assert _zeile(a, "21").betrag == Decimal("100.00"), (
        "Nur die Telefonnutzung gehört in die Sammelzeile — die Kfz-Nutzung nicht"
    )
    assert a.kontrolle["stimmt"] is True


def test_zweites_fahrzeugkonto_landet_in_derselben_zeile(db, mandant):
    """8924 ist das zweite SKR03-Konto mit dem Zusatz FahrzeugNutzung.

    Es steht hinter der Luecke 8922-8923 und ist beim Aufteilen des Bereichs
    leicht zu uebersehen. Wird nur 8921 zugeordnet, faellt die Kfz-Nutzung
    ohne Umsatzsteuer aus dem Formular heraus und taucht als nicht
    zugeordnetes Konto auf — der Ueberschuss waere zu niedrig.
    """
    _, mandant_id = mandant
    _buche(db, mandant, soll="1800", haben="8924", brutto="900.00",
           monat=9, text_="Fahrzeugnutzung ohne USt")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "20").betrag == Decimal("900.00")
    assert _zeile(a, "21").betrag == Decimal("0.00")
    assert not [o for o in a.nicht_zugeordnet if o["konto_nr"] == "8924"]


# ---------------------------------------------------------------------------
# S6.7 — die Besteuerungsart entscheidet über die Zeile
#
# Der Referenz-Mandant, den der Plan verlangt: dieselben Buchungen, einmal in
# jeder Besteuerungswelt, mit bekanntem Erwartungswert je Zeile.
#
# Der Fehler, den diese Tests festhalten, war unsichtbar. Zeile 12 hatte keine
# einzige Zuordnung; die Erlöse einer Kleinunternehmerin liefen über 8000-8099
# in Zeile 15 („Umsatzsteuerpflichtige Betriebseinnahmen"). Das Formular sah
# vollständig aus, die Kontrollrechnung ging auf, der Gewinn stimmte — nur die
# Aufteilung war falsch. Bemerkt hätte es frühestens das Finanzamt.
# ---------------------------------------------------------------------------
def _als_kleinunternehmer(db, mandant_id, ab=date(2025, 1, 1)) -> None:
    """Setzt den USt-Status. Historisiert, wie die Tabelle es vorsieht.

    Zwei Faelle, und der zweite ist der, an dem die Pruefbedingung der Tabelle
    zuschlaegt: Beginnt der neue Status am selben Tag wie der alte, laesst sich
    der alte nicht „am Vortag beenden" — `gueltig_bis >= gueltig_ab` waere
    verletzt. Dann wird er ersetzt statt beendet. Wer S6.4 baut (den Schalter
    fuer den Kleinunternehmer-Modus), braucht genau diese Fallunterscheidung.
    """
    vortag = date.fromordinal(ab.toordinal() - 1)
    db.execute(
        text(
            "DELETE FROM mandant_ust_status"
            " WHERE mandant_id = :m AND gueltig_bis IS NULL AND gueltig_ab >= :ab"
        ),
        {"m": mandant_id, "ab": ab},
    )
    db.execute(
        text(
            "UPDATE mandant_ust_status SET gueltig_bis = :vortag"
            " WHERE mandant_id = :m AND gueltig_bis IS NULL AND gueltig_ab <= :vortag"
        ),
        {"m": mandant_id, "vortag": vortag},
    )
    db.execute(
        text(
            "INSERT INTO mandant_ust_status (mandant_id, ust_verfahren,"
            " kleinunternehmer, gueltig_ab, grund)"
            " VALUES (:m, 'SOLL', true, :ab, 'Test § 19 UStG')"
        ),
        {"m": mandant_id, "ab": ab},
    )
    db.commit()


def test_regelbesteuerung_bucht_erloese_in_zeile_15(db, mandant):
    """Die Ausgangslage — und die Gegenprobe zum Test darunter."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190.00", schluessel="3")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)

    assert a.besteuerungsart == "REGELBESTEUERUNG"
    assert _zeile(a, "15").betrag == Decimal("1000.00")
    assert _zeile(a, "12").betrag == Decimal("0.00"), (
        "Zeile 12 ist nur für Kleinunternehmer"
    )
    # Die Umsatzsteuer steht bei Regelbesteuerung gesondert in Zeile 17.
    assert _zeile(a, "17").betrag == Decimal("190.00")


def test_kleinunternehmer_bucht_dieselben_erloese_in_zeile_12(db, mandant):
    """Derselbe Umsatz, andere Besteuerungsart, andere Zeile.

    Das ist der eigentliche Regressionstest: Vor der Korrektur stand dieser
    Betrag auch hier in Zeile 15, weil `kleinunternehmer` an keiner Stelle
    gelesen wurde.
    """
    _, mandant_id = mandant
    _als_kleinunternehmer(db, mandant_id)
    _buche(db, mandant, soll="1200", haben="8400", brutto="1000.00", schluessel="0")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)

    assert a.besteuerungsart == "KLEINUNTERNEHMER"
    assert _zeile(a, "12").betrag == Decimal("1000.00")
    assert _zeile(a, "15").betrag == Decimal("0.00"), (
        "Bei § 19 UStG bleiben die Zeilen 15 bis 18 leer"
    )
    assert _zeile(a, "16").betrag == Decimal("0.00")


def test_beim_kleinunternehmer_gilt_das_erloeskonto_trotzdem_als_zugeordnet(db, mandant):
    """Die Falle beim Filtern: Wird der Filter in der Aggregation gesetzt, aber
    nicht in der Suche nach nicht zugeordneten Konten, taucht dasselbe Konto in
    beiden Listen auf — der Betrag stünde in Zeile 12 UND im Block „fehlt im
    Überschuss". Doppelt gezählt sieht ein Leser sofort; hier wäre es nur
    doppelt genannt und damit verwirrend statt falsch. Trotzdem falsch genug.
    """
    _, mandant_id = mandant
    _als_kleinunternehmer(db, mandant_id)
    _buche(db, mandant, soll="1200", haben="8400", brutto="1000.00", schluessel="0")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert "8400" not in [n["konto_nr"] for n in a.nicht_zugeordnet]


def test_die_besteuerungsart_steht_als_hinweis_im_ergebnis(db, mandant):
    """Wer die Zahlen prüft, muss sehen, welche Annahme dahintersteht."""
    _, mandant_id = mandant
    _als_kleinunternehmer(db, mandant_id)
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    zusammen = " ".join(a.hinweise)
    assert "§ 19 UStG" in zusammen
    assert "Zeile 12" in zusammen


def test_wechsel_der_besteuerungsart_im_jahr_wird_gemeldet(db, mandant):
    """Ein unterjähriger Wechsel lässt sich mit einer Zeilenzuordnung nicht
    ehrlich abbilden. Dann wird gewarnt statt still entschieden."""
    _, mandant_id = mandant
    _als_kleinunternehmer(db, mandant_id, ab=date(2025, 7, 1))
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert any("gewechselt" in h for h in a.hinweise)
    # Massgeblich ist der Stand am Jahresende.
    assert a.besteuerungsart == "KLEINUNTERNEHMER"


def test_ohne_ust_status_wird_gewarnt_statt_geraten(db, mandant):
    """Kein Status heisst nicht Regelbesteuerung — es heisst, dass niemand
    gefragt wurde. Angenommen wird die Regelbesteuerung, aber sichtbar."""
    _, mandant_id = mandant
    db.execute(
        text("DELETE FROM mandant_ust_status WHERE mandant_id = :m"), {"m": mandant_id}
    )
    db.commit()

    art, warnungen = eur.besteuerungsart(db, mandant_id, 2025)
    assert art == "REGELBESTEUERUNG"
    assert warnungen and "kein Umsatzsteuer-Status" in warnungen[0]
    assert "Zeile 12" in warnungen[0]


# ---------------------------------------------------------------------------
# Die beiden Zeitachsen bleiben getrennt (S6.3)
# ---------------------------------------------------------------------------
def test_eur_ignoriert_das_leistungsdatum(db, mandant):
    """Die EUeR und die UStVA rechnen auf zwei verschiedenen Zeitachsen, und
    das muss so bleiben.

    Die UStVA ordnet seit S6.3 nach dem Leistungsdatum zu
    (§ 13 Abs. 1 Nr. 1a S. 1 UStG). Die EUeR folgt dem Zufluss- und
    Abflussprinzip (§ 11 EStG i. V. m. § 4 Abs. 3 EStG) und haengt am
    Wirtschaftsjahr der Buchung. Sickerte die Umstellung ueber einen spaeteren
    Umbau in `eur._ZEITRAUM` ein, verschoeben sich Betriebseinnahmen und
    -ausgaben zwischen Veranlagungszeitraeumen — ein Fehler, der die
    Steuererklaerung trifft und nicht nur die Voranmeldung.
    """
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="1200",
        haben_konto="8400",
        brutto=Decimal("1190.00"),
        steuerschluessel="3",
        datum=date(2025, 2, 10),
        leistungsdatum=date(2024, 12, 20),
        buchungstext="Leistung 2024, Zahlung 2025",
    )
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    summe = sum(Decimal(z.betrag) for z in a.zeilen if z.betrag)
    assert summe > 0, "Die Buchung fehlt in der EUeR 2025"

    # Und sie darf das Vorjahr nicht einmal beruehren: Fuer 2024 existiert gar
    # kein Wirtschaftsjahr. Waere die Zuordnung dem Leistungsdatum gefolgt,
    # haette der Buchungsdienst eines angelegt — er tut es fuer das Jahr des
    # BUCHUNGSdatums (buchen.aktuelles_wirtschaftsjahr).
    with pytest.raises(ValueError, match="2024"):
        eur.berechnen(db, mandant_id=mandant_id, jahr=2024)
    assert db.execute(
        text("SELECT count(*) FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = 2024"),
        {"m": mandant_id},
    ).scalar_one() == 0

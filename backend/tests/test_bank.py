"""Tests des Bankimports (B1, B3, B5).

Zwei Schwerpunkte, und beide betreffen Fehler, die niemand sieht.

**Der Parser.** „1.234,56" und „1,234.56" sind derselbe Betrag in zwei
Schreibweisen und ein Faktor 1000 auseinander, wenn man sich vertut. Ein
falsch geratenes Vorzeichen macht aus jeder Ausgabe eine Einnahme. Eine falsch
geratene Kodierung macht aus „Müller" ein „MÃ¼ller" — und der
Verwendungszweck, nach dem später gesucht wird, ist unbrauchbar.

**Der Dublettenabgleich.** Zwei Exporte überschneiden sich fast immer. Ein
Vergleich über „gibt es diese Zeile schon?" wäre falsch: Zwei Zahlungen über
4,50 € am selben Tag an denselben Empfänger sind ein zulässiger Vorgang, keine
Dublette. Wird die zweite verschluckt, fehlt sie in der Gewinnermittlung, und
es fällt niemandem auf.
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
from app.services import bank as bank_dienst  # noqa: E402
from app.services import bank_csv  # noqa: E402
from app.services import buchen as buch  # noqa: E402

KOPF = "Buchungstag;Verwendungszweck;Beguenstigter;Betrag;Waehrung"


def csv_bauen(zeilen: list[str], kopf: str = KOPF, kodierung: str = "utf-8") -> bytes:
    return ("\r\n".join([kopf, *zeilen]) + "\r\n").encode(kodierung)


# ---------------------------------------------------------------------------
# Beträge
# ---------------------------------------------------------------------------
def test_deutscher_betrag():
    assert bank_csv.betrag_lesen("1.234,56") == Decimal("1234.56")
    assert bank_csv.betrag_lesen("-99,90") == Decimal("-99.90")
    assert bank_csv.betrag_lesen("0,01") == Decimal("0.01")


def test_englischer_betrag():
    assert bank_csv.betrag_lesen("1,234.56") == Decimal("1234.56")
    assert bank_csv.betrag_lesen("12.50") == Decimal("12.50")


def test_tausendertrennzeichen_ohne_nachkommastellen():
    """„1.234" ist eintausendzweihundertvierunddreißig, nicht 1,234.

    Genau hier liegt der Faktor 1000. Ein einzelnes Trennzeichen mit drei
    Ziffern dahinter ist ein Tausenderpunkt — sonst wäre jede vierstellige
    Zahl plötzlich einstellig.
    """
    assert bank_csv.betrag_lesen("1.234") == Decimal("1234")
    assert bank_csv.betrag_lesen("1,234") == Decimal("1234")


def test_nachgestelltes_minus_und_waehrungszeichen():
    """Manche Auszüge schreiben das Minus hinter den Betrag."""
    assert bank_csv.betrag_lesen("99,90-") == Decimal("-99.90")
    assert bank_csv.betrag_lesen("12,50 €") == Decimal("12.50")


def test_unlesbarer_betrag_wird_abgelehnt_statt_geraten():
    for roh in ("", "abc", "12,3,4,5x"):
        with pytest.raises(bank_csv.BankCSVFehler):
            bank_csv.betrag_lesen(roh)


# ---------------------------------------------------------------------------
# Datum, Kodierung, Trennzeichen
# ---------------------------------------------------------------------------
def test_datum_deutsch_und_iso():
    assert bank_csv.datum_lesen("15.03.2026") == date(2026, 3, 15)
    assert bank_csv.datum_lesen("2026-03-15") == date(2026, 3, 15)


def test_unlesbares_datum_wird_abgelehnt():
    with pytest.raises(bank_csv.BankCSVFehler):
        bank_csv.datum_lesen("übermorgen")


def test_windows_kodierung_wird_erkannt():
    """Rät man hier falsch, heißt der Empfänger „MÃ¼ller" — und der
    Verwendungszweck ist als Suchbegriff wertlos."""
    text, name = bank_csv.dekodieren("Müller & Söhne".encode("cp1252"))
    assert text == "Müller & Söhne"
    assert name == "cp1252"


def test_utf8_mit_bom_wird_erkannt():
    text, name = bank_csv.dekodieren("Buchungstag;Betrag".encode("utf-8-sig"))
    assert text.startswith("Buchungstag"), "Das BOM darf nicht in der Kopfzeile landen"
    assert name == "utf-8-sig"


def test_trennzeichen_faellt_nicht_auf_kommas_im_text_herein():
    """Ein Verwendungszweck voller Kommata darf das Semikolon nicht schlagen.
    Eine Tabelle erkennt man an gleich vielen Trennern je Zeile."""
    inhalt = (
        "Buchungstag;Verwendungszweck;Betrag\n"
        "15.03.2026;Rechnung 1, Position 2, Rest;100,00\n"
        "16.03.2026;Miete, anteilig, März;200,00\n"
    )
    assert bank_csv.trennzeichen_erkennen(inhalt) == ";"


# ---------------------------------------------------------------------------
# Spaltenzuordnung
# ---------------------------------------------------------------------------
def test_zuordnung_wird_aus_ueberschriften_vorgeschlagen():
    z = bank_csv.zuordnung_vorschlagen(
        ["Buchungstag", "Verwendungszweck", "Beguenstigter", "Betrag", "Waehrung"]
    )
    assert z["buchungstag"] == "Buchungstag"
    assert z["betrag"] == "Betrag"
    assert z["verwendungszweck"] == "Verwendungszweck"
    assert z["gegenpartei"] == "Beguenstigter"


def test_unbekannte_ueberschriften_bleiben_offen():
    """Lieber keine Zuordnung als eine geratene: Sie entscheidet, ob ein
    Betrag Einnahme oder Ausgabe ist."""
    z = bank_csv.zuordnung_vorschlagen(["Spalte A", "Spalte B"])
    assert all(wert is None for wert in z.values())


def test_eine_spalte_wird_nicht_zweimal_vergeben():
    z = bank_csv.zuordnung_vorschlagen(["Datum", "Betrag"])
    vergeben = [w for w in z.values() if w]
    assert len(vergeben) == len(set(vergeben))


def test_soll_haben_kennzeichen_dreht_das_vorzeichen():
    """Ohne diese Spalte wäre jede Ausgabe eine Einnahme."""
    zuordnung = {
        "buchungstag": "Datum",
        "betrag": "Betrag",
        "vorzeichen": "Soll/Haben",
        "verwendungszweck": None,
        "gegenpartei": None,
        "waehrung": None,
    }
    ausgabe = bank_csv.zeile_lesen(
        {"Datum": "15.03.2026", "Betrag": "119,00", "Soll/Haben": "S"}, zuordnung
    )
    einnahme = bank_csv.zeile_lesen(
        {"Datum": "15.03.2026", "Betrag": "119,00", "Soll/Haben": "H"}, zuordnung
    )
    assert ausgabe.betrag == Decimal("-119.00")
    assert einnahme.betrag == Decimal("119.00")


def test_eine_kaputte_zeile_bricht_den_import_nicht_ab():
    """Wer 300 Umsätze einliest und an Zeile 174 scheitert, hätte sonst nichts."""
    inhalt = csv_bauen(
        [
            "15.03.2026;Hosting;Hetzner;-11,90;EUR",
            "16.03.2026;kaputt;X;keinbetrag;EUR",
            "17.03.2026;Honorar;Kunde;1.000,00;EUR",
        ]
    )
    zuordnung = bank_csv.zuordnung_vorschlagen(KOPF.split(";"))
    zeilen, fehler, _, _ = bank_csv.alle_zeilen(inhalt, zuordnung)

    assert len(zeilen) == 2
    assert len(fehler) == 1
    assert "Zeile 3" in fehler[0], "Die Zeilennummer muss zum Suchen taugen"


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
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
    email = f"bank-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Bank-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _importieren(db, mandant, inhalt: bytes, dateiname="umsaetze.csv"):
    benutzer_id, mandant_id = mandant
    ergebnis = bank_dienst.importieren(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=inhalt,
        dateiname=dateiname,
        zuordnung=bank_csv.zuordnung_vorschlagen(KOPF.split(";")),
    )
    db.commit()
    return ergebnis


def test_import_legt_offene_umsaetze_an(db, mandant):
    _, mandant_id = mandant
    ergebnis = _importieren(
        db,
        mandant,
        csv_bauen(
            [
                "15.03.2026;Hosting;Hetzner;-11,90;EUR",
                "20.03.2026;Honorar März;Kunde Meyer;1.190,00;EUR",
            ]
        ),
    )

    assert ergebnis["neu"] == 2 and ergebnis["dubletten"] == 0
    offene = bank_dienst.offene(db, mandant_id)
    assert len(offene) == 2
    # Älteste zuerst — wer der Reihe nach arbeitet, hält die Perioden zusammen.
    assert offene[0]["buchungstag"] == "2026-03-15"
    assert offene[0]["richtung"] == "AUSGABE"
    assert offene[1]["richtung"] == "EINNAHME"
    assert offene[1]["betrag"] == "1190.00"


def test_dieselbe_datei_zweimal_wird_abgewiesen(db, mandant):
    inhalt = csv_bauen(["15.03.2026;Hosting;Hetzner;-11,90;EUR"])
    _importieren(db, mandant, inhalt)
    with pytest.raises(bank_dienst.BankFehler, match="bereits eingelesen"):
        _importieren(db, mandant, inhalt)


def test_ueberlappende_dateien_bringen_nur_das_neue(db, mandant):
    """Wer im Februar und im März exportiert, hat den Februar zweimal."""
    _, mandant_id = mandant
    _importieren(
        db,
        mandant,
        csv_bauen(
            [
                "15.02.2026;Hosting;Hetzner;-11,90;EUR",
                "20.02.2026;Honorar;Kunde;500,00;EUR",
            ]
        ),
        "februar.csv",
    )
    zweiter = _importieren(
        db,
        mandant,
        csv_bauen(
            [
                "15.02.2026;Hosting;Hetzner;-11,90;EUR",
                "20.02.2026;Honorar;Kunde;500,00;EUR",
                "10.03.2026;Strom;Stadtwerke;-89,00;EUR",
            ]
        ),
        "februar-maerz.csv",
    )

    assert zweiter["dubletten"] == 2
    assert zweiter["neu"] == 1
    assert len(bank_dienst.offene(db, mandant_id)) == 3


def test_zwei_gleiche_zahlungen_am_selben_tag_bleiben_beide(db, mandant):
    """Der Test, der den Unterschied macht.

    Zweimal Kaffee für 4,50 € am selben Tag ist ein zulässiger Vorgang, keine
    Dublette. Wird die zweite verschluckt, fehlt sie in der Gewinnermittlung —
    und es fällt niemandem auf, weil nichts danebensteht.
    """
    _, mandant_id = mandant
    ergebnis = _importieren(
        db,
        mandant,
        csv_bauen(
            [
                "15.03.2026;Kaffee;Cafe;-4,50;EUR",
                "15.03.2026;Kaffee;Cafe;-4,50;EUR",
            ]
        ),
    )
    assert ergebnis["neu"] == 2, "Beide Zahlungen gehören in die Buchhaltung"
    assert len(bank_dienst.offene(db, mandant_id)) == 2


def test_beim_nachimport_wird_nur_der_ueberschuss_uebernommen(db, mandant):
    """Die Mengenrechnung: zwei liegen vor, drei stehen in der Datei — einer
    kommt dazu."""
    _, mandant_id = mandant
    _importieren(
        db,
        mandant,
        csv_bauen(
            [
                "15.03.2026;Kaffee;Cafe;-4,50;EUR",
                "15.03.2026;Kaffee;Cafe;-4,50;EUR",
            ]
        ),
        "erst.csv",
    )
    zweiter = _importieren(
        db,
        mandant,
        csv_bauen(
            [
                "15.03.2026;Kaffee;Cafe;-4,50;EUR",
                "15.03.2026;Kaffee;Cafe;-4,50;EUR",
                "15.03.2026;Kaffee;Cafe;-4,50;EUR",
            ]
        ),
        "zweit.csv",
    )
    assert zweiter["neu"] == 1 and zweiter["dubletten"] == 2
    assert len(bank_dienst.offene(db, mandant_id)) == 3


def test_unbekanntes_sachkonto_wird_abgewiesen(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(bank_dienst.BankFehler, match="SKR03"):
        bank_dienst.importieren(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            inhalt=csv_bauen(["15.03.2026;X;Y;-1,00;EUR"]),
            dateiname="x.csv",
            zuordnung=bank_csv.zuordnung_vorschlagen(KOPF.split(";")),
            sachkonto_nr="9999999",
        )


# ---------------------------------------------------------------------------
# Zuordnen
# ---------------------------------------------------------------------------
def test_ignorieren_verlangt_einen_grund(db, mandant):
    """„Ignoriert, weil" ist genau das, was eine Prüferin fragen würde."""
    benutzer_id, mandant_id = mandant
    _importieren(db, mandant, csv_bauen(["15.03.2026;Privat;Ich;-50,00;EUR"]))
    umsatz_id = bank_dienst.offene(db, mandant_id)[0]["id"]

    with pytest.raises(bank_dienst.BankFehler, match="Grund"):
        bank_dienst.ignorieren(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            umsatz_id=umsatz_id,
            grund=" ",
        )


def test_ignorierter_umsatz_verschwindet_aus_der_liste(db, mandant):
    """Die private Zahlung vom Geschäftskonto gehört nicht in die
    Gewinnermittlung (§ 12 Nr. 1 EStG) — aber auch nicht für immer in die
    Liste der offenen Posten."""
    benutzer_id, mandant_id = mandant
    _importieren(db, mandant, csv_bauen(["15.03.2026;Privat;Ich;-50,00;EUR"]))
    umsatz_id = bank_dienst.offene(db, mandant_id)[0]["id"]

    bank_dienst.ignorieren(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        umsatz_id=umsatz_id,
        grund="privat",
    )
    db.commit()

    assert bank_dienst.offene(db, mandant_id) == []
    assert bank_dienst.stand(db, mandant_id)["ignoriert"] == 1


def test_gebuchter_umsatz_traegt_den_bezug_zur_buchung(db, mandant):
    benutzer_id, mandant_id = mandant
    _importieren(db, mandant, csv_bauen(["15.03.2026;Hosting;Hetzner;-11,90;EUR"]))
    offen = bank_dienst.offene(db, mandant_id)[0]

    ergebnis = buch.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            buch.ZeileEingabe("4930", "S", Decimal("11.90"), "9"),
            buch.ZeileEingabe("1200", "H", Decimal("11.90"), None),
        ],
        datum=date(2026, 3, 15),
        buchungstext="Hosting",
    )
    bank_dienst.als_gebucht_vermerken(
        db, mandant_id=mandant_id, umsatz_id=offen["id"], buchung_id=ergebnis.buchung_id
    )
    db.commit()

    assert bank_dienst.offene(db, mandant_id) == []
    assert bank_dienst.stand(db, mandant_id)["gebucht"] == 1
    verknuepft = db.execute(
        text("SELECT buchung_id FROM bank_umsatz WHERE id = :i"), {"i": offen["id"]}
    ).scalar()
    assert str(verknuepft) == str(ergebnis.buchung_id)


def test_ein_bereits_gebuchter_umsatz_wird_nicht_zweimal_verbucht(db, mandant):
    benutzer_id, mandant_id = mandant
    _importieren(db, mandant, csv_bauen(["15.03.2026;Hosting;Hetzner;-11,90;EUR"]))
    offen = bank_dienst.offene(db, mandant_id)[0]

    def buchen():
        return buch.buchen_zeilen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            zeilen=[
                buch.ZeileEingabe("4930", "S", Decimal("11.90"), "9"),
                buch.ZeileEingabe("1200", "H", Decimal("11.90"), None),
            ],
            datum=date(2026, 3, 15),
            buchungstext="Hosting",
        )

    bank_dienst.als_gebucht_vermerken(
        db, mandant_id=mandant_id, umsatz_id=offen["id"], buchung_id=buchen().buchung_id
    )
    db.commit()

    with pytest.raises(bank_dienst.BankFehler, match="nicht mehr offen"):
        bank_dienst.als_gebucht_vermerken(
            db,
            mandant_id=mandant_id,
            umsatz_id=offen["id"],
            buchung_id=buchen().buchung_id,
        )


def test_der_vorschlag_raet_keine_kategorie(db, mandant):
    """B4, die Regel-Engine, ist nicht gebaut. Ein geratenes Konto wäre hier
    besonders teuer: Der Nutzer bestätigt eine Liste im Takt und sieht den
    einen falschen Vorschlag nicht."""
    _, mandant_id = mandant
    _importieren(db, mandant, csv_bauen(["15.03.2026;Hosting;Hetzner;-11,90;EUR"]))
    offen = bank_dienst.offene(db, mandant_id)[0]

    v = bank_dienst.vorschlag(offen)
    assert v["richtung"] == "AUSGABE"
    assert v["betrag"] == "11.90", "Der Betrag geht positiv in die Buchung"
    assert "Hetzner" in v["buchungstext"]
    assert "kategorie" not in v and "konto" not in v

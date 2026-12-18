"""Tests der Anlagenbuchhaltung.

Eine Abschreibung laeuft ueber Jahre. Ein Fehler darin faellt nicht sofort
auf, sondern erst, wenn ein Geraet nach der Nutzungsdauer immer noch mit
0,01 Euro in den Buechern steht oder das Verzeichnis nicht zu den Buchungen
passt. Deshalb liegt der Schwerpunkt auf: Summe stimmt exakt, Monatsanteile
stimmen, und nichts wird doppelt gebucht.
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
    email = f"afa-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "AfA-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


# ---------------------------------------------------------------------------
# Die Rechnung
# ---------------------------------------------------------------------------
def test_laptop_im_januar_drei_jahre_geht_glatt_auf():
    p = anl.plan_berechnen(
        ak_netto=Decimal("1200.00"),
        anschaffungsdatum=date(2026, 1, 10),
        nutzungsdauer_jahre=3,
        pro_rata=True,
        dauer_jahre=None,
    )
    assert [(a.jahr, a.betrag) for a in p] == [
        (2026, Decimal("400.00")),
        (2027, Decimal("400.00")),
        (2028, Decimal("400.00")),
    ]
    assert p[-1].restbuchwert == Decimal("0.00")


def test_anschaffung_im_september_wird_monatsgenau_gerechnet():
    """§ 7 Abs. 1 Satz 4 EStG: ab dem Anschaffungsmonat, dieser zaehlt mit.

    September bis Dezember sind vier Monate — nicht drei. Und weil im ersten
    Jahr acht Zwoelftel fehlen, reicht die Abschreibung ins vierte
    Kalenderjahr hinein.
    """
    p = anl.plan_berechnen(
        ak_netto=Decimal("1200.00"),
        anschaffungsdatum=date(2026, 9, 15),
        nutzungsdauer_jahre=3,
        pro_rata=True,
        dauer_jahre=None,
    )
    assert [(a.jahr, a.monate, a.betrag) for a in p] == [
        (2026, 4, Decimal("133.33")),
        (2027, 12, Decimal("400.00")),
        (2028, 12, Decimal("400.00")),
        (2029, 8, Decimal("266.67")),
    ]
    assert sum(a.betrag for a in p) == Decimal("1200.00")
    assert p[-1].restbuchwert == Decimal("0.00")


def test_krummer_betrag_summiert_sich_exakt_auf_die_anschaffungskosten():
    """1.400 / 3 = 466,666… — der klassische Rundungsfall.

    Wird jedes Jahr fuer sich gerundet, fehlt am Ende ein Cent und das Geraet
    steht ewig mit 0,01 Euro in den Buechern. Das letzte Jahr wird deshalb
    als Rest gebildet.
    """
    p = anl.plan_berechnen(
        ak_netto=Decimal("1400.00"),
        anschaffungsdatum=date(2026, 1, 1),
        nutzungsdauer_jahre=3,
        pro_rata=True,
        dauer_jahre=None,
    )
    assert sum(a.betrag for a in p) == Decimal("1400.00")
    assert p[-1].restbuchwert == Decimal("0.00")
    assert p[0].betrag == Decimal("466.67")
    assert p[-1].betrag == Decimal("466.66"), "Der Rest gleicht die Rundung aus"


@pytest.mark.parametrize(
    "ak,nd,monat",
    [
        ("999.99", 3, 7), ("1.00", 1, 12), ("33333.33", 13, 2),
        ("7.77", 7, 5), ("100000.00", 6, 11), ("1234.56", 5, 1),
    ],
)
def test_die_summe_stimmt_immer(ak, nd, monat):
    """Egal welcher Betrag, welche Dauer, welcher Monat: Am Ende ist der
    Restbuchwert null und die Summe genau die Anschaffungskosten."""
    p = anl.plan_berechnen(
        ak_netto=Decimal(ak),
        anschaffungsdatum=date(2026, monat, 15),
        nutzungsdauer_jahre=nd,
        pro_rata=True,
        dauer_jahre=None,
    )
    assert sum(a.betrag for a in p) == Decimal(ak)
    assert p[-1].restbuchwert == Decimal("0.00")
    assert all(a.betrag >= 0 for a in p), "Keine negative Abschreibung"


def test_sammelposten_wird_nicht_monatsgenau_gerechnet():
    """Der Unterschied zur linearen AfA: Der Sammelposten wird im Jahr der
    Bildung mit dem vollen Fuenftel aufgeloest, gleich in welchem Monat
    gekauft wurde (§ 6 Abs. 2a EStG)."""
    p = anl.plan_berechnen(
        ak_netto=Decimal("1000.00"),
        anschaffungsdatum=date(2026, 12, 30),
        nutzungsdauer_jahre=None,
        pro_rata=False,
        dauer_jahre=5,
    )
    assert len(p) == 5
    assert p[0].monate == 12, "Voller Jahresbetrag trotz Kauf im Dezember"
    assert all(a.betrag == Decimal("200.00") for a in p)


def test_gwg_wird_im_anschaffungsjahr_voll_abgeschrieben():
    p = anl.plan_berechnen(
        ak_netto=Decimal("700.00"),
        anschaffungsdatum=date(2026, 11, 20),
        nutzungsdauer_jahre=None,
        pro_rata=False,
        dauer_jahre=1,
    )
    assert len(p) == 1
    assert p[0].betrag == Decimal("700.00")
    assert p[0].restbuchwert == Decimal("0.00")


def test_abgang_beendet_die_abschreibung():
    """Wird das Geraet verkauft, laeuft die AfA nicht weiter."""
    p = anl.plan_berechnen(
        ak_netto=Decimal("1200.00"),
        anschaffungsdatum=date(2026, 1, 1),
        nutzungsdauer_jahre=3,
        pro_rata=True,
        dauer_jahre=None,
        abgang_datum=date(2027, 6, 30),
    )
    assert [a.jahr for a in p] == [2026, 2027]
    assert p[1].monate == 6
    assert p[1].betrag == Decimal("200.00"), "Halbes Jahr von 400"
    assert p[-1].restbuchwert == Decimal("600.00"), (
        "Der Restbuchwert geht in den Abgang ein, er wird nicht abgeschrieben"
    )


def test_ohne_nutzungsdauer_klare_fehlermeldung():
    with pytest.raises(buch.BuchungsFehler, match="Nutzungsdauer"):
        anl.plan_berechnen(
            ak_netto=Decimal("1200.00"),
            anschaffungsdatum=date(2026, 1, 1),
            nutzungsdauer_jahre=None,
            pro_rata=True,
            dauer_jahre=None,
        )


# ---------------------------------------------------------------------------
# Methodenvorschlag
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "netto,erwartet",
    [
        ("120.00", "SOFORTAUFWAND"),
        ("250.00", "SOFORTAUFWAND"),
        ("250.01", "GWG"),
        ("800.00", "GWG"),
        ("800.01", "SAMMELPOSTEN"),
        ("1000.00", "SAMMELPOSTEN"),
        ("1000.01", "LINEAR"),
        ("1400.00", "LINEAR"),
    ],
)
def test_methode_haengt_am_nettowert(db, netto, erwartet):
    """Die Grenzen selbst sind unverifizierte Daten — dass genau AN der
    Grenze richtig entschieden wird, ist dagegen reine Logik."""
    v = anl.methode_vorschlagen(
        db, netto=Decimal(netto), anschaffungsdatum=date(2026, 5, 1)
    )
    assert v.methode == erwartet


def test_vorschlag_nennt_das_wahlrecht_und_die_ungeprueften_werte(db):
    v = anl.methode_vorschlagen(
        db, netto=Decimal("600.00"), anschaffungsdatum=date(2026, 5, 1)
    )
    assert v.methode == "GWG"
    assert v.verzeichnispflicht is True, "§ 6 Abs. 2 Satz 4 EStG"
    assert any(a["methode"] == "SAMMELPOSTEN" for a in v.alternativen)
    assert v.verifiziert is False
    assert any("nicht gegen die amtliche Quelle geprüft" in h for h in v.hinweise)


# ---------------------------------------------------------------------------
# Erfassen und buchen
# ---------------------------------------------------------------------------
def test_laptop_erfassen_abschreiben_und_im_verzeichnis_finden(db, mandant):
    benutzer_id, mandant_id = mandant
    gut_id = anl.anlegen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        bezeichnung="Laptop Dell Latitude",
        anschaffungsdatum=date(2026, 1, 15),
        ak_netto=Decimal("1200.00"),
        methode="LINEAR",
        nutzungsdauer_jahre=3,
        anlagekonto="0420",
    )
    db.commit()

    ergebnis = anl.afa_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026
    )
    db.commit()
    assert ergebnis["anzahl"] == 1
    assert ergebnis["summe"] == "400.00"

    v = [z for z in anl.verzeichnis(db, mandant_id) if z["id"] == str(gut_id)][0]
    assert v["inventarnummer"] == 1
    assert v["ak_netto"] == "1200.00"
    assert v["kumulierte_afa"] == "400.00"
    assert v["restbuchwert"] == "800.00"


def test_zweiter_lauf_bucht_nicht_noch_einmal(db, mandant):
    """Buchungen sind unveraenderbar — eine doppelte AfA liesse sich nur noch
    stornieren. Deshalb muss der zweite Lauf ins Leere gehen."""
    benutzer_id, mandant_id = mandant
    anl.anlegen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        bezeichnung="Schreibtisch",
        anschaffungsdatum=date(2026, 3, 1),
        ak_netto=Decimal("2600.00"),
        methode="LINEAR",
        nutzungsdauer_jahre=13,
        anlagekonto="0420",
    )
    db.commit()

    erst = anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()
    zweit = anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()

    assert erst["anzahl"] == 1
    assert zweit["anzahl"] == 0, "Der zweite Lauf darf nichts buchen"
    assert "keine Abschreibung mehr offen" in zweit["hinweis"]


def test_afa_erscheint_in_der_bwa(db, mandant):
    """Der eigentliche Zweck: Bis jetzt war die Zeile Abschreibungen in der
    BWA immer leer, weil es nichts gab, was sie fuellt."""
    benutzer_id, mandant_id = mandant
    anl.anlegen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        bezeichnung="Firmenwagen",
        anschaffungsdatum=date(2026, 1, 1),
        ak_netto=Decimal("30000.00"),
        methode="LINEAR",
        nutzungsdauer_jahre=6,
        anlagekonto="0320",
        aufwandskonto="4832",
    )
    db.commit()
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()

    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=2026, monat=12)
    zeile = [z for z in a.zeilen if z.schluessel == "ABSCHREIBUNG"]
    assert zeile, "Die Abschreibung muss in der BWA auftauchen"
    assert zeile[0].periode == Decimal("5000.00"), "30.000 auf 6 Jahre"


def test_gwg_bucht_direkt_in_den_aufwand(db, mandant):
    benutzer_id, mandant_id = mandant
    anl.anlegen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        bezeichnung="Bürostuhl",
        anschaffungsdatum=date(2026, 6, 1),
        ak_netto=Decimal("600.00"),
        methode="GWG",
        nutzungsdauer_jahre=None,
    )
    db.commit()
    ergebnis = anl.afa_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026
    )
    db.commit()

    assert ergebnis["summe"] == "600.00", "Voll im Anschaffungsjahr"
    assert ergebnis["buchungen"][0]["soll_konto"] == "4855"
    assert ergebnis["buchungen"][0]["haben_konto"] == "0480"


def test_unbekanntes_konto_wird_abgewiesen(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(buch.BuchungsFehler, match="gibt es im SKR03 nicht"):
        anl.anlegen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            bezeichnung="Erfundenes Gerät",
            anschaffungsdatum=date(2026, 1, 1),
            ak_netto=Decimal("5000.00"),
            methode="LINEAR",
            nutzungsdauer_jahre=5,
            anlagekonto="9999",
        )


def test_anschaffung_in_der_zukunft_wird_abgewiesen(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(buch.BuchungsFehler, match="Zukunft"):
        anl.anlegen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            bezeichnung="Zeitmaschine",
            anschaffungsdatum=date(date.today().year + 2, 1, 1),
            ak_netto=Decimal("5000.00"),
            methode="LINEAR",
            nutzungsdauer_jahre=5,
            anlagekonto="0420",
        )


def test_inventarnummern_beginnen_je_mandant_bei_eins(db, mandant):
    benutzer_id, mandant_id = mandant
    for i in range(3):
        anl.anlegen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            bezeichnung=f"Gerät {i}",
            anschaffungsdatum=date(2026, 1, 1),
            ak_netto=Decimal("2000.00"),
            methode="LINEAR",
            nutzungsdauer_jahre=5,
            anlagekonto="0420",
        )
    db.commit()
    nummern = [z["inventarnummer"] for z in anl.verzeichnis(db, mandant_id)]
    assert nummern == [1, 2, 3]


# ---------------------------------------------------------------------------
# Aktivierungspflicht (S5.5.6)
# ---------------------------------------------------------------------------
def test_grosser_betrag_auf_aufwandskonto_wird_hinterfragt(db):
    """Der haeufigste Fehler bei der EUeR: einen Laptop als Buerobedarf buchen.

    Das Ergebnis faellt dadurch im Kaufjahr zu niedrig und in den Folgejahren
    zu hoch aus — und niemand merkt es, bis die Betriebspruefung kommt.
    """
    v = buch.vorschau(
        db,
        soll_konto="4930",
        haben_konto="1200",
        brutto=Decimal("1666.00"),
        steuerschluessel="9",
        datum=date(2026, 3, 15),
    )
    treffer = [w for w in v["warnungen"] if "aktivierungspflichtig" in w]
    assert treffer, "Der Hinweis auf die Aktivierungspflicht fehlt"
    assert "§ 7 EStG" in treffer[0]
    assert "Reparaturen" in treffer[0], "Der Gegenfall muss mitgenannt werden"


def test_kleiner_betrag_wird_nicht_hinterfragt(db):
    v = buch.vorschau(
        db,
        soll_konto="4930",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2026, 3, 15),
    )
    assert not [w for w in v["warnungen"] if "aktivierungspflichtig" in w]


def test_abschreibungskonto_wird_nicht_hinterfragt(db):
    """Auf 4830 landet die AfA selbst — dort waere der Hinweis Unsinn."""
    v = buch.vorschau(
        db,
        soll_konto="4830",
        haben_konto="0420",
        brutto=Decimal("5000.00"),
        steuerschluessel="0",
        datum=date(2026, 12, 31),
    )
    assert not [w for w in v["warnungen"] if "aktivierungspflichtig" in w]

"""Tests für Buchen, Storno und Auswertungen."""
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
from app.services import buchen as dienst  # noqa: E402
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
    """Benutzer mit Mandant und Wirtschaftsjahr."""
    email = f"buch-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = dienst.mandant_anlegen(db, benutzer_id, "Testbetrieb", "Einzelunternehmen", 2026)
    db.commit()
    return benutzer_id, mandant_id


def _buchen(db, benutzer_id, mandant_id, **abweichend):
    daten = {
        "soll_konto": "4980",
        "haben_konto": "1200",
        "brutto": Decimal("119.00"),
        "steuerschluessel": "9",
        "datum": date(2026, 3, 15),
        "buchungstext": "Bürobedarf",
    }
    daten.update(abweichend)
    return dienst.buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, **daten).buchung_id


# ---------------------------------------------------------------------------
# Mandant
# ---------------------------------------------------------------------------
def test_mandant_bringt_wirtschaftsjahr_und_nummernkreis_mit(db, mandant):
    _, mandant_id = mandant
    wj = db.execute(
        text("SELECT id, jahr FROM wirtschaftsjahr WHERE mandant_id = :m"), {"m": mandant_id}
    ).first()
    assert wj is not None and wj[1] == 2026
    kreis = db.execute(
        text("SELECT naechste_nr FROM nummernkreis WHERE wj_id = :wj"), {"wj": wj[0]}
    ).scalar()
    assert kreis == 1


def test_zweiter_mandant_wird_abgelehnt(db, mandant):
    benutzer_id, _ = mandant
    with pytest.raises(dienst.BuchungsFehler, match="bereits ein Mandant"):
        dienst.mandant_anlegen(db, benutzer_id, "Noch einer", None, 2026)


def test_fremder_beleg_laesst_sich_nicht_zuordnen(db, mandant):
    """Der Fremdschluessel allein reicht nicht.

    `buchung.beleg_id -> beleg(id)` kennt den Mandanten nicht und laesst jede
    gueltige ID durch. Solange die ID aus dem unmittelbar vorangegangenen
    Upload kam, war sie zwangslaeufig die eigene. Seit der Belegeingang sie
    in der Adresszeile weiterreicht (`/buchen?beleg=...`), steht sie an einer
    Stelle, die jeder aendern kann.

    Die Datei bekaeme ein Fremder dadurch nicht zu sehen — `belege.abrufen`
    filtert nach Mandant. Es entstuende aber eine unveraenderbare Buchung mit
    einem Belegbezug, der ihr nicht gehoert.
    """
    benutzer_id, mandant_id = mandant

    # Ein zweiter Mandant mit einem eigenen Beleg.
    fremd_email = f"fremd-{sec.secrets.token_hex(6)}@example.de"
    fremd_benutzer = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": fremd_email},
    ).scalar_one()
    fremd_mandant = dienst.mandant_anlegen(
        db, fremd_benutzer, "Fremdbetrieb", "Einzelunternehmen", 2026
    )
    fremder_beleg = db.execute(
        text(
            "INSERT INTO beleg (mandant_id, datei_hash, original_datei, typ,"
            " erfassungsart, created_by)"
            " VALUES (:m, :h, 'fremd.pdf', 'PDF', 'UPLOAD', :u) RETURNING id"
        ),
        {
            "m": fremd_mandant,
            "h": sec.secrets.token_hex(32),
            "u": fremd_benutzer,
        },
    ).scalar_one()
    db.commit()

    with pytest.raises(dienst.BuchungsFehler, match="nicht zu diesem Mandanten"):
        _buchen(db, benutzer_id, mandant_id, beleg_id=fremder_beleg)


# ---------------------------------------------------------------------------
# Buchen
# ---------------------------------------------------------------------------
def test_buchung_erzeugt_drei_positionen(db, mandant):
    benutzer_id, mandant_id = mandant
    b = _buchen(db, benutzer_id, mandant_id)
    db.commit()
    zeilen = db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
            " WHERE buchung_id = :b ORDER BY position_nr"
        ),
        {"b": b},
    ).all()
    assert [(z[0], z[1], z[2]) for z in zeilen] == [
        ("4980", "S", Decimal("100.00")),
        ("1576", "S", Decimal("19.00")),
        ("1200", "H", Decimal("119.00")),
    ]


def test_belegnummern_laufen_fortlaufend(db, mandant):
    benutzer_id, mandant_id = mandant
    b1 = _buchen(db, benutzer_id, mandant_id)
    b2 = _buchen(db, benutzer_id, mandant_id, buchungstext="Zweiter Beleg")
    db.commit()
    nummern = [
        db.execute(text("SELECT beleg_nr FROM buchung WHERE id = :b"), {"b": b}).scalar()
        for b in (b1, b2)
    ]
    assert nummern == [1, 2]


def test_unbekanntes_konto_wird_abgelehnt(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(dienst.BuchungsFehler, match="gibt es im SKR03 nicht"):
        _buchen(db, benutzer_id, mandant_id, soll_konto="9999999")


def test_leerer_buchungstext_wird_abgelehnt(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(dienst.BuchungsFehler, match="Buchungstext"):
        _buchen(db, benutzer_id, mandant_id, buchungstext="   ")


def test_hint_wird_gefunden_und_ist_nie_leer(db, mandant):
    _, mandant_id = mandant
    ergebnis = dienst.vorschau(
        db,
        soll_konto="4980",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2026, 3, 15),
    )
    assert ergebnis["hint"]["kurz"], "Es darf nie ein leerer Hint erscheinen"
    assert "Vorsteuer" in ergebnis["hint"]["kurz"]


def test_hint_fallback_greift_bei_unbekannter_kombination(db, mandant):
    """Auch fuer ein Konto ohne eigene Regel muss eine Erklaerung erscheinen."""
    _, hint = dienst.hint_finden(
        db, steuerschluessel="0", konto_nr="0027", stichtag=date(2026, 1, 1)
    )
    assert hint.kurz


# ---------------------------------------------------------------------------
# Storno
# ---------------------------------------------------------------------------
def test_storno_erzeugt_gespiegelte_gegenbuchung(db, mandant):
    benutzer_id, mandant_id = mandant
    original = _buchen(db, benutzer_id, mandant_id)
    db.commit()

    storno_id = storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=original, grund="Falsches Konto erwischt",
    )
    db.commit()

    zeilen = db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
            " WHERE buchung_id = :b ORDER BY position_nr"
        ),
        {"b": storno_id},
    ).all()
    assert [(z[0], z[1], z[2]) for z in zeilen] == [
        ("4980", "H", Decimal("100.00")),
        ("1576", "H", Decimal("19.00")),
        ("1200", "S", Decimal("119.00")),
    ]
    # Betraege bleiben positiv — eine Minusbuchung waere keine Korrektur
    assert all(z[2] > 0 for z in zeilen)


def test_original_bleibt_erhalten_und_gilt_als_storniert(db, mandant):
    benutzer_id, mandant_id = mandant
    original = _buchen(db, benutzer_id, mandant_id)
    db.commit()
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=original, grund="Test"
    )
    db.commit()

    zustand = db.execute(
        text("SELECT storniert FROM buchung_status WHERE id = :b"), {"b": original}
    ).scalar()
    assert zustand is True
    # Die Originalbuchung existiert unveraendert weiter
    assert db.execute(
        text("SELECT count(*) FROM buchungsposition WHERE buchung_id = :b"), {"b": original}
    ).scalar() == 3


def test_doppeltes_storno_wird_abgelehnt(db, mandant):
    benutzer_id, mandant_id = mandant
    original = _buchen(db, benutzer_id, mandant_id)
    db.commit()
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=original, grund="Erstes"
    )
    db.commit()
    with pytest.raises(dienst.BuchungsFehler, match="bereits storniert"):
        storno_dienst.stornieren(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=original,
            grund="Zweites",
        )


def test_storno_eines_stornos_wird_abgelehnt(db, mandant):
    benutzer_id, mandant_id = mandant
    original = _buchen(db, benutzer_id, mandant_id)
    db.commit()
    storno_id = storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=original, grund="Test"
    )
    db.commit()
    with pytest.raises(dienst.BuchungsFehler, match="Stornobuchung"):
        storno_dienst.stornieren(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=storno_id,
            grund="Doch nicht",
        )


def test_storno_ohne_grund_wird_abgelehnt(db, mandant):
    benutzer_id, mandant_id = mandant
    original = _buchen(db, benutzer_id, mandant_id)
    db.commit()
    with pytest.raises(dienst.BuchungsFehler, match="Grund"):
        storno_dienst.stornieren(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=original, grund="  "
        )


def test_saldo_ist_nach_storno_wieder_null(db, mandant):
    """Der eigentliche Zweck: Buchung und Storno heben sich rechnerisch auf,
    bleiben aber beide im Journal sichtbar."""
    benutzer_id, mandant_id = mandant
    original = _buchen(db, benutzer_id, mandant_id)
    db.commit()
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchung_id=original, grund="Test"
    )
    db.commit()

    for eintrag in storno_dienst.saldenliste(db, mandant_id)["zeilen"]:
        assert Decimal(eintrag["saldo"]) == Decimal("0.00"), (
            f"Konto {eintrag['konto_nr']} hat nach dem Storno noch einen Saldo"
        )
    # Beide Buchungen sind weiterhin da
    assert len(dienst.journal(db, mandant_id)) == 2


# ---------------------------------------------------------------------------
# Auswertungen
# ---------------------------------------------------------------------------
def test_kontenblatt_zeigt_summen_und_saldo(db, mandant):
    benutzer_id, mandant_id = mandant
    _buchen(db, benutzer_id, mandant_id)
    _buchen(db, benutzer_id, mandant_id, brutto=Decimal("238.00"), buchungstext="Zweiter")
    db.commit()

    blatt = storno_dienst.kontenblatt(db, mandant_id, "1200")
    assert blatt["konto_nr"] == "1200"
    assert blatt["summe_haben"] == "357.00"   # 119 + 238
    assert blatt["summe_soll"] == "0.00"
    assert blatt["saldo"] == "-357.00"
    assert blatt["saldo_seite"] == "S", "Bei Habenüberhang steht der Saldo im Soll"
    assert len(blatt["bewegungen"]) == 2


def test_kontenblatt_unbekanntes_konto(db, mandant):
    _, mandant_id = mandant
    with pytest.raises(dienst.BuchungsFehler):
        storno_dienst.kontenblatt(db, mandant_id, "9999999")


# ---------------------------------------------------------------------------
# Warnungen — Vorschau und Buchen
# ---------------------------------------------------------------------------
def _gwg_grenze(db, stichtag: date) -> Decimal:
    """Die GWG-Grenze aus `afa_grenze` lesen statt sie hinzuschreiben.

    Eine Zahl im Test waere eine zweite Quelle neben den Stammdaten. Aendert
    der Gesetzgeber die Grenze, muesste der Test nachgepflegt werden — und bis
    dahin gruen bleiben, obwohl er gegen die falsche Grenze prueft.
    """
    grenze = db.execute(
        text(
            "SELECT betrag FROM afa_grenze WHERE schluessel = 'GWG_BIS'"
            "   AND gueltig_ab <= :d AND (gueltig_bis IS NULL OR gueltig_bis >= :d)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"d": stichtag},
    ).scalar()
    assert grenze is not None, "Ohne GWG_BIS in afa_grenze prüft dieser Test nichts"
    return Decimal(grenze)


def _brutto_fuer_netto(netto: Decimal) -> Decimal:
    """Bruttobetrag, der bei Steuerschlüssel 9 (19 % Vorsteuer) dieses Netto ergibt."""
    return (netto * Decimal("1.19")).quantize(Decimal("0.01"))


def _aktivierungshinweise(warnungen: list[str]) -> list[str]:
    return [w for w in warnungen if "aktivierungspflichtig" in w]


def test_buchen_warnt_selbst_vor_der_aktivierungspflicht(db, mandant):
    """Die Warnung lief frueher NUR in der Vorschau, und die API erlaubt es, die
    Vorschau zu ueberspringen. Wer das tat, buchte einen Laptop fuer 1.400 € ohne
    einen einzigen Hinweis in den Aufwand. Weil Buchungen unveraenderbar sind,
    ist der Moment des Buchens der letzte, in dem der Hinweis noch etwas aendert
    — danach bleibt nur noch das Storno."""
    benutzer_id, mandant_id = mandant
    datum = date(2026, 3, 15)
    grenze = _gwg_grenze(db, datum)

    ergebnis = dienst.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4930",
        haben_konto="1200",
        brutto=_brutto_fuer_netto(grenze + Decimal("600.00")),
        steuerschluessel="9",
        datum=datum,
        buchungstext="Laptop",
    )
    db.commit()

    assert _aktivierungshinweise(ergebnis.warnungen), (
        "Über der GWG-Grenze direkt in den Aufwand gebucht — das Buchungsergebnis "
        "muss den Hinweis auf die Aktivierungspflicht tragen, nicht nur die Vorschau"
    )
    # Gebucht wird trotzdem: Der Hinweis ist eine Rueckfrage, keine Sperre.
    assert ergebnis.buchung_id is not None


def test_buchung_unter_der_gwg_grenze_bleibt_ohne_aktivierungswarnung(db, mandant):
    """Die Gegenprobe. Warnte das Buchen bei jedem Aufwand, gewoehnte sich der
    Nutzer an, Warnungen wegzuklicken — und uebersaehe dann die eine, die zaehlt.
    Druckerpapier fuer 100 € netto steht genau da richtig, wo es gebucht wird."""
    benutzer_id, mandant_id = mandant
    datum = date(2026, 3, 15)
    grenze = _gwg_grenze(db, datum)

    ergebnis = dienst.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4930",
        haben_konto="1200",
        brutto=_brutto_fuer_netto(grenze - Decimal("600.00")),
        steuerschluessel="9",
        datum=datum,
        buchungstext="Druckerpapier",
    )
    db.commit()

    assert _aktivierungshinweise(ergebnis.warnungen) == []


def test_vorschau_und_buchen_warnen_gleich(db, mandant):
    """Der eigentliche Regressionsschutz: Vorschau und Buchen fuehrten je eine
    eigene Warnungsliste. Die beiden sind auseinandergedriftet, ohne dass es
    auffiel — die Vorschau zeigte den Hinweis, das Buchen schwieg. Seit sich
    beide `_warnungen_sammeln` teilen, muss fuer denselben Buchungssatz dasselbe
    herauskommen; dieser Test merkt es, wenn wieder jemand nur eine Seite
    anfasst."""
    benutzer_id, mandant_id = mandant
    datum = date(2026, 3, 15)
    satz = {
        "soll_konto": "4930",
        "haben_konto": "1200",
        "brutto": _brutto_fuer_netto(_gwg_grenze(db, datum) + Decimal("600.00")),
        "steuerschluessel": "9",
        "datum": datum,
    }

    vorher = dienst.vorschau(db, **satz)["warnungen"]
    ergebnis = dienst.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, buchungstext="Laptop", **satz
    )
    db.commit()

    assert ergebnis.warnungen == vorher, (
        "Vorschau und Buchen müssen wortgleich warnen — sonst hängt es vom Weg "
        "durch die Anwendung ab, ob der Nutzer den Hinweis überhaupt zu sehen bekommt"
    )
    assert vorher, "Der Vergleich wäre wertlos, wenn beide Listen leer wären"


# ---------------------------------------------------------------------------
# Auswertungen je Wirtschaftsjahr
# ---------------------------------------------------------------------------
def _zwei_wirtschaftsjahre_buchen(db, benutzer_id, mandant_id) -> None:
    """Bucht je einmal in 2026 und 2027 — auf verschiedene Aufwandskonten, aber
    ueber dasselbe Gegenkonto 1200. Das Wirtschaftsjahr 2027 legt `buchen()`
    dabei selbst an."""
    _buchen(
        db, benutzer_id, mandant_id,
        soll_konto="4930", brutto=Decimal("119.00"),
        datum=date(2026, 3, 15), buchungstext="Bürobedarf 2026",
    )
    _buchen(
        db, benutzer_id, mandant_id,
        soll_konto="4600", brutto=Decimal("238.00"),
        datum=date(2027, 3, 15), buchungstext="Werbung 2027",
    )
    db.commit()


def test_saldenliste_zeigt_nur_das_angefragte_wirtschaftsjahr(db, mandant):
    """Die Saldenliste addierte alle Jahre eines Mandanten in eine Liste. Beim
    Demo-Mandanten mit zwei Geschaeftsjahren sah das Ergebnis plausibel aus und
    war falsch: Der Nutzer haette Zahlen abgeschrieben, die es in keinem der
    beiden Jahre gab. Eine Saldenliste gehoert immer zu genau einem
    Wirtschaftsjahr."""
    benutzer_id, mandant_id = mandant
    _zwei_wirtschaftsjahre_buchen(db, benutzer_id, mandant_id)

    liste_2026 = storno_dienst.saldenliste(db, mandant_id, 2026)
    liste_2027 = storno_dienst.saldenliste(db, mandant_id, 2027)

    assert liste_2026["jahr"] == 2026 and liste_2027["jahr"] == 2027
    konten_2026 = {z["konto_nr"] for z in liste_2026["zeilen"]}
    konten_2027 = {z["konto_nr"] for z in liste_2027["zeilen"]}
    assert "4930" in konten_2026 and "4600" not in konten_2026
    assert "4600" in konten_2027 and "4930" not in konten_2027

    # 1200 ist in beiden Jahren bebucht — je Jahr aber nur mit seinem Betrag
    def haben_1200(liste):
        return next(Decimal(z["haben"]) for z in liste["zeilen"] if z["konto_nr"] == "1200")

    assert haben_1200(liste_2026) == Decimal("119.00")
    assert haben_1200(liste_2027) == Decimal("238.00"), (
        "Ohne Jahresfilter stünden hier 357,00 € — die Summe beider Jahre"
    )


def test_saldenliste_filtert_ueber_das_wirtschaftsjahr_nicht_ueber_das_datum(db, mandant):
    """Gefiltert wird ueber `buchung.wj_id` und `wirtschaftsjahr.jahr`, nicht
    ueber das Buchungsdatum. Bei einem abweichenden Wirtschaftsjahr faellt
    beides auseinander, und ein Filter auf das Datum schluege Buchungen dem
    falschen Jahr zu. Der Test prueft die Zuordnung an der Quelle: Was die
    Datenbank am Wirtschaftsjahr haengen hat, muss die Saldenliste zeigen."""
    benutzer_id, mandant_id = mandant
    _zwei_wirtschaftsjahre_buchen(db, benutzer_id, mandant_id)

    erwartet = {
        z[0]
        for z in db.execute(
            text(
                "SELECT DISTINCT p.konto_nr FROM buchungsposition p"
                "  JOIN buchung b ON b.id = p.buchung_id"
                "  JOIN wirtschaftsjahr w ON w.id = b.wj_id"
                " WHERE b.mandant_id = :m AND w.jahr = 2027"
            ),
            {"m": mandant_id},
        ).all()
    }
    tatsaechlich = {
        z["konto_nr"] for z in storno_dienst.saldenliste(db, mandant_id, 2027)["zeilen"]
    }
    assert tatsaechlich == erwartet


def test_kontenblatt_zeigt_nur_das_angefragte_wirtschaftsjahr(db, mandant):
    """Dasselbe fuer das Kontenblatt: Ein T-Konto ueber mehrere Jahre hinweg gibt
    es in der Buchfuehrung nicht. Auf 1200 laufen beide Jahre zusammen — ohne
    Jahresfilter zeigte das Blatt zwei Bewegungen und einen Saldo, den kein
    Jahresabschluss je bestaetigen wuerde."""
    benutzer_id, mandant_id = mandant
    _zwei_wirtschaftsjahre_buchen(db, benutzer_id, mandant_id)

    blatt_2026 = storno_dienst.kontenblatt(db, mandant_id, "1200", 2026)
    blatt_2027 = storno_dienst.kontenblatt(db, mandant_id, "1200", 2027)

    assert [b["text"] for b in blatt_2026["bewegungen"]] == ["Bürobedarf 2026"]
    assert [b["text"] for b in blatt_2027["bewegungen"]] == ["Werbung 2027"]
    assert Decimal(blatt_2026["summe_haben"]) == Decimal("119.00")
    assert Decimal(blatt_2027["summe_haben"]) == Decimal("238.00"), (
        "Ohne Jahresfilter stünden hier 357,00 € — die Summe beider Jahre"
    )

    # Ein Konto, das im angefragten Jahr nicht bebucht wurde, ist leer — nicht kaputt
    leer = storno_dienst.kontenblatt(db, mandant_id, "4600", 2026)
    assert leer["bewegungen"] == []
    assert Decimal(leer["saldo"]) == Decimal("0.00")


def test_saldenliste_kontrollsumme_kommt_aus_dem_backend_und_geht_auf(db, mandant):
    """Soll gleich Haben ist die Rechnung, mit der ein Nutzer prueft, ob seine
    Buchfuehrung aufgeht. Im Browser waere sie Gleitkomma — ausgerechnet die
    Zahl, die beweisen soll, dass nichts verrutscht ist, waere die einzige
    ungenaue. Deshalb entsteht sie im Backend als Decimal, und deshalb wird sie
    hier auch als Decimal geprueft und nicht bloss als Zeichenkette."""
    benutzer_id, mandant_id = mandant
    _zwei_wirtschaftsjahre_buchen(db, benutzer_id, mandant_id)

    # 119,00 brutto ergeben 100,00 + 19,00 im Soll und 119,00 im Haben —
    # jede Seite summiert sich auf den Bruttobetrag des jeweiligen Jahres.
    for jahr, erwartet in ((2026, Decimal("119.00")), (2027, Decimal("238.00"))):
        liste = storno_dienst.saldenliste(db, mandant_id, jahr)
        summe_soll = Decimal(liste["summe_soll"])
        summe_haben = Decimal(liste["summe_haben"])
        assert summe_soll == erwartet, f"Wirtschaftsjahr {jahr}"
        assert summe_soll == summe_haben, (
            f"Wirtschaftsjahr {jahr}: Soll und Haben gehen auseinander"
        )
        assert Decimal(liste["differenz"]) == Decimal("0.00"), f"Wirtschaftsjahr {jahr}"
        assert liste["differenz"] == "0.00", (
            "Die Differenz muss auf Cent genau formatiert sein — '0' oder '-0.00' "
            "ginge in der Oberfläche als geprüfte Null durch"
        )


# ---------------------------------------------------------------------------
# n Buchungszeilen (S1.2)
#
# Bis hierher konnte die Schnittstelle nur ein Kontenpaar und einen
# Steuerschluessel. Damit war weder eine Rechnung mit 19 % und 7 % buchbar
# noch der Bewirtungsbeleg aus SPEC § 7 — obwohl das Datenmodell beides seit
# der ersten Migration kann und `test_kern_schema.py` es per SQL beweist.
# Diese Tests sichern, dass es jetzt auch durch den Dienst geht.
# ---------------------------------------------------------------------------
def _positionen(db, buchung_id):
    return db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag, steuerschluessel, steuerbetrag,"
            "       hint_regel_id"
            "  FROM buchungsposition WHERE buchung_id = :b ORDER BY position_nr"
        ),
        {"b": buchung_id},
    ).all()


def _bewirtungszeilen():
    """Der Fall aus SPEC § 7: 100 € netto Bewirtung, davon 30 % nicht abziehbar."""
    return [
        dienst.ZeileEingabe("4650", "S", Decimal("83.30"), "9"),
        dienst.ZeileEingabe("4654", "S", Decimal("35.70"), "9"),
        dienst.ZeileEingabe("1200", "H", Decimal("119.00"), None),
    ]


def test_bewirtung_wird_ein_vorgang_mit_vier_positionen(db, mandant):
    """Der Vorzeigefall des Erklaer-Hint-Systems, jetzt über den Dienst.

    Vier Positionen unter EINEM Kopf — nicht zwei Buchungen, die zufaellig
    zusammengehoeren. Zwei getrennte Buchungen waeren fachlich falsch: Es ist
    ein Geschaeftsvorfall, und der Beleg gehoert an einen Vorgang.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=_bewirtungszeilen(),
        datum=date(2026, 3, 15),
        buchungstext="Geschäftsessen Kunde Meyer",
    )
    db.commit()

    zeilen = _positionen(db, ergebnis.buchung_id)
    assert [(z[0], z[1], z[2]) for z in zeilen] == [
        ("4650", "S", Decimal("70.00")),
        ("1576", "S", Decimal("19.00")),
        ("4654", "S", Decimal("30.00")),
        ("1200", "H", Decimal("119.00")),
    ]
    soll = sum(z[2] for z in zeilen if z[1] == "S")
    haben = sum(z[2] for z in zeilen if z[1] == "H")
    assert soll == haben == Decimal("119.00")


def test_zwei_steuersaetze_in_einer_buchung(db, mandant):
    """Buerobedarf 19 % und Fachliteratur 7 % auf einer Rechnung.

    Genau der Fall, den S2.4 fuer den E-Rechnungs-Vorschlag braucht.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            dienst.ZeileEingabe("4930", "S", Decimal("119.00"), "9"),
            dienst.ZeileEingabe("4940", "S", Decimal("107.00"), "8"),
            dienst.ZeileEingabe("1200", "H", Decimal("226.00"), None),
        ],
        datum=date(2026, 3, 15),
        buchungstext="Bürobedarf und Fachbuch",
    )
    db.commit()

    steuer = {z[0]: z[2] for z in _positionen(db, ergebnis.buchung_id) if z[0] in ("1576", "1571")}
    assert steuer == {"1576": Decimal("19.00"), "1571": Decimal("7.00")}, (
        "7 % gehört auf 1571, 19 % auf 1576 — die Verwechslung dieser beiden "
        "Konten war der schwerste Befund des Spec-Reviews"
    )


def test_unausgeglichene_zeilen_werden_nicht_gebucht(db, mandant):
    """Soll gleich Haben ist keine Empfehlung (§ 238 HGB).

    Wichtig ist auch, dass nichts halb entsteht: keine Buchung, und die
    Belegnummer bleibt unverbraucht. Eine Luecke im Nummernkreis waere ein
    GoBD-Verstoss (Vollstaendigkeit), und zwar ein unbemerkter.
    """
    benutzer_id, mandant_id = mandant
    vorher = db.execute(
        text("SELECT count(*) FROM buchung WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar()
    naechste_vorher = db.execute(
        text(
            "SELECT n.naechste_nr FROM nummernkreis n JOIN wirtschaftsjahr w ON w.id = n.wj_id"
            " WHERE w.mandant_id = :m AND w.jahr = 2026"
        ),
        {"m": mandant_id},
    ).scalar()

    with pytest.raises(dienst.BuchungsFehler, match="geht nicht auf"):
        dienst.buchen_zeilen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            zeilen=[
                dienst.ZeileEingabe("4980", "S", Decimal("119.00"), "9"),
                dienst.ZeileEingabe("1200", "H", Decimal("100.00"), None),
            ],
            datum=date(2026, 3, 15),
            buchungstext="Zahlendreher",
        )

    assert (
        db.execute(
            text("SELECT count(*) FROM buchung WHERE mandant_id = :m"), {"m": mandant_id}
        ).scalar()
        == vorher
    )
    naechste_nachher = db.execute(
        text(
            "SELECT n.naechste_nr FROM nummernkreis n JOIN wirtschaftsjahr w ON w.id = n.wj_id"
            " WHERE w.mandant_id = :m AND w.jahr = 2026"
        ),
        {"m": mandant_id},
    ).scalar()
    assert naechste_nachher == naechste_vorher, (
        "Eine abgelehnte Buchung darf keine Belegnummer verbrauchen"
    )


def test_vorschau_meldet_die_differenz_statt_zu_scheitern(db, mandant):
    """Die Maske speichert erst, wenn Soll und Haben uebereinstimmen (S1.2).

    Damit sie das anzeigen kann, muss die Vorschau den halbfertigen Stand
    liefern statt einen Fehler. Sonst saehe der Nutzer beim Tippen der zweiten
    Zeile nur eine Fehlermeldung und wuesste nicht, wie viel noch fehlt.
    """
    _, mandant_id = mandant
    v = dienst.vorschau_zeilen(
        db,
        zeilen=[
            dienst.ZeileEingabe("4980", "S", Decimal("119.00"), "9"),
            dienst.ZeileEingabe("1200", "H", Decimal("100.00"), None),
        ],
        datum=date(2026, 3, 15),
    )
    assert v["ausgeglichen"] is False
    assert v["differenz"] == "19.00"
    assert v["summe_soll"] == "119.00" and v["summe_haben"] == "100.00"
    assert len(v["positionen"]) == 3, "Der unfertige Satz wird trotzdem gezeigt"


def test_vorschau_meldet_ausgeglichen_wenn_es_aufgeht(db, mandant):
    _, mandant_id = mandant
    v = dienst.vorschau_zeilen(
        db, zeilen=_bewirtungszeilen(), datum=date(2026, 3, 15)
    )
    assert v["ausgeglichen"] is True
    assert v["differenz"] == "0.00"


def test_hint_haengt_an_jeder_erfassten_zeile(db, mandant):
    """E_RECHNUNG.md § 91 verlangt den Hint an jeder Buchungsposition.

    Gesetzt wurde er frueher nur an Position 1 — bei einer Bewirtung also am
    Konto 4650, waehrend ausgerechnet die Zeile 4654 („die 30 % mindern deinen
    Gewinn nicht“) ohne Erklaerung blieb. Die erzeugte Vorsteuerposition
    bekommt bewusst keinen: Sie entspricht keiner Eingabe des Nutzers.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=_bewirtungszeilen(),
        datum=date(2026, 3, 15),
        buchungstext="Geschäftsessen",
    )
    db.commit()

    hints = {z[0]: z[5] for z in _positionen(db, ergebnis.buchung_id)}
    assert hints["4650"] is not None
    assert hints["4654"] is not None, "Die nicht abziehbare Haelfte braucht ihre Erklärung"
    assert hints["1200"] is not None
    assert hints["1576"] is None, "Die erzeugte Steuerposition ist keine Eingabezeile"
    assert hints["4650"] != hints["4654"], (
        "4650 und 4654 haben eigene Regeln — beide dieselbe zu setzen hiesse, "
        "der Hint haengt doch wieder am Vorgang statt an der Zeile"
    )


def test_belegdatum_und_leistungsdatum_werden_uebernommen(db, mandant):
    """§ 13 UStG haengt am Leistungsdatum, nicht am Erfassungsdatum.

    Der Dienst kannte beide Felder laengst; entgegengenommen wurden sie nicht.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=_bewirtungszeilen(),
        datum=date(2026, 3, 15),
        belegdatum=date(2026, 2, 28),
        leistungsdatum=date(2026, 2, 20),
        buchungstext="Geschäftsessen mit spätem Beleg",
    )
    db.commit()

    zeile = db.execute(
        text("SELECT buchungsdatum, belegdatum, leistungsdatum FROM buchung WHERE id = :b"),
        {"b": ergebnis.buchung_id},
    ).first()
    assert zeile[0] == date(2026, 3, 15)
    assert zeile[1] == date(2026, 2, 28)
    assert zeile[2] == date(2026, 2, 20)


def test_kurzform_und_zeilenform_erzeugen_denselben_satz(db, mandant):
    """Die Kurzform ist nur eine Umrechnung, kein zweiter Rechenweg.

    Wuerde sie eigenstaendig rechnen, liefen die beiden Wege auseinander —
    und weil der AfA-Lauf die Kurzform benutzt und die Maske die Zeilenform,
    haetten dieselben Zahlen je nach Weg ein anderes Ergebnis.
    """
    benutzer_id, mandant_id = mandant
    kurz = dienst.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4980",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2026, 3, 15),
        buchungstext="Kurzform",
    )
    lang = dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            dienst.ZeileEingabe("4980", "S", Decimal("119.00"), "9"),
            dienst.ZeileEingabe("1200", "H", Decimal("119.00"), None),
        ],
        datum=date(2026, 3, 15),
        buchungstext="Zeilenform",
    )
    db.commit()

    def ohne_hint(zeilen):
        # Die Hint-Kennung darf abweichen: Sie ist eine Zeilen-ID, kein Rechenergebnis.
        return [z[:5] for z in zeilen]

    assert ohne_hint(_positionen(db, kurz.buchung_id)) == ohne_hint(
        _positionen(db, lang.buchung_id)
    )
    assert kurz.warnungen == lang.warnungen


def test_aktivierungswarnung_kommt_je_aufwandskonto(db, mandant):
    """Die Grenze des § 6 Abs. 2 EStG gilt je Wirtschaftsgut, nicht je Rechnung.

    Zwei Geraete auf einer Rechnung, jedes ueber der Grenze: Es braucht zwei
    Hinweise, und jeder muss sagen, welches Konto gemeint ist. Frueher pruefte
    die Warnung nur ein einziges Sollkonto — bei mehreren Zeilen waere sie
    stumm geblieben.
    """
    benutzer_id, mandant_id = mandant
    datum = date(2026, 3, 15)
    grenze = _gwg_grenze(db, datum)
    brutto = _brutto_fuer_netto(grenze + Decimal("600.00"))

    ergebnis = dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            dienst.ZeileEingabe("4930", "S", brutto, "9"),
            dienst.ZeileEingabe("4980", "S", brutto, "9"),
            dienst.ZeileEingabe("1200", "H", brutto * 2, None),
        ],
        datum=datum,
        buchungstext="Zwei Geräte",
    )
    db.commit()

    hinweise = _aktivierungshinweise(ergebnis.warnungen)
    assert len(hinweise) == 2, "Je Aufwandskonto ein Hinweis"
    assert any("4930" in h for h in hinweise) and any("4980" in h for h in hinweise), (
        "Der Hinweis muss das Konto nennen — sonst weiß der Nutzer bei mehreren "
        "Zeilen nicht, welche gemeint ist"
    )


def test_vorschau_und_buchen_warnen_auch_bei_mehreren_zeilen_gleich(db, mandant):
    benutzer_id, mandant_id = mandant
    datum = date(2026, 3, 15)
    brutto = _brutto_fuer_netto(_gwg_grenze(db, datum) + Decimal("600.00"))
    zeilen = [
        dienst.ZeileEingabe("4930", "S", brutto, "9"),
        dienst.ZeileEingabe("1200", "H", brutto, None),
    ]

    vorher = dienst.vorschau_zeilen(db, zeilen=zeilen, datum=datum)["warnungen"]
    ergebnis = dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=zeilen,
        datum=datum,
        buchungstext="Laptop",
    )
    db.commit()

    assert ergebnis.warnungen == vorher
    assert vorher, "Der Vergleich wäre wertlos, wenn beide Listen leer wären"


# ---------------------------------------------------------------------------
# Eingabepruefung der Schnittstelle
#
# Hier entscheidet sich, welchen Weg eine Anfrage nimmt — Zeilenform oder
# Kurzform. Waere beides zugleich erlaubt, haette dieselbe Anfrage je nach
# Auswertungsreihenfolge ein anderes Ergebnis, und zwar unbemerkt.
# ---------------------------------------------------------------------------
def test_eingabe_nimmt_die_kurzform_an():
    from app.api.buchen import BuchungEingabe

    e = BuchungEingabe(
        soll_konto="4980",
        haben_konto="1200",
        betrag="119,00",
        steuerschluessel="9",
        datum="2026-03-15",
        buchungstext="Bürobedarf",
    )
    assert e.zeilen is None, "Die Kurzform darf keine Zeilen erfinden"


def test_eingabe_uebersetzt_zeilen_mit_deutschem_komma():
    """Deutsche Nutzer tippen Komma. Das faengt die Schnittstelle ab, nicht die
    Oberflaeche — die API wird auch von anderen Stellen aufgerufen."""
    from app.api.buchen import BuchungEingabe

    e = BuchungEingabe(
        datum="2026-03-15",
        buchungstext="Geschäftsessen",
        zeilen=[
            {"konto": "4650", "soll_haben": "S", "betrag": "83,30", "steuerschluessel": "9"},
            {"konto": "4654", "soll_haben": "S", "betrag": "35,70", "steuerschluessel": "9"},
            {"konto": "1200", "soll_haben": "H", "betrag": "1.19"},
        ],
    )
    zeilen = e.als_zeilen()
    assert [(z.konto_nr, z.soll_haben, z.betrag, z.steuerschluessel) for z in zeilen] == [
        ("4650", "S", Decimal("83.30"), "9"),
        ("4654", "S", Decimal("35.70"), "9"),
        ("1200", "H", Decimal("1.19"), None),
    ]


def test_eingabe_lehnt_beide_formen_zugleich_ab():
    from pydantic import ValidationError

    from app.api.buchen import BuchungEingabe

    with pytest.raises(ValidationError, match="nicht beides"):
        BuchungEingabe(
            datum="2026-03-15",
            buchungstext="x",
            soll_konto="4980",
            haben_konto="1200",
            betrag="119,00",
            steuerschluessel="9",
            zeilen=[{"konto": "1200", "soll_haben": "H", "betrag": "1,00"}],
        )


def test_eingabe_lehnt_die_halbe_kurzform_ab():
    """Ein fehlendes Habenkonto darf nicht als „Zeilenform ohne Zeilen“ durchgehen."""
    from pydantic import ValidationError

    from app.api.buchen import BuchungEingabe

    with pytest.raises(ValidationError):
        BuchungEingabe(
            datum="2026-03-15", buchungstext="x", soll_konto="4980", betrag="119,00"
        )


def test_eingabe_lehnt_unplausibles_leistungsdatum_ab():
    """§ 13 UStG haengt am Leistungsdatum. Ein Tippfehler im Jahr faellt sonst
    erst bei der Voranmeldung auf — und dann ist die Buchung unveraenderbar."""
    from pydantic import ValidationError

    from app.api.buchen import BuchungEingabe

    with pytest.raises(ValidationError, match="plausiblen Bereichs"):
        BuchungEingabe(
            datum="2026-03-15",
            leistungsdatum="1926-03-15",
            buchungstext="x",
            zeilen=[
                {"konto": "4980", "soll_haben": "S", "betrag": "1,00"},
                {"konto": "1200", "soll_haben": "H", "betrag": "1,00"},
            ],
        )


# ---------------------------------------------------------------------------
# Das Leistungsdatum wird nicht mehr fabriziert (S6.3)
# ---------------------------------------------------------------------------
def test_fehlendes_leistungsdatum_bleibt_null(db, mandant):
    """Der Buchungsdienst hat ein fehlendes Leistungsdatum frueher beim
    Schreiben durch das Buchungsdatum ersetzt. An den Zahlen aendert der Wegfall
    nichts — die UStVA faellt ueber COALESCE auf dasselbe Datum zurueck. Er
    entscheidet aber darueber, ob die App zwischen „erfasst" und „ersetzt"
    unterscheiden und ihre eigene Luecke benennen kann.

    Die Gegenprobe im selben Test haelt die bewusste ASYMMETRIE fest:
    `belegdatum` behaelt seinen Ersatzwert, weil es an keinem Rechenweg haengt.
    Ohne diese Zusicherung raeumt der naechste Durchgang die Ungleichheit als
    Versehen auf — und nimmt der UStVA damit ihren Zaehler.
    """
    benutzer_id, mandant_id = mandant
    buchung_id = _buchen(db, benutzer_id, mandant_id)
    db.commit()

    zeile = db.execute(
        text("SELECT leistungsdatum, belegdatum, buchungsdatum FROM buchung WHERE id = :b"),
        {"b": buchung_id},
    ).one()
    leistungsdatum, belegdatum, buchungsdatum = zeile

    assert leistungsdatum is None, (
        "Das Leistungsdatum wird wieder aus dem Buchungsdatum fabriziert"
    )
    assert belegdatum == buchungsdatum, (
        "Der Ersatzwert des Belegdatums ist weggefallen — er ist hier gewollt"
    )


def test_journal_ist_nach_datum_sortiert_nicht_nach_belegnummer(db, mandant):
    """B-12, derselbe Denkfehler wie auf der Startseite.

    Der Docstring von `journal` nannte die Reihenfolge „chronologisch",
    sortiert wurde aber ueber `beleg_nr` — eine Nummer, die je
    Wirtschaftsjahr wieder bei 1 beginnt. Ein Mandant mit zwei Jahren bekam
    das aeltere Jahr oben, sobald es mehr Buchungen hatte.
    """
    benutzer_id, mandant_id = mandant
    for i in range(3):
        _buchen(
            db, benutzer_id, mandant_id,
            datum=date(2025, 5, i + 1), buchungstext=f"Alt {i + 1}",
        )
    _buchen(db, benutzer_id, mandant_id, datum=date(2026, 2, 3), buchungstext="Neu")
    db.commit()

    eintraege = dienst.journal(db, mandant_id)
    assert eintraege[0]["buchungstext"] == "Neu", (
        f"Oben steht {eintraege[0]['buchungstext']!r} statt der juengsten Buchung"
    )
    daten = [e["buchungsdatum"] for e in eintraege]
    assert daten == sorted(daten, reverse=True), f"nicht absteigend: {daten}"

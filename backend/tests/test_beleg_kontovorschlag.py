"""Tests des Kontovorschlags aus frueheren Buchungen.

Die Frage hinter jedem Test: Wann darf FibuKlar ein Konto vorschlagen — und
wann muss es schweigen? Ein falscher Vorschlag ist schlimmer als keiner, weil
er wie Wissen aussieht.

Das Belegarchiv ist durch das Speicherarchiv ersetzt; geprueft wird die
Fachlogik, nicht MinIO.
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
from app.services import beleg_kontovorschlag as kv  # noqa: E402
from app.services import beleg_vorschlag as eingang  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.services import mandant as mandant_dienst  # noqa: E402
from app.services import pdf  # noqa: E402
from app.services import storno as storno_dienst  # noqa: E402
from speicherarchiv import archiv  # noqa: E402,F401 — Fixture

TELEFON = "DE811907980"
BAECKER = "DE129273398"


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def mandant(db, archiv):  # noqa: F811
    email = f"kontovorschlag-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Vorschlagstest", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _rechnung(ust_id: str, nummer: str, betrag: str = "119,00", zusatz: str = "") -> bytes:
    return pdf.rendern(
        pdf.Auswertung(
            titel=f"Rechnung {nummer}",
            mandant="Musterlieferant GmbH",
            zeitraum="Rechnung",
            kopfangaben=[
                ("Rechnungsdatum", "14.03.2026"),
                ("USt-IdNr.", ust_id),
                ("Hinweis", zusatz or "Vielen Dank für Ihren Auftrag."),
            ],
            tabellen=[
                pdf.Tabelle(
                    spalten=[
                        pdf.Spalte("Pos", 0.1),
                        pdf.Spalte("Bezeichnung", 0.6),
                        pdf.Spalte("Betrag", 0.3, True),
                    ],
                    zeilen=[
                        ["1", "Leistung laut Vertrag", f"{betrag} EUR"],
                        ["", "Gesamtbetrag", f"{betrag} EUR"],
                    ],
                )
            ],
        )
    )


def _beleg(db, mandant, ust_id: str, nummer: str, zusatz: str = "") -> str:
    benutzer_id, mandant_id = mandant
    eintrag = eingang.erkennen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=_rechnung(ust_id, nummer, zusatz=zusatz),
        dateiname=f"{nummer}.pdf",
    )
    db.commit()
    assert eintrag["lesart"]["status"] == "GELESEN"
    return eintrag["id"]


def _buche(db, mandant, beleg_id: str, konto: str, *, satz: str | None = "19", gegen: str = "1200"):
    benutzer_id, mandant_id = mandant
    ergebnis = buch_dienst.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=[
            buch_dienst.ZeileEingabe(
                konto, "S", Decimal("119.00"), steuersatz=Decimal(satz) if satz else None
            ),
            buch_dienst.ZeileEingabe(gegen, "H", Decimal("119.00")),
        ],
        datum=date(2026, 3, 15),
        buchungstext="Rechnung",
        beleg_id=beleg_id,
    )
    db.commit()
    return ergebnis.buchung_id


def test_derselbe_aussteller_bekommt_das_konto_vom_letzten_mal(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1"), "4920")
    neu = _beleg(db, mandant, TELEFON, "T-2")

    ergebnis = kv.vorschlagen(db, mandant_id, neu)
    v = ergebnis["vorschlag"]
    assert v is not None, ergebnis["grund"]
    assert v["konto"] == "4920"
    assert v["seite"] == "S"
    assert v["gegenkonto"] == "1200"
    assert v["steuer"] == {"art": "SATZ", "satz": "19.00"}
    assert (v["treffer"], v["von"]) == (1, 1)
    # Der Vorschlag sagt, worauf er sich stuetzt.
    assert TELEFON in v["merkmal"]
    assert TELEFON in ergebnis["grund"]


def test_ein_neuer_aussteller_bekommt_keinen_vorschlag(db, mandant):
    """Ein Konto zu raten waere die Sorte Hilfe, die das Projekt verbietet."""
    _, mandant_id = mandant
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1"), "4920")
    fremd = _beleg(db, mandant, BAECKER, "B-1")

    ergebnis = kv.vorschlagen(db, mandant_id, fremd)
    assert ergebnis["vorschlag"] is None
    assert "noch kein Beleg gebucht" in ergebnis["grund"]


def test_uneinige_fruehere_buchungen_ergeben_keinen_vorschlag(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1"), "4920")
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-2"), "4925")
    neu = _beleg(db, mandant, TELEFON, "T-3")

    ergebnis = kv.vorschlagen(db, mandant_id, neu)
    assert ergebnis["vorschlag"] is None
    assert "4920" in ergebnis["grund"] and "4925" in ergebnis["grund"]


def test_die_mehrheit_entscheidet(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1"), "4920")
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-2"), "4920")
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-3"), "4925")
    neu = _beleg(db, mandant, TELEFON, "T-4")

    v = kv.vorschlagen(db, mandant_id, neu)["vorschlag"]
    assert v is not None
    assert v["konto"] == "4920"
    assert (v["treffer"], v["von"]) == (2, 3)


def test_eine_stornierte_buchung_ist_kein_vorbild(db, mandant):
    benutzer_id, mandant_id = mandant
    falsch = _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1"), "4925")
    storno_dienst.stornieren(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        buchung_id=falsch,
        grund="Falsches Konto",
    )
    db.commit()
    neu = _beleg(db, mandant, TELEFON, "T-2")

    assert kv.vorschlagen(db, mandant_id, neu)["vorschlag"] is None


def test_buchungen_anderer_mandanten_zaehlen_nicht(db, mandant, archiv):  # noqa: F811
    _, mandant_id = mandant
    benutzer_b = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": f"kontovorschlag-b-{sec.secrets.token_hex(6)}@example.de"},
    ).scalar_one()
    mandant_b = buch_dienst.mandant_anlegen(db, benutzer_b, "Anderer Mandant", None, 2026)
    db.commit()
    anderer = (benutzer_b, mandant_b)
    _buche(db, anderer, _beleg(db, anderer, TELEFON, "X-1", zusatz="Mandant B"), "4920")

    neu = _beleg(db, mandant, TELEFON, "T-1")
    assert kv.vorschlagen(db, mandant_id, neu)["vorschlag"] is None


def test_die_eigene_ust_id_macht_nicht_alle_lieferanten_gleich(db, mandant):
    """Bei Reverse Charge steht die USt-IdNr. des EMPFAENGERS auf der Rechnung.
    Zaehlte sie als Ausstellermerkmal, waeren alle solchen Lieferanten einer."""
    benutzer_id, mandant_id = mandant
    mandant_dienst.stammdaten_setzen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        name="Vorschlagstest",
        rechtsform=None,
        steuernummer=None,
        ust_id=TELEFON,
    )
    db.commit()
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1"), "4920")
    neu = _beleg(db, mandant, TELEFON, "T-2")

    ergebnis = kv.vorschlagen(db, mandant_id, neu)
    assert ergebnis["vorschlag"] is None
    assert "wiedererkennen" in ergebnis["grund"]


def test_ohne_steuer_gebucht_wird_ohne_steuer_vorgeschlagen(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, _beleg(db, mandant, BAECKER, "V-1"), "4360", satz=None)
    neu = _beleg(db, mandant, BAECKER, "V-2")

    v = kv.vorschlagen(db, mandant_id, neu)["vorschlag"]
    assert v is not None
    assert v["konto"] == "4360"
    assert v["steuer"] == {"art": "OHNE"}


def test_der_buchungsvorschlag_liest_einen_ungelesenen_beleg_nach(db, mandant):
    """Die Maske haengt Belege ueber den Weg an, der nicht liest."""
    from app.services import belege as belege_dienst

    benutzer_id, mandant_id = mandant
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1"), "4920")
    info = belege_dienst.hochladen(
        db, mandant_id=mandant_id, inhalt=_rechnung(TELEFON, "T-2"), dateiname="T-2.pdf"
    )
    db.commit()

    ergebnis = eingang.buchungsvorschlag(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=info.id
    )
    db.commit()
    assert ergebnis["beleg"]["lesart"]["status"] == "GELESEN"
    assert ergebnis["beleg"]["lesart"]["betrag_brutto"]["wert"] == "119.00"
    assert ergebnis["konto"]["konto"] == "4920"
    assert ergebnis["konto_grund"]


# ---------------------------------------------------------------------------
# Die Vermutung nach Belegart — fuer Aussteller ohne Vorgeschichte
# ---------------------------------------------------------------------------
def test_ein_neuer_aussteller_bekommt_eine_vermutung_nach_belegart(db, mandant):
    benutzer_id, mandant_id = mandant
    neu = _beleg(db, mandant, BAECKER, "M-1", zusatz="Mobilfunk Monatsbeitrag März")

    ergebnis = eingang.buchungsvorschlag(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=neu
    )
    assert ergebnis["konto"] is None
    v = ergebnis["vermutung"]
    assert v is not None
    # Das Konto kommt aus den Kategorie-Stammdaten, nicht aus dem Code.
    erwartet = db.execute(
        text("SELECT konto_nr FROM kategorie WHERE schluessel = 'telefon'")
    ).scalar_one()
    assert v["konto"] == erwartet
    assert v["stichworte"] == ["mobilfunk"]
    # Die Zuordnung ist ungeprueft, und das wird mitgeliefert.
    assert v["verifiziert"] is False


def test_die_erfahrung_geht_vor_die_vermutung(db, mandant):
    """Wurde der Aussteller schon gebucht, wird nicht mehr vermutet — auch
    wenn der Text nach etwas anderem klingt."""
    benutzer_id, mandant_id = mandant
    _buche(db, mandant, _beleg(db, mandant, TELEFON, "T-1", zusatz="Mobilfunk"), "4925")
    neu = _beleg(db, mandant, TELEFON, "T-2", zusatz="Mobilfunk April")

    ergebnis = eingang.buchungsvorschlag(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=neu
    )
    assert ergebnis["konto"]["konto"] == "4925"
    assert ergebnis["vermutung"] is None


def test_ohne_stichwort_keine_vermutung(db, mandant):
    _, mandant_id = mandant
    neu = _beleg(db, mandant, BAECKER, "X-1")
    assert kv.vermuten(db, mandant_id, neu) is None


def test_zwei_gleich_gute_kategorien_ergeben_keine_vermutung(db, mandant):
    _, mandant_id = mandant
    neu = _beleg(db, mandant, BAECKER, "X-2", zusatz="Mobilfunk und Hosting")
    assert kv.vermuten(db, mandant_id, neu) is None


def test_die_mehreren_stichworte_entscheiden(db, mandant):
    _, mandant_id = mandant
    neu = _beleg(db, mandant, BAECKER, "X-3", zusatz="Hosting Domain und Mobilfunk")
    v = kv.vermuten(db, mandant_id, neu)
    assert v is not None
    assert sorted(v["stichworte"]) == ["domain", "hosting"]


def test_nichtssagende_woerter_zaehlen_nicht():
    woerter = kv._woerter("Kunde: Max Mustermann, Versand per Paket nach Essen")
    assert kv._treffer("restaurant geschaeftsessen essen kunde bewirtung", woerter) == []
    assert kv._treffer("briefmarke paket dhl versand", woerter) == []


def test_umlaute_und_wortanfaenge_werden_erkannt():
    woerter = kv._woerter("Hotelrechnung Übernachtung, Bahnhofstraße 3")
    # „hotel" als Wortanfang, „uebernachtung" trotz Umlaut — aber „bahn"
    # nicht in der Bahnhofstrasse.
    assert kv._treffer("dienstreise hotel bahn flug uebernachtung", woerter) == [
        "hotel",
        "uebernachtung",
    ]


# ---------------------------------------------------------------------------
# Merkmale — ohne Datenbank
# ---------------------------------------------------------------------------
def test_merkmale_staerkstes_zuerst_und_ohne_leerzeichen():
    text_ = (
        "Muster GmbH · www.muster-shop.de\nUSt-IdNr. DE 811907980\n"
        "IBAN DE89 3704 0044 0532 0130 00"
    )
    assert kv.merkmale_finden(text_) == [
        ("UST_ID", "DE811907980"),
        ("IBAN", "DE89370400440532013000"),
        ("DOMAIN", "MUSTER-SHOP.DE"),
    ]


def test_eine_rechnungsnummer_ist_keine_iban():
    assert kv.merkmale_finden("Rechnung RE26 0815 vom 14.03.2026") == []

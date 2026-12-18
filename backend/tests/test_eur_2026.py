"""Tests des Formularjahrgangs Anlage EÜR 2026.

Der Vordruck 2026 (BMF-Schreiben vom 01.09.2026) hat im Ausgabenteil eine
neue Zeile 27 bekommen. Ab dort verschieben sich die Nummern: Waren von 27 auf
29, alles ab der alten Zeile 29 um eins. Das ist der Fall, in dem eine EÜR
still falsch wird — die Beträge stimmen, die Felder in ELSTER nicht.

Geprüft wird deshalb dreierlei: dass der Jahrgang 2026 dieselben Konten wie
2025 zuordnet und nur die Nummern verschiebt; dass die Auswertung 2026 die
Beträge in die neuen Zeilen stellt; und dass nirgends mehr eine Nummer des
Jahrgangs 2025 fest im Code steht (Summenzeilen, Hinweise, Pauschalen).
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
import re
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.seed import lade_eur  # noqa: E402
from app.services import abschluss  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import eur  # noqa: E402

SEED = Path(lade_eur.__file__).parent


def _neu(n: int) -> int:
    """Die Verschiebung laut Vordruck 2026."""
    if n <= 26 or n == 28:
        return n
    if n == 27:
        return 29
    return n + 1


# ---------------------------------------------------------------------------
# Die Seed-Datei
# ---------------------------------------------------------------------------
def test_2026_ordnet_dieselben_konten_zu_nur_mit_neuen_nummern():
    z25, m25, l25, ll25 = lade_eur._lies_datei(SEED / "eur_2025.csv")
    z26, m26, l26, ll26 = lade_eur._lies_datei(SEED / "eur_2026.csv")

    def ohne_jahr(m, umnummern):
        return sorted(
            (
                str(_neu(int(x["zeile"]))) if umnummern else x["zeile"],
                x["von_konto"], x["bis_konto"], x["quelle"], x["richtung"] or "",
                x["vorzeichen"], x["besteuerungsart_filter"] or "", x["spalte"] or "",
            )
            for x in m
        )

    assert ohne_jahr(m26, False) == ohne_jahr(m25, True)
    assert [(x["von_konto"], x["bis_konto"]) for x in l26] == [
        (x["von_konto"], x["bis_konto"]) for x in l25
    ]
    # Die Bezeichnungen sind wörtlich dieselben — bis auf die Zeilennummern,
    # auf die eine Bezeichnung selbst verweist („Übertrag (Summe/Differenz
    # Zeilen 77 bis 90)" statt „76 bis 89").
    def ohne_ziffern(b):
        return re.sub(r"\d+", "#", b)

    assert sorted((z["zeile"], ohne_ziffern(z["bezeichnung"])) for z in z26) == sorted(
        (str(_neu(int(z["zeile"]))), ohne_ziffern(z["bezeichnung"])) for z in z25
    )
    assert all(z["verifiziert"] for z in z26)
    assert all(z["jahr"] == 2026 for z in z26)


@pytest.mark.parametrize(
    "nummer,anfang",
    [
        # Querverweise aus Vordruck und Anleitung 2026
        ("29", "Waren, Rohstoffe"),
        ("30", "Bezogene Fremdleistungen"),
        ("38", "Auflösung Sammelposten"),
        ("39", "Restbuchwerte"),
        ("57", "Übrige Schuldzinsen"),
        ("58", "Gezahlte und nach § 15 UStG"),
        ("63", "Geschenke"),
        ("64", "Bewirtungsaufwendungen"),
        ("66", "Aufwendungen für ein häusliches Arbeitszimmer"),
        ("67", "Tagespauschale"),
        ("76", "Summe Betriebsausgaben"),
        ("91", "Übertrag (Summe/Differenz Zeilen 77 bis 90)"),
        # unverändert
        ("12", "Betriebseinnahmen als umsatzsteuerlicher Kleinunternehmer"),
        ("17", "Vereinnahmte Umsatzsteuer"),
        ("23", "Summe Betriebseinnahmen"),
    ],
)
def test_zeilennummern_2026_nach_dem_amtlichen_vordruck(nummer, anfang):
    zeilen, *_ = lade_eur._lies_datei(SEED / "eur_2026.csv")
    treffer = [z for z in zeilen if z["bezeichnung"].startswith(anfang)]
    assert [z["zeile"] for z in treffer] == [nummer]


def test_ohne_jahr_laedt_der_lader_alle_jahrgaenge():
    assert {2025, 2026} <= set(lade_eur.jahrgaenge())


# ---------------------------------------------------------------------------
# Die Auswertung 2026
# ---------------------------------------------------------------------------
@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    s = sessionmaker(bind=motor, expire_on_commit=False, future=True)()
    try:
        yield s
        s.commit()
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def mandant(db):
    if not db.execute(
        text("SELECT 1 FROM eur_zeile WHERE veranlagungszeitraum = 2026 LIMIT 1")
    ).first():
        pytest.fail(
            "Jahrgang 2026 fehlt in der Testdatenbank — "
            "`python app/seed/lade_eur.py 2026` gegen sie laufen lassen."
        )
    email = f"eur2026-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "EÜR-2026-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _buche(db, mandant, *, soll, haben, brutto, schluessel="0"):
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=soll,
        haben_konto=haben,
        brutto=Decimal(brutto),
        steuerschluessel=schluessel,
        datum=date(2026, 6, 15),
        buchungstext="Test 2026",
    )


def _zeile(a, nummer):
    return next((z for z in a.zeilen if z.zeile == nummer), None)


def test_auswertung_2026_stellt_die_betraege_in_die_neuen_zeilen(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="11900.00", schluessel="3")
    _buche(db, mandant, soll="4930", haben="1200", brutto="1190.00", schluessel="9")
    _buche(db, mandant, soll="3200", haben="1200", brutto="500.00")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2026)
    assert a.verifiziert is True
    assert _zeile(a, "15").betrag == Decimal("10000.00")
    assert _zeile(a, "17").betrag == Decimal("1900.00")
    # Vorsteuer 2026 in Zeile 58 (2025: 57), Bürobedarf als Arbeitsmittel in 52
    assert _zeile(a, "58").betrag == Decimal("190.00")
    assert _zeile(a, "52").betrag == Decimal("1000.00")
    # Waren 2026 in Zeile 29 (2025: 27); Zeile 27 trägt im neuen Vordruck die
    # Rücklage Tierbewertung und hat hier keine Zuordnung.
    assert _zeile(a, "29").betrag == Decimal("500.00")
    assert _zeile(a, "27") is None

    # Die Summenzeilen werden an der Bezeichnung erkannt: 23, 76 und 91.
    assert _zeile(a, "23").betrag == Decimal("11900.00")
    assert _zeile(a, "23").ist_summe
    assert _zeile(a, "76").betrag == Decimal("1690.00")
    assert _zeile(a, "76").ist_summe
    assert _zeile(a, "91").betrag == Decimal("10210.00")
    assert a.gewinn == Decimal("10210.00")
    assert a.kontrolle["stimmt"] is True

    # Die Hinweise nennen die Zeilen des Jahrgangs 2026.
    text_ = " ".join(a.hinweise)
    assert "Betriebsausgabe in Zeile 58" in text_
    assert "der Zeilen 63 bis 68" in text_
    assert "Zeile 57" not in text_


def test_auswertung_2025_bleibt_beim_vordruck_2025(db):
    """Gegenprobe: Der alte Jahrgang wird weiter nach seinem eigenen Schema
    ausgewertet — mit den Summen in 23, 75 und 90."""
    email = f"eur2025-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "EÜR-2025-Gegenprobe", None, 2025)
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, soll_konto="4930",
        haben_konto="1200", brutto=Decimal("1190.00"), steuerschluessel="9",
        datum=date(2025, 6, 15), buchungstext="Test 2025",
    )
    db.commit()
    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    assert _zeile(a, "57").betrag == Decimal("190.00")
    assert {z.zeile for z in a.zeilen if z.ist_summe} == {"23", "75", "90"}
    assert "Betriebsausgabe in Zeile 57" in " ".join(a.hinweise)


# ---------------------------------------------------------------------------
# Die Abschlusspauschalen hängen am Jahrgang
# ---------------------------------------------------------------------------
def test_pauschalen_nennen_die_zeile_ihres_jahrgangs(db):
    def zeilen(jahr):
        return {p["art"]: p["eur_zeile"] for p in abschluss.pauschalen(db, jahr)}

    assert zeilen(2025) == {
        "ARBEITSZIMMER_JAHRESPAUSCHALE": "65",
        "HOMEOFFICE_TAGESPAUSCHALE": "66",
    }
    assert zeilen(2026) == {
        "ARBEITSZIMMER_JAHRESPAUSCHALE": "66",
        "HOMEOFFICE_TAGESPAUSCHALE": "67",
    }


def test_kontrolle_2026_erkennt_die_umsatzsteuerzeilen_an_der_bezeichnung(db, mandant):
    """Am 14.10.2026 auf dem Server gefunden: Die Kontrollrechnung kannte die
    Umsatzsteuerzeilen als 17, 18, 57 und 58 — die Nummern von 2025. 2026 ist
    57 die Zeile „Übrige Schuldzinsen", und die Zahlung an das Finanzamt steht
    in 59. Beim Demo-Mandanten lag die Kontrolle deshalb um genau die
    Umsatzsteuer-Vorauszahlung daneben."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1780", haben="1200", brutto="1000.00")
    _buche(db, mandant, soll="1200", haben="1780", brutto="300.00")
    _buche(db, mandant, soll="2110", haben="1200", brutto="100.00")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2026)
    assert _zeile(a, "59").betrag == Decimal("1000.00"), "Zahlung an das Finanzamt"
    assert _zeile(a, "18").betrag == Decimal("300.00"), "Erstattung"
    assert _zeile(a, "57").betrag == Decimal("100.00"), "Schuldzinsen"
    assert a.kontrolle["stimmt"] is True, a.kontrolle
    assert a.kontrolle["wirkung_umsatzsteuerzeilen"] == "-700.00"


def test_umsatzsteuer_vorjahr_2026_zaehlt_wie_die_vorauszahlungen(db, mandant):
    """Wie 2025 (EUR-18-01): 1790 und 1791 laufen in die Zeilen 18 und 59."""
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="1790", brutto="300.00")
    _buche(db, mandant, soll="1790", haben="1200", brutto="100.00")
    db.commit()

    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2026)
    assert _zeile(a, "18").betrag == Decimal("300.00"), "Erstattung"
    assert _zeile(a, "59").betrag == Decimal("100.00"), "Zahlung an das Finanzamt"
    assert a.kontrolle["stimmt"] is True, a.kontrolle


def test_storno_zaehlt_in_den_zahlungsstromzeilen_nicht_doppelt(db, mandant):
    """EUR-19-01: Ein stornierter Satz und sein Stornosatz dürfen in Zeile 58 nichts zählen.

    Die Zeilen der Quelle ZAHLUNGSSTROM zählen eine Richtung brutto. Ohne
    Ausnahme für Stornos blieb die Vorsteuer des stornierten Satzes stehen,
    obwohl die Gegenbuchung auf der anderen Seite lag: Wer einen Satz
    stornierte und neu buchte, bekam die Vorsteuer doppelt (2026 am Server:
    417,27 statt 272,31 Euro).
    """
    from app.services import storno

    benutzer_id, mandant_id = mandant
    erg = buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4930",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2026, 6, 15),
        buchungstext="Falsch gebucht",
    )
    db.commit()
    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2026)
    assert _zeile(a, "58").betrag == Decimal("19.00")

    storno.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=erg.buchung_id, grund="Test: falsches Gegenkonto",
    )
    db.commit()
    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2026)
    zeile = _zeile(a, "58")
    assert zeile is None or zeile.betrag == Decimal("0.00"), "Storno hebt die Vorsteuer auf"

    _buche(db, mandant, soll="4930", haben="1200", brutto="119.00", schluessel="9")
    db.commit()
    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2026)
    assert _zeile(a, "58").betrag == Decimal("19.00"), "nur die Neubuchung zählt"
    assert a.kontrolle["stimmt"] is True, a.kontrolle

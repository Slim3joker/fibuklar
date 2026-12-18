"""Tests der Startseite.

Das Dashboard rechnet nichts selbst — es sammelt. Geprueft wird deshalb, dass
es dieselben Zahlen zeigt wie die Dienste, aus denen es sie holt, und dass die
offenen Punkte tatsaechlich erscheinen, wenn etwas offen ist.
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
from app.services import buchen as buch  # noqa: E402
from app.services import dashboard as dash  # noqa: E402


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
    email = f"dash-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Dashboard-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def test_frischer_mandant_zeigt_nullen_statt_fehler(db, mandant):
    """Ein leeres Dashboard ist ein gueltiger Zustand, keine Ausnahme."""
    _, mandant_id = mandant
    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 15))
    assert d["kennzahlen"]["buchungen_jahr"] == 0
    assert d["kennzahlen"]["bank"] == "0.00"
    assert d["kennzahlen"]["anlagen_anzahl"] == 0


def test_ohne_wirtschaftsjahr_wird_das_als_aufgabe_gemeldet(db, mandant):
    """Statt einer Fehlermeldung: der konkrete naechste Schritt."""
    _, mandant_id = mandant
    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2099, 6, 15))
    aufgaben = [p for p in d["zu_tun"] if p["art"] == "WIRTSCHAFTSJAHR"]
    assert aufgaben, "Das fehlende Wirtschaftsjahr muss als Aufgabe erscheinen"
    assert aufgaben[0]["ziel"] == "/mandant"
    assert aufgaben[0]["dringlichkeit"] == "hoch"


def test_bankbestand_und_umsatz_stimmen(db, mandant):
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="1200", haben_konto="8400", brutto=Decimal("11900.00"),
        steuerschluessel="3", datum=date(2026, 6, 5), buchungstext="Rechnung",
    )
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4930", haben_konto="1200", brutto=Decimal("1190.00"),
        steuerschluessel="9", datum=date(2026, 6, 20), buchungstext="Material",
    )
    db.commit()

    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 30))
    assert d["kennzahlen"]["bank"] == "10710.00", "11900 rein, 1190 raus"
    assert d["kennzahlen"]["umsatz_monat"] == "10000.00", "netto"
    assert d["kennzahlen"]["ergebnis_monat"] == "9000.00"
    assert d["kennzahlen"]["buchungen_jahr"] == 2
    assert len(d["letzte_buchungen"]) == 2


def test_bankbestand_zaehlt_nur_das_laufende_wirtschaftsjahr(db, mandant):
    """DASH-BANK-01: Jedes Wirtschaftsjahr beginnt mit eigenem Anfangsbestand
    (1200 an 9000). Ueber alle Jahre summiert zaehlte die Startseite eine
    Zahlung aus 2025 in den Bestand 2026 hinein: N26 253,70 €, Startseite
    73,70 €."""
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4930", haben_konto="1200", brutto=Decimal("180.00"),
        steuerschluessel="9", datum=date(2025, 7, 17), buchungstext="Abo 2025",
    )
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="1200", haben_konto="8400", brutto=Decimal("1190.00"),
        steuerschluessel="3", datum=date(2026, 6, 5), buchungstext="Rechnung 2026",
    )
    db.commit()

    assert dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 30))[
        "kennzahlen"]["bank"] == "1190.00", "2025 gehoert nicht in den Bestand 2026"
    assert dash.uebersicht(db, mandant_id=mandant_id, heute=date(2025, 12, 31))[
        "kennzahlen"]["bank"] == "-180.00"


def test_offene_afa_erscheint_erst_im_dezember(db, mandant):
    """Im Juni auf die Jahresabschreibung hinzuweisen waere Panikmache —
    gebucht wird sie ohnehin erst zum Jahresende."""
    benutzer_id, mandant_id = mandant
    anl.anlegen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        bezeichnung="Laptop", anschaffungsdatum=date(2026, 2, 1),
        ak_netto=Decimal("1200.00"), methode="LINEAR",
        nutzungsdauer_jahre=3, anlagekonto="0420",
    )
    db.commit()

    juni = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 15))
    assert not [p for p in juni["zu_tun"] if p["art"] == "AFA"]

    dezember = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 12, 15))
    afa = [p for p in dezember["zu_tun"] if p["art"] == "AFA"]
    assert afa, "Im Dezember muss die offene Abschreibung erscheinen"
    assert afa[0]["ziel"] == "/anlagen"


def test_anlagevermoegen_zeigt_den_restbuchwert(db, mandant):
    benutzer_id, mandant_id = mandant
    anl.anlegen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        bezeichnung="Firmenwagen", anschaffungsdatum=date(2026, 1, 1),
        ak_netto=Decimal("30000.00"), methode="LINEAR",
        nutzungsdauer_jahre=6, anlagekonto="0320", aufwandskonto="4832",
    )
    db.commit()
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()

    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 12, 31))
    assert d["kennzahlen"]["anlagen_anzahl"] == 1
    assert d["kennzahlen"]["anlagen_restbuchwert"] == "25000.00"


def test_ungepruefte_stammdaten_werden_gemeldet(db, mandant):
    """Solange die steuerlichen Werte ungeprueft sind, steht das auf der
    Startseite — nicht nur versteckt in einer Fussnote."""
    _, mandant_id = mandant
    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 15))
    punkte = [p for p in d["zu_tun"] if p["art"] == "STAMMDATEN"]
    assert punkte, "Ungeprueftes muss sichtbar sein"
    assert d["kennzahlen"]["ungeprueft"]["afa_grenzen"] > 0


def test_dringendes_steht_oben(db, mandant):
    _, mandant_id = mandant
    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2099, 6, 15))
    rang = {"hoch": 0, "mittel": 1, "niedrig": 2}
    werte = [rang[p["dringlichkeit"]] for p in d["zu_tun"]]
    assert werte == sorted(werte), "Die Liste muss nach Dringlichkeit sortiert sein"


# ---------------------------------------------------------------------------
# B-13: „zuletzt gebucht" waren die aeltesten
# ---------------------------------------------------------------------------
def test_zuletzt_gebucht_ist_nach_datum_sortiert_nicht_nach_belegnummer(db, mandant):
    """Der Nummernkreis beginnt in JEDEM Wirtschaftsjahr wieder bei 1.

    Nach `beleg_nr DESC` sortiert stand deshalb nicht die juengste Buchung
    oben, sondern die des Jahres mit den meisten Buchungen. Mit LIMIT 5 blieb
    von einem Mandanten mit zwei Jahren gar nichts Aktuelles uebrig: Die
    Startseite zeigte als „zuletzt gebucht" dauerhaft die AfA-Buchungen vom
    31.12. des Vorjahres.

    Der Test baut genau diese Lage nach — 2025 bekommt sechs Buchungen, 2026
    nur eine. Nach der alten Sortierung traegt 2025 die Nummern 1 bis 6 und
    2026 die 1; die Liste bestuende dann ausschliesslich aus 2025.
    """
    benutzer_id, mandant_id = mandant
    for i in range(6):
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
            steuerschluessel="9", datum=date(2025, 3, i + 1),
            buchungstext=f"Alt {i + 1}",
        )
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="9", datum=date(2026, 6, 15), buchungstext="Neu",
    )
    db.commit()

    letzte = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 20))["letzte_buchungen"]
    assert letzte, "Die Liste ist leer"
    assert letzte[0]["text"] == "Neu", (
        f"Oben steht {letzte[0]['text']!r} statt der juengsten Buchung — "
        "vermutlich wieder nach beleg_nr sortiert"
    )
    datumsfolge = [z["datum"] for z in letzte]
    assert datumsfolge == sorted(datumsfolge, reverse=True), (
        f"Die Liste ist nicht absteigend nach Datum: {datumsfolge}"
    )


def test_ungepruefte_stammdaten_nennen_keine_null(db, mandant):
    """Der Satz zaehlte alle drei Gruppen auf, auch die mit 0.

    „0 Steuerschluessel, 24 BWA-Bereiche und 4 AfA-Wertgrenzen" liest sich wie
    ein Anzeigefehler und macht die beiden echten Zahlen unglaubwuerdig. Ein
    Hinweis, dem man nicht glaubt, ist schlechter als keiner.
    """
    _, mandant_id = mandant
    aufgaben = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 20))["zu_tun"]
    stammdaten = [a for a in aufgaben if a["art"] == "STAMMDATEN"]
    for a in stammdaten:
        assert not a["text"].startswith("0 "), a["text"]
        assert " 0 " not in a["text"], (
            f"Der Hinweis nennt eine Gruppe mit 0 Eintraegen: {a['text']!r}"
        )


# ---------------------------------------------------------------------------
# Die Startseite zeigt, was hinter ihr liegt
# ---------------------------------------------------------------------------
def test_verlauf_hat_zwoelf_monate_und_passt_zu_den_kennzahlen(db, mandant):
    """Zwoelf Monatswerte statt einer Zahl.

    Ein einzelner Monatswert sagt nicht, ob er gut ist. Geprueft wird hier
    zweierlei: dass alle zwoelf Monate da sind — auch die kuenftigen, sonst
    haette das Diagramm eine wandernde Breite — und dass der Wert des
    laufenden Monats derselbe ist wie in der Kennzahlenkachel darueber. Zwei
    Zahlen fuer dieselbe Sache auf einer Seite waeren genau die zweite
    Wahrheit, die der Moduldocstring ausschliesst.
    """
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="1200", haben_konto="8400", brutto=Decimal("2380.00"),
        steuerschluessel="3", datum=date(2026, 6, 10), buchungstext="Erlös Juni",
    )
    db.commit()

    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 20))
    assert len(d["verlauf"]) == 12
    assert [e["monat"] for e in d["verlauf"]] == list(range(1, 13))

    juni = next(e for e in d["verlauf"] if e["monat"] == 6)
    assert Decimal(juni["umsatz"]) == Decimal(d["kennzahlen"]["umsatz_monat"]), (
        "Der Verlauf zeigt für den laufenden Monat etwas anderes als die Kachel"
    )
    assert Decimal(juni["ergebnis"]) == Decimal(d["kennzahlen"]["ergebnis_monat"])


def test_offene_bankumsaetze_werden_zur_aufgabe(db, mandant):
    """Ein eingelesener Kontoauszug ist erst dann Buchhaltung, wenn die
    Umsaetze zugeordnet sind. Bis dahin lagen sie in bank_umsatz und niemand
    sah sie, ausser er ging von sich aus auf die Bankseite."""
    from app.services import bank as bank_dienst

    benutzer_id, mandant_id = mandant
    csv = (
        "Buchungstag;Verwendungszweck;Betrag;Waehrung\r\n"
        "10.06.2026;Miete Büro Juni;-620,00;EUR\r\n"
        "12.06.2026;Rechnung 2026-030;1.190,00;EUR\r\n"
    ).encode("utf-8")
    bank_dienst.importieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, inhalt=csv,
        dateiname="auszug.csv",
        zuordnung={
            "buchungstag": "Buchungstag",
            "betrag": "Betrag",
            "waehrung": "Waehrung",
            "verwendungszweck": "Verwendungszweck",
            "gegenpartei": None,
            "vorzeichen": None,
        },
        sachkonto_nr="1200",
    )
    db.commit()

    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 20))
    assert d["kennzahlen"]["bank_offen"] == 2
    assert d["bereiche"]["bank_offen"] == 2
    aufgabe = next((a for a in d["zu_tun"] if a["art"] == "BANK"), None)
    assert aufgabe is not None, "Offene Bankumsätze tauchen nicht in den Aufgaben auf"
    assert "2 Bankumsätze" in aufgabe["titel"]
    assert aufgabe["ziel"] == "/bank"


def test_bereiche_zaehlen_was_da_ist(db, mandant):
    """Zehn gleich aussehende Kacheln sind eine Liste von Links, kein
    Ueberblick. Jede Zahl hier ist an anderer Stelle bereits erhoben und wird
    nur weitergereicht — deshalb muss sie mit der Quelle uebereinstimmen."""
    benutzer_id, mandant_id = mandant
    for i in range(3):
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
            steuerschluessel="9", datum=date(2026, 4, i + 1),
            buchungstext=f"Aufwand {i + 1}",
        )
    db.commit()

    d = dash.uebersicht(db, mandant_id=mandant_id, heute=date(2026, 6, 20))
    b = d["bereiche"]
    assert b["buchungen"] == d["kennzahlen"]["buchungen_jahr"] == 3
    assert b["anlagen"] == d["kennzahlen"]["anlagen_anzahl"]
    assert b["erechnungen_offen"] == d["kennzahlen"]["erechnungen_offen"]
    # 4980, 1200 und das Vorsteuerkonto aus dem Steuerschlüssel.
    assert b["konten_bebucht"] == 3

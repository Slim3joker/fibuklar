"""Tests der unentgeltlichen Wertabgaben (S6.11).

Schwerpunkte, an denen die Sache still falsch wuerde:

- **Der Durchstich in die Anlage EÜR.** Das ist der eigentliche Zweck der
  Maske: Ohne sie bleiben die Zeilen 20 und 21 leer, ohne dass jemand etwas
  bemerkt. Eine Kfz-Nutzung muss in Zeile 20 landen, eine Warenentnahme in
  Zeile 21 — und zwar mit dem **Nettobetrag**, nicht brutto.
- **Beide Eingabearten treffen dieselbe Bemessungsgrundlage.** Eingeben kann
  man brutto (Vorgabe) oder netto; in der Anlage EUeR steht in beiden Faellen
  der Nettowert (§ 10 Abs. 4 UStG). Wuerde die Eingabeart stillschweigend
  vertauscht, waeren Betriebseinnahme und Voranmeldung um den Steuerbetrag
  daneben — bei 19 % sind das 16 % des Werts.
- **Kein Rundungsbruch zwischen Aufschlag und Herausrechnen.** Der Dienst
  rechnet die Steuer auf den Nettobetrag auf, `steuerlogik` rechnet sie beim
  Buchen wieder heraus. Ein Cent Unterschied stuende auf dem Eigenbeleg anders
  als in der Buchung. Property-Test ueber den ganzen Betragsbereich.
- **Die Pflicht zum Eigenbeleg**: keine Buchung ohne archivierten Beleg.
- **Mehrfachbuchung ist erlaubt** — anders als bei den Abschlusspauschalen.
- **Die Maske verspricht dieselbe Formularzeile, die eur_mapping rechnet.**
  Das prueft der Lader; hier wird geprueft, dass die Pruefung greift.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.seed import lade_wertabgabe  # noqa: E402
from app.services import belege as beleg_dienst  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import eur as eur_dienst  # noqa: E402
from app.services import steuerlogik  # noqa: E402
from app.services import storno as storno_dienst  # noqa: E402
from app.services import wertabgabe as wa  # noqa: E402
from app.services.buchen import BuchungsFehler  # noqa: E402

CENT = Decimal("0.01")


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
    email = f"wertabgabe-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Wertabgabe-Test", None, 2025)
    db.commit()
    return benutzer_id, mandant_id


def _eur_betrag(db, mandant_id, jahr, zeile: str) -> Decimal:
    anlage = eur_dienst.berechnen(db, mandant_id=mandant_id, jahr=jahr)
    for z in anlage.zeilen:
        if z.zeile == zeile:
            return z.betrag
    return Decimal("0.00")


# ---------------------------------------------------------------------------
# Betragsermittlung
# ---------------------------------------------------------------------------
def test_umsatzsteuer_kommt_obendrauf(db, mandant):
    """1.000 € Entnahme zu 19 % sind 1.190 € brutto — nicht 1.000 € brutto.

    Der haeufigste denkbare Fehler waere, die Bemessungsgrundlage wie einen
    Rechnungsbetrag zu behandeln und die Steuer herauszurechnen. Dann waere die
    Betriebseinnahme 840,34 € statt 1.000 €.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("1000.00"), eingabeart="NETTO",
        beschreibung="Warenentnahme für den Eigenbedarf",
    )
    assert ergebnis["bemessungsgrundlage"] == "1000.00"
    assert ergebnis["umsatzsteuer"] == "190.00"
    assert ergebnis["betrag"] == "1190.00"


def test_ermaessigter_satz(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_7", datum=date(2025, 3, 15),
        betrag=Decimal("100.00"), eingabeart="NETTO", beschreibung="Lebensmittel",
    )
    assert ergebnis["umsatzsteuer"] == "7.00"
    assert ergebnis["betrag"] == "107.00"


def test_ohne_umsatzsteuer(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_OHNE_UST", datum=date(2025, 3, 15),
        betrag=Decimal("250.00"), eingabeart="NETTO",
        beschreibung="Kein Vorsteuerabzug beim Einkauf",
    )
    assert ergebnis["umsatzsteuer"] == "0.00"
    assert ergebnis["betrag"] == "250.00"


def test_null_und_negativ_werden_abgewiesen(db, mandant):
    benutzer_id, mandant_id = mandant
    for wert in (Decimal("0.00"), Decimal("-10.00")):
        with pytest.raises(BuchungsFehler):
            wa.buchen_wertabgabe(
                db, mandant_id=mandant_id, benutzer_id=benutzer_id,
                art="WARENENTNAHME_19", datum=date(2025, 3, 15),
                betrag=wert, eingabeart="NETTO",
            )


def test_verrutschte_kommastelle_wird_abgefangen(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(BuchungsFehler, match="Kommastelle"):
        wa.buchen_wertabgabe(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="WARENENTNAHME_19", datum=date(2025, 3, 15),
            betrag=Decimal("2000000.00"), eingabeart="NETTO",
        )


def test_dritte_nachkommastelle_wird_abgewiesen(db, mandant):
    """Stillschweigend zu runden waere schlimmer als abzulehnen."""
    benutzer_id, mandant_id = mandant
    with pytest.raises(BuchungsFehler, match="Nachkommastellen"):
        wa.buchen_wertabgabe(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="WARENENTNAHME_19", datum=date(2025, 3, 15),
            betrag=Decimal("100.005"), eingabeart="NETTO",
        )


def test_brutto_wird_herausgerechnet(db, mandant):
    """1.190 € brutto sind 1.000 € Bemessungsgrundlage und 190 € Steuer."""
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("1190.00"), eingabeart="BRUTTO", beschreibung="x",
    )
    assert ergebnis["bemessungsgrundlage"] == "1000.00"
    assert ergebnis["umsatzsteuer"] == "190.00"
    assert ergebnis["betrag"] == "1190.00"
    assert ergebnis["eingegeben"] == "1190.00"


def test_brutto_ist_die_vorgabe(db, mandant):
    """Ohne Angabe wird brutto gelesen — wie in der Buchungsmaske.

    Waere die Vorgabe netto, buchte jeder Aufrufer, der die Eingabeart nicht
    kennt, eine um den Steuerbetrag zu hohe Betriebseinnahme.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("119.00"), beschreibung="x",
    )
    assert ergebnis["eingabeart"] == "BRUTTO"
    assert ergebnis["bemessungsgrundlage"] == "100.00"


def test_beide_eingabearten_treffen_sich(db, mandant):
    """Netto 1.000 und brutto 1.190 muessen dieselbe Buchung ergeben.

    Das ist die Aussage, auf die sich der Umschalter in der Maske stuetzt: Er
    darf die Bedienung erleichtern und nicht das Ergebnis veraendern.
    """
    benutzer_id, mandant_id = mandant
    netto = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("1000.00"), eingabeart="NETTO", beschreibung="x",
    )
    brutto = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("1190.00"), eingabeart="BRUTTO", beschreibung="x",
    )
    for feld in ("bemessungsgrundlage", "umsatzsteuer", "betrag"):
        assert netto[feld] == brutto[feld], feld


def test_ohne_umsatzsteuer_ist_die_eingabeart_gegenstandslos(db, mandant):
    """Ohne Steuer sind netto und brutto dasselbe — beide Wege gleich."""
    benutzer_id, mandant_id = mandant
    werte = []
    for art in ("BRUTTO", "NETTO"):
        e = wa.buchen_wertabgabe(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="WARENENTNAHME_OHNE_UST", datum=date(2025, 3, 15),
            betrag=Decimal("250.00"), eingabeart=art, beschreibung="x",
        )
        werte.append((e["bemessungsgrundlage"], e["umsatzsteuer"], e["betrag"]))
    assert werte[0] == werte[1] == ("250.00", "0.00", "250.00")


def test_unbekannte_eingabeart_wird_abgewiesen(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(BuchungsFehler, match="Eingabeart"):
        wa.buchen_wertabgabe(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="WARENENTNAHME_19", datum=date(2025, 3, 15),
            betrag=Decimal("100.00"), eingabeart="IRGENDWAS",
        )


# ---------------------------------------------------------------------------
# Rundung — der Property-Test
# ---------------------------------------------------------------------------
@given(
    cent=st.integers(min_value=1, max_value=100_000_000),
    satz=st.sampled_from([Decimal("7.00"), Decimal("19.00")]),
)
@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_aufschlagen_und_herausrechnen_stimmen_ueberein(cent, satz):
    """Aufschlag und Herausrechnen duerfen nie auseinandergehen.

    Der Dienst rechnet die Steuer auf den Nettobetrag auf; `steuerlogik` rechnet
    sie beim Buchen wieder aus dem Bruttobetrag heraus. Ergaeben die beiden Wege
    verschiedene Steuerbetraege, stuende auf dem Eigenbeleg ein anderer
    Nettobetrag als in der Buchung — ein stiller Cent in der Voranmeldung.

    `_betrag_ermitteln` prueft das und bricht sonst ab. Dieser Test behauptet
    die staerkere Aussage: Der Abbruch tritt im ganzen zulaessigen
    Betragsbereich nicht ein.
    """
    netto = (Decimal(cent) / 100).quantize(CENT)
    schluessel = steuerlogik.Steuerschluessel(
        schluessel="3", bezeichnung="Test", art="UST", steuersatz=satz,
        konto_steuer="1776", konto_gegen=None, vorsteuerabzug=True, verifiziert=True,
    )
    bmg, steuer, brutto = wa._betrag_ermitteln(schluessel, netto, "NETTO")
    assert bmg == netto

    assert steuer == (netto * satz / Decimal(100)).quantize(CENT, rounding=ROUND_HALF_UP)
    assert brutto == netto + steuer
    # Der Rueckweg, den steuerlogik beim Buchen geht.
    assert steuerlogik.steuer_aus_brutto(brutto, satz) == steuer
    assert brutto - steuerlogik.steuer_aus_brutto(brutto, satz) == netto


@given(
    cent=st.integers(min_value=2, max_value=100_000_000),
    satz=st.sampled_from([Decimal("7.00"), Decimal("19.00")]),
)
@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_bruttoweg_geht_immer_auf(cent, satz):
    """Auf dem Bruttoweg muss Bemessungsgrundlage + Steuer den Betrag ergeben.

    Anders als beim Nettoweg kann hier nichts auseinanderlaufen — es rechnet
    dieselbe Funktion, die `steuerlogik` beim Buchen benutzt. Genau das
    behauptet dieser Test, damit die Aussage nicht nur im Kommentar steht.
    """
    brutto = (Decimal(cent) / 100).quantize(CENT)
    schluessel = steuerlogik.Steuerschluessel(
        schluessel="3", bezeichnung="Test", art="UST", steuersatz=satz,
        konto_steuer="1776", konto_gegen=None, vorsteuerabzug=True, verifiziert=True,
    )
    bmg, steuer, gebucht = wa._betrag_ermitteln(schluessel, brutto, "BRUTTO")
    assert gebucht == brutto
    assert bmg + steuer == brutto
    assert steuer == steuerlogik.steuer_aus_brutto(brutto, satz)
    assert bmg > 0


# ---------------------------------------------------------------------------
# Der Durchstich in die Anlage EÜR — der eigentliche Zweck der Maske
# ---------------------------------------------------------------------------
def test_kfz_nutzung_landet_in_zeile_20(db, mandant):
    benutzer_id, mandant_id = mandant
    vorher = _eur_betrag(db, mandant_id, 2025, "20")
    wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="KFZ_NUTZUNG_19", datum=date(2025, 6, 30),
        betrag=Decimal("400.00"), eingabeart="NETTO",
        beschreibung="1-%-Regelung, Bruttolistenpreis 40.000 €",
    )
    db.commit()
    # Netto, nicht brutto: In der Anlage EÜR steht die Entnahme ohne die
    # Umsatzsteuer — die laeuft ueber die Umsatzsteuerzeilen.
    assert _eur_betrag(db, mandant_id, 2025, "20") - vorher == Decimal("400.00")


def test_warenentnahme_landet_in_zeile_21(db, mandant):
    benutzer_id, mandant_id = mandant
    vorher_21 = _eur_betrag(db, mandant_id, 2025, "21")
    vorher_20 = _eur_betrag(db, mandant_id, 2025, "20")
    wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 6, 30),
        betrag=Decimal("300.00"), eingabeart="NETTO", beschreibung="Eigenbedarf",
    )
    db.commit()
    assert _eur_betrag(db, mandant_id, 2025, "21") - vorher_21 == Decimal("300.00")
    # Und eben NICHT in der Kfz-Zeile.
    assert _eur_betrag(db, mandant_id, 2025, "20") == vorher_20


def test_versprochene_zeile_ist_die_gerechnete(db, mandant):
    """Was die Maske ankündigt, muss die EÜR auch tun — für jede Art.

    Das ist der Regressionsschutz gegen das Muster, das die Erhebung vom
    20.09.2026 bei den gekürzten Bewirtungsbeträgen gefunden hat: gerechnet
    wird das eine, zugeordnet das andere.
    """
    benutzer_id, mandant_id = mandant
    for a in wa.arten(db, date(2025, 12, 31)):
        vorher = _eur_betrag(db, mandant_id, 2025, a["eur_zeile"])
        wa.buchen_wertabgabe(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art=a["art"], datum=date(2025, 5, 5),
            betrag=Decimal("100.00"), eingabeart="NETTO", beschreibung="Prüflauf",
        )
        db.commit()
        nachher = _eur_betrag(db, mandant_id, 2025, a["eur_zeile"])
        assert nachher - vorher == Decimal("100.00"), (
            f"{a['art']} verspricht Zeile {a['eur_zeile']}, landet dort aber nicht."
        )


# ---------------------------------------------------------------------------
# Buchungssatz und Umsatzsteuer
# ---------------------------------------------------------------------------
def test_buchungssatz_privat_an_erloes_mit_steuer_am_erloeskonto(db, mandant):
    """Die Steuer muss am Erlöskonto entstehen, nicht am Privatkonto.

    Läge der Steuerschlüssel auf der Privatseite, tauchte die Entnahme in der
    Umsatzsteuer-Voranmeldung nicht auf.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("1000.00"), eingabeart="NETTO", beschreibung="x",
    )
    db.commit()
    positionen = db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag, steuerschluessel, steuerbetrag"
            "  FROM buchungsposition WHERE buchung_id = :b ORDER BY position_nr"
        ),
        {"b": UUID(ergebnis["buchung_id"])},
    ).all()
    nach_konto = {p[0]: p for p in positionen}

    # Soll: das Privatkonto, brutto.
    assert nach_konto["1880"][1] == "S"
    assert Decimal(nach_konto["1880"][2]) == Decimal("1190.00")
    # Haben: das Erlöskonto, netto — und dort hängt der Steuerschlüssel.
    assert nach_konto["8910"][1] == "H"
    assert Decimal(nach_konto["8910"][2]) == Decimal("1000.00")
    assert nach_konto["8910"][3] == "3"
    # Haben: das Umsatzsteuerkonto.
    assert Decimal(nach_konto["1776"][2]) == Decimal("190.00")
    assert nach_konto["1776"][1] == "H"


# ---------------------------------------------------------------------------
# Eigenbeleg
# ---------------------------------------------------------------------------
def test_eigenbeleg_wird_erzeugt_und_ist_pdf(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="KFZ_NUTZUNG_19", datum=date(2025, 1, 31),
        betrag=Decimal("400.00"), eingabeart="NETTO", beschreibung="1-%-Regelung",
    )
    db.commit()
    beleg_id = UUID(ergebnis["eigenbeleg_id"])
    assert db.execute(
        text("SELECT typ FROM beleg WHERE id = :id"), {"id": beleg_id}
    ).scalar() == "EIGENBELEG"
    # Die Buchung referenziert genau diesen Beleg.
    assert db.execute(
        text("SELECT beleg_id FROM buchung WHERE id = :b"),
        {"b": UUID(ergebnis["buchung_id"])},
    ).scalar() == beleg_id
    inhalt, mime, _ = beleg_dienst.abrufen(db, mandant_id, beleg_id)
    assert mime == "application/pdf"
    assert inhalt.startswith(b"%PDF-")


def test_fehlende_ermittlung_wird_gewarnt_aber_nicht_verweigert(db, mandant):
    """§ 162 AO: eine Schätzung ohne Grundlage ist in der Prüfung wertlos.

    Verweigern waere trotzdem falsch — dann truege der Nutzer irgendetwas ein.
    Also buchen und deutlich warnen.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("50.00"), eingabeart="NETTO", beschreibung=None,
    )
    assert any("162 AO" in w for w in ergebnis["warnungen"])


def test_unverifizierte_art_warnt(db, mandant):
    """Solange der Seed unverifiziert ist, muss die Warnung erscheinen."""
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("50.00"), eingabeart="NETTO", beschreibung="x",
    )
    assert ergebnis["verifiziert"] is False
    assert any("nicht gegen DATEV" in w for w in ergebnis["warnungen"])


# ---------------------------------------------------------------------------
# Personenbezug
# ---------------------------------------------------------------------------
def test_beschreibung_liegt_nicht_im_klartext(db, mandant):
    """Regel 5 aus CLAUDE.md: Freitext neben einem Betrag zieht Namen an."""
    benutzer_id, mandant_id = mandant
    geheim = f"Fahrt zu Herrn {sec.secrets.token_hex(4)}"
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="KFZ_NUTZUNG_19", datum=date(2025, 2, 28),
        betrag=Decimal("120.00"), eingabeart="NETTO", beschreibung=geheim,
    )
    db.commit()
    roh = db.execute(
        text("SELECT beschreibung FROM wertabgabe WHERE buchung_id = :b"),
        {"b": UUID(ergebnis["buchung_id"])},
    ).scalar()
    assert geheim.encode("utf-8") not in bytes(roh)
    # Der Buchungstext darf sie auch nicht im Klartext danebenlegen.
    text_der_buchung = db.execute(
        text("SELECT buchungstext FROM buchung WHERE id = :b"),
        {"b": UUID(ergebnis["buchung_id"])},
    ).scalar()
    assert geheim not in text_der_buchung
    # Über den Dienst kommt sie lesbar zurück.
    gebucht = wa.stand(db, mandant_id, 2025)["gebucht"]
    assert any(g["beschreibung"] == geheim for g in gebucht)


# ---------------------------------------------------------------------------
# Mehrfachbuchung, Storno, Übersicht
# ---------------------------------------------------------------------------
def test_mehrfachbuchung_ist_erlaubt(db, mandant):
    """Monatliche Kfz-Nutzung ist der Normalfall — keine Doppelungssperre."""
    benutzer_id, mandant_id = mandant
    for monat in (1, 2, 3):
        wa.buchen_wertabgabe(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="KFZ_NUTZUNG_19", datum=date(2025, monat, 28),
            betrag=Decimal("400.00"), eingabeart="NETTO", beschreibung="1-%-Regelung",
        )
    db.commit()
    stand = wa.stand(db, mandant_id, 2025)
    assert len(stand["gebucht"]) == 3
    je_zeile = {z["eur_zeile"]: z["summe"] for z in stand["je_eur_zeile"]}
    assert je_zeile["20"] == "1200.00"


def test_storno_nimmt_die_wertabgabe_aus_der_eur(db, mandant):
    benutzer_id, mandant_id = mandant
    vorher = _eur_betrag(db, mandant_id, 2025, "21")
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 4, 1),
        betrag=Decimal("500.00"), eingabeart="NETTO", beschreibung="Irrtum",
    )
    db.commit()
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=UUID(ergebnis["buchung_id"]), grund="Falscher Wert",
    )
    db.commit()
    assert _eur_betrag(db, mandant_id, 2025, "21") == vorher
    # Und aus der Übersicht ist sie ebenfalls verschwunden — abgeleitet, nicht
    # als Flag gespeichert.
    assert all(
        g["buchung_id"] != ergebnis["buchung_id"]
        for g in wa.stand(db, mandant_id, 2025)["gebucht"]
    )


def test_unbekannte_art_wird_abgewiesen(db, mandant):
    benutzer_id, mandant_id = mandant
    with pytest.raises(BuchungsFehler, match="keine Entnahmeart"):
        wa.buchen_wertabgabe(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            art="GIBT_ES_NICHT", datum=date(2025, 3, 15),
            betrag=Decimal("100.00"), eingabeart="NETTO",
        )


# ---------------------------------------------------------------------------
# Der Seed und seine Prüfungen
# ---------------------------------------------------------------------------
def test_seed_deckt_beide_formularzeilen_ab():
    """Zeile 20 UND 21 müssen bedient sein — sonst bleibt eine still leer."""
    arten = lade_wertabgabe.arten_lesen()
    zeilen = {a["eur_zeile"] for a in arten}
    assert {"20", "21"} <= zeilen


def test_seed_arten_sind_eindeutig():
    arten = lade_wertabgabe.arten_lesen()
    namen = [a["art"] for a in arten]
    assert len(namen) == len(set(namen))


def test_lader_faengt_widerspruch_zur_eur_zuordnung(db):
    """Die Lückenprüfung muss greifen, nicht nur existieren.

    Hier wird eine Art mit einer falschen Formularzeile untergeschoben. Der
    Lader muss das melden — sonst wäre die Prüfung Dekoration.
    """
    falsch = [
        {
            "art": "TEST_FALSCHE_ZEILE",
            # 8910 gehört laut eur_mapping in Zeile 21, nicht 20.
            "ertragskonto": "8910",
            "privatkonto": "1880",
            "steuerschluessel": "3",
            "eur_zeile": "20",
            "gueltig_ab": "2020-01-01",
            "gueltig_bis": None,
        }
    ]
    verbindung = db.connection().connection
    with verbindung.cursor() as cur:
        with pytest.raises(SystemExit, match="verspricht Zeile 20"):
            lade_wertabgabe._formularzeilen_pruefen(cur, falsch)


def test_lader_faengt_nicht_zugeordnetes_konto(db):
    """Ein Erlöskonto ohne EÜR-Zuordnung fiele im Formular unter den Tisch."""
    ohne_zuordnung = [
        {
            "art": "TEST_OHNE_ZUORDNUNG",
            # 8960 liegt bewusst ausserhalb des Entnahmebereichs (siehe die
            # Erlaeuterung zu Zeile 21 in eur_2025.csv).
            "ertragskonto": "8960",
            "privatkonto": "1880",
            "steuerschluessel": "3",
            "eur_zeile": "21",
            "gueltig_ab": "2020-01-01",
            "gueltig_bis": None,
        }
    ]
    verbindung = db.connection().connection
    with verbindung.cursor() as cur:
        with pytest.raises(SystemExit, match="keiner Zeile der Anlage EÜR"):
            lade_wertabgabe._formularzeilen_pruefen(cur, ohne_zuordnung)


def test_lader_faengt_vorsteuerschluessel(db):
    """Ein Vorsteuerschlüssel brächte die Entnahme in der UStVA auf die
    falsche Seite."""
    falsch = [
        {
            "art": "TEST_VORSTEUER",
            "ertragskonto": "8910",
            "privatkonto": "1880",
            "steuerschluessel": "9",  # abziehbare Vorsteuer 19 %
            "eur_zeile": "21",
            "gueltig_ab": "2020-01-01",
            "gueltig_bis": None,
        }
    ]
    verbindung = db.connection().connection
    with verbindung.cursor() as cur:
        with pytest.raises(SystemExit, match="ist ein Umsatz"):
            lade_wertabgabe._steuerschluessel_pruefen(cur, falsch)


# ---------------------------------------------------------------------------
# Unveränderbarkeit
# ---------------------------------------------------------------------------
def test_protokoll_ist_unveraenderbar(db, mandant):
    benutzer_id, mandant_id = mandant
    ergebnis = wa.buchen_wertabgabe(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        art="WARENENTNAHME_19", datum=date(2025, 3, 15),
        betrag=Decimal("100.00"), eingabeart="NETTO", beschreibung="x",
    )
    db.commit()
    from sqlalchemy.exc import DatabaseError

    for anweisung in (
        "UPDATE wertabgabe SET betrag = 1 WHERE buchung_id = :b",
        "DELETE FROM wertabgabe WHERE buchung_id = :b",
    ):
        with pytest.raises(DatabaseError):
            db.execute(text(anweisung), {"b": UUID(ergebnis["buchung_id"])})
        db.rollback()

"""Reverse Charge und die übrigen UStVA-Kennziffern (S6.2, S6.5).

Warum das ein eigener Testlauf ist und nicht drei Fälle in `test_ustva.py`:
§ 13b UStG ist für die Zielgruppe kein Randfall. Jede Rechnung von Google,
Meta, AWS, Adobe oder Figma ist einer — und bis hierher konnte die App sie
überhaupt nicht buchen, weil kein einziger Schlüssel dieser Art geladen war.

Die Fälle, an denen es still falsch würde:

- **Die Steuer fehlt in der Zahllast.** Die Summenbildung kannte nur UST und
  VST. Eine § 13b-Steuer lief in keine der beiden — die Voranmeldung wies zu
  wenig aus, und zwar ohne jeden Hinweis.
- **Kennziffer 67 ließ sich gar nicht hinterlegen.** Ein § 13b-Beleg füllt
  drei Kennziffern, die Tabelle kannte zwei.
- **Ein steuerfreier Ausgangsumsatz zählte negativ.** Das Vorzeichen kam aus
  der Steuerart; alles außer Umsatzsteuer galt als Eingangsseite. Kz 41 und
  Kz 21 stehen aber im Haben.
- **Der Kleinunternehmer.** § 19 UStG befreit von der Steuer auf die eigenen
  Umsätze, nicht von der Steuerschuldnerschaft als Leistungsempfänger. Die
  Steuer muss gemeldet werden, der Vorsteuerabzug daraus nicht bestehen.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.seed import lade_steuerschluessel as lader  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import ustva as dienst  # noqa: E402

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
    email = f"rc-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Reverse-Charge-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _kleinunternehmer(db, mandant_id, ja: bool = True) -> None:
    # Direkt in die Statustabelle, wie test_ustva.py es auch tut: Der Weg über
    # den Dienst legt einen neuen Zeitraum an und lenkt vom Prüfgegenstand ab.
    db.execute(
        text("UPDATE mandant_ust_status SET kleinunternehmer = :j WHERE mandant_id = :m"),
        {"j": ja, "m": mandant_id},
    )
    db.commit()


def _zeilen(ergebnis) -> dict[str, Decimal]:
    return {z["kennziffer"]: Decimal(z["betrag"]) for z in ergebnis["zeilen"]}


def _google_ads(db, benutzer_id, mandant_id, netto="1000.00", schluessel="FK-RC-EU-19"):
    """Die Standardrechnung der Zielgruppe: EU-Dienstleister, § 13b Abs. 1."""
    return buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4600", haben_konto="1200", brutto=Decimal(netto),
        steuerschluessel=schluessel, datum=date(2026, 3, 10),
        buchungstext="Onlinewerbung",
    )


# ---------------------------------------------------------------------------
# Die Schlüssel sind überhaupt da
# ---------------------------------------------------------------------------
def test_schluessel_sind_geladen_und_ungeprueft(db):
    zeilen = db.execute(
        text(
            "SELECT schluessel, verifiziert FROM steuerschluessel"
            " WHERE art IN ('REVERSE_CHARGE','IG_ERWERB')"
        )
    ).all()
    schluessel = {z[0] for z in zeilen}
    assert {"FK-RC-EU-19", "FK-RC-AUSL-19", "FK-IGE-19"} <= schluessel
    # Ausnahmslos ungeprüft, bis sie in der Kanzlei gegen DATEV standen.
    assert all(z[1] is False for z in zeilen)


# ---------------------------------------------------------------------------
# Der Buchungssatz
# ---------------------------------------------------------------------------
def test_buchungssatz_der_eu_leistung(db, mandant):
    """1.000 € netto: Aufwand 1.000, geschuldete Steuer 190, Vorsteuer 190.

    Der Rechnungsbetrag ist hier der NETTObetrag — der Leistende weist keine
    Steuer aus (§ 13b UStG). Die Steuer entsteht zusätzlich.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = _google_ads(db, benutzer_id, mandant_id)
    db.commit()
    positionen = db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
            " WHERE buchung_id = :b ORDER BY position_nr"
        ),
        {"b": ergebnis.buchung_id},
    ).all()
    nach_konto = {(p[0], p[1]): Decimal(p[2]) for p in positionen}

    assert nach_konto[("4600", "S")] == Decimal("1000.00")
    assert nach_konto[("1200", "H")] == Decimal("1000.00")
    # Vorsteuer nach § 13b im Soll, geschuldete Steuer im Haben — sie heben
    # sich auf, der Vorgang kostet kein Geld.
    assert nach_konto[("1577", "S")] == Decimal("190.00")
    assert nach_konto[("1787", "H")] == Decimal("190.00")


def test_ausgangsseite_braucht_kein_gegenkonto(db, mandant):
    """Beim Leistenden entsteht keine Steuer — also auch kein Gegenkonto.

    Vor dieser Änderung verlangte `steuerlogik` das Gegenkonto unabhängig vom
    Steuersatz. Der Ausgangsfall des § 13b ließ sich deshalb nicht buchen.
    """
    benutzer_id, mandant_id = mandant
    ergebnis = buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="1200", haben_konto="8337", brutto=Decimal("5000.00"),
        steuerschluessel="FK-AUS-13B", datum=date(2026, 3, 12),
        buchungstext="Leistung an EU-Unternehmer",
    )
    db.commit()
    assert ergebnis.buchung_id is not None


# ---------------------------------------------------------------------------
# Die Kennziffern
# ---------------------------------------------------------------------------
def test_eu_leistung_fuellt_drei_kennziffern(db, mandant):
    benutzer_id, mandant_id = mandant
    _google_ads(db, benutzer_id, mandant_id)
    db.commit()
    ergebnis = dienst.berechnen(db, mandant_id, 2026, monat=3)
    zeilen = _zeilen(ergebnis)
    assert zeilen["46"] == Decimal("1000.00")   # Bemessungsgrundlage
    assert zeilen["47"] == Decimal("190.00")    # geschuldete Steuer
    assert zeilen["67"] == Decimal("190.00")    # Vorsteuer daraus


def test_drittland_leistung_fuellt_84_85(db, mandant):
    """§ 13b Abs. 2 Nr. 1 gehört in 84/85, nicht in 46/47."""
    benutzer_id, mandant_id = mandant
    _google_ads(db, benutzer_id, mandant_id, schluessel="FK-RC-AUSL-19")
    db.commit()
    zeilen = _zeilen(dienst.berechnen(db, mandant_id, 2026, monat=3))
    assert zeilen["84"] == Decimal("1000.00")
    assert zeilen["85"] == Decimal("190.00")
    assert "46" not in zeilen and "47" not in zeilen


def test_ig_erwerb_hat_keine_steuer_kennziffer(db, mandant):
    """Kz 89 nimmt die Bemessungsgrundlage, Kz 61 die Vorsteuer.

    Eine eigene Kennziffer für den Steuerbetrag gibt es hier nicht — der
    Vordruck rechnet ihn selbst.
    """
    benutzer_id, mandant_id = mandant
    buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4980", haben_konto="1200", brutto=Decimal("500.00"),
        steuerschluessel="FK-IGE-19", datum=date(2026, 3, 8),
        buchungstext="Wareneinkauf EU",
    )
    db.commit()
    zeilen = _zeilen(dienst.berechnen(db, mandant_id, 2026, monat=3))
    assert zeilen["89"] == Decimal("500.00")
    assert zeilen["61"] == Decimal("95.00")


def test_ausgangsumsatz_zaehlt_positiv(db, mandant):
    """Der Regressionsschutz für das Vorzeichen.

    Kz 60, 41 und 21 speisen sich aus Erlösen — die stehen im Haben. Mit der
    alten Ableitung aus der Steuerart wären sie mit MINUS im Formular
    gelandet.
    """
    benutzer_id, mandant_id = mandant
    for schluessel, konto in (
        ("FK-AUS-13B", "8337"),
        ("FK-EU-SL", "8336"),
        ("FK-IG-LIEF", "8125"),
    ):
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            soll_konto="1200", haben_konto=konto, brutto=Decimal("1000.00"),
            steuerschluessel=schluessel, datum=date(2026, 3, 14),
            buchungstext="Ausgangsumsatz",
        )
    db.commit()
    zeilen = _zeilen(dienst.berechnen(db, mandant_id, 2026, monat=3))
    for kz in ("60", "21", "41"):
        assert zeilen[kz] == Decimal("1000.00"), f"Kz {kz}: {zeilen.get(kz)}"


# ---------------------------------------------------------------------------
# Die Zahllast
# ---------------------------------------------------------------------------
def test_reverse_charge_mit_abzug_ist_zahllastneutral(db, mandant):
    """Geschuldete Steuer und Vorsteuer heben sich auf — aber beide zählen.

    Vorher lief die § 13b-Steuer in KEINE der beiden Summen. Die Zahllast war
    dadurch zufällig richtig (null gegen null), die ausgewiesene Umsatz- und
    Vorsteuer aber jeweils zu niedrig — und beim Kleinunternehmer, wo sich
    nichts aufhebt, war auch die Zahllast falsch.
    """
    benutzer_id, mandant_id = mandant
    _google_ads(db, benutzer_id, mandant_id)
    db.commit()
    summen = dienst.berechnen(db, mandant_id, 2026, monat=3)["summen"]
    assert summen["umsatzsteuer"] == "190.00"
    assert summen["vorsteuer"] == "190.00"
    assert summen["zahllast"] == "0.00"
    assert summen["zahllast_kennziffer"] == "83"


def test_kleinunternehmer_schuldet_und_zieht_nicht_ab(db, mandant):
    """Der Fall, den § 19 UStG gerade NICHT befreit.

    Die Steuer ist zu melden und zu zahlen; der Vorsteuerabzug besteht nicht.
    Die Zahllast ist deshalb echte 190 € — nicht null.
    """
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id)
    _google_ads(db, benutzer_id, mandant_id, schluessel="FK-RC-KU-19")
    db.commit()
    ergebnis = dienst.berechnen(db, mandant_id, 2026, monat=3)
    zeilen = _zeilen(ergebnis)
    assert zeilen["84"] == Decimal("1000.00")
    assert zeilen["85"] == Decimal("190.00")
    # Kein Vorsteuerabzug: Kz 67 darf nicht auftauchen.
    assert "67" not in zeilen
    assert ergebnis["summen"]["zahllast"] == "190.00"
    assert any("13b" in h for h in ergebnis["hinweise"])


def test_kleinunternehmer_mit_abzugsschluessel_wird_gesperrt(db, mandant):
    """Der zweite Riegel — für den Fall, dass der erste nicht greifen konnte.

    Seit `buchen.kleinunternehmer_beanstandung` weist der Buchungsweg einen
    Vorsteuerschlüssel ab, solange der Status zum Buchungsdatum hinterlegt ist.
    Hier wird er es NICHT: Die Buchung entsteht zuerst, der Status kommt
    danach. Das ist kein konstruierter Fall — der Status wird rückwirkend
    gesetzt, ein Mandant wechselt die Besteuerungsform, oder die Buchung stammt
    aus der Zeit vor dieser Prüfung.

    Die Buchung ist dann da und unveränderbar. Die Voranmeldung muss den
    Vorsteuerabzug trotzdem zurückhalten und den Betrag benennen.
    """
    benutzer_id, mandant_id = mandant
    _google_ads(db, benutzer_id, mandant_id)  # der Schlüssel MIT Vorsteuerabzug
    db.commit()
    _kleinunternehmer(db, mandant_id)  # erst danach
    ergebnis = dienst.berechnen(db, mandant_id, 2026, monat=3)
    zeilen = _zeilen(ergebnis)
    assert "67" not in zeilen
    assert zeilen["47"] == Decimal("190.00")
    assert ergebnis["summen"]["zahllast"] == "190.00"
    # Und der zurückgehaltene Betrag wird benannt, nicht verschwiegen.
    assert Decimal(ergebnis["nicht_abziehbare_vorsteuer"]) == Decimal("190.00")
    assert any(z["kennziffer"] == "67" for z in ergebnis["gesperrt"])


def test_kennziffern_tragen_ihren_vorbehalt(db, mandant):
    benutzer_id, mandant_id = mandant
    _google_ads(db, benutzer_id, mandant_id)
    db.commit()
    ergebnis = dienst.berechnen(db, mandant_id, 2026, monat=3)
    assert all(not z["verifiziert"] for z in ergebnis["zeilen"])
    assert any("amtlichen" in h for h in ergebnis["hinweise"])


# ---------------------------------------------------------------------------
# Rundung
# ---------------------------------------------------------------------------
@given(cent=st.integers(min_value=1, max_value=10_000_000))
@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_geschuldete_steuer_und_vorsteuer_sind_immer_gleich(cent):
    """Beide Seiten desselben § 13b-Vorgangs müssen betragsgleich sein.

    Gingen sie um einen Cent auseinander, entstünde aus einem zahllastneutralen
    Vorgang eine Zahllast — jeden Monat, bei jeder Auslandsrechnung.
    """
    from app.services import steuerlogik

    netto = (Decimal(cent) / 100).quantize(CENT)
    schluessel = steuerlogik.Steuerschluessel(
        schluessel="FK-RC-EU-19", bezeichnung="Test", art="REVERSE_CHARGE",
        steuersatz=Decimal("19.00"), konto_steuer="1577", konto_gegen="1787",
        vorsteuerabzug=True, verifiziert=False,
    )
    positionen = steuerlogik.positionen_aus_zeilen(
        [
            steuerlogik.Erfassungszeile("4600", "S", netto, schluessel),
            steuerlogik.Erfassungszeile("1200", "H", netto, None),
        ]
    )
    soll = sum(p.betrag for p in positionen if p.soll_haben == "S")
    haben = sum(p.betrag for p in positionen if p.soll_haben == "H")
    assert soll == haben, "Soll gleich Haben — sonst weist die Datenbank ab"

    vorsteuer = sum(p.betrag for p in positionen if p.konto_nr == "1577")
    geschuldet = sum(p.betrag for p in positionen if p.konto_nr == "1787")
    assert vorsteuer == geschuldet


# ---------------------------------------------------------------------------
# Der erste Riegel: der Buchungsweg selbst
# ---------------------------------------------------------------------------
def test_kleinunternehmer_kann_keine_vorsteuer_buchen(db, mandant):
    """§ 19 Abs. 1 S. 4 UStG — und die Buchung wäre unveränderbar falsch.

    Vorher fiel das erst in der Voranmeldung auf. Bis dahin stand der Betrag
    auf 1576, die Salden waren falsch und die BWA wies einen zu niedrigen
    Aufwand aus.
    """
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id)
    with pytest.raises(buch.BuchungsFehler, match="Steuerschlüssel 0"):
        buch.buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
            steuerschluessel="9", datum=date(2026, 3, 5), buchungstext="Aufwand",
        )
    db.rollback()


def test_abweisung_nennt_den_richtigen_schluessel(db, mandant):
    """Eine Abweisung ohne Weg nach vorn ist eine halbe Hilfe."""
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id)
    # _google_ads bucht eine EU-Leistung (FK-RC-EU-19). Seit a1b nennt die
    # Abweisung den KU-Schluessel derselben Vordruckzeile (Zeile 30, Kz 46/47);
    # frueher nannte sie FK-RC-KU-19 (Zeile 32) — fuer EU-Leistungen die falsche.
    with pytest.raises(buch.BuchungsFehler, match="FK-RC-KU-EU-19"):
        _google_ads(db, benutzer_id, mandant_id)
    db.rollback()


def test_kleinunternehmer_darf_den_eigenen_schluessel_buchen(db, mandant):
    """Die Sperre darf den richtigen Weg nicht mitversperren."""
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id)
    ergebnis = _google_ads(db, benutzer_id, mandant_id, schluessel="FK-RC-KU-19")
    db.commit()
    assert ergebnis.buchung_id is not None


def test_ohne_hinterlegten_status_wird_nicht_geraten(db, mandant):
    """Kein Status heißt: nicht eingreifen — dieselbe Linie wie in der UStVA."""
    benutzer_id, mandant_id = mandant
    db.execute(
        text("DELETE FROM mandant_ust_status WHERE mandant_id = :m"), {"m": mandant_id}
    )
    db.commit()
    ergebnis = _google_ads(db, benutzer_id, mandant_id)
    db.commit()
    assert ergebnis.buchung_id is not None


def test_regelbesteuerer_bleibt_unberuehrt(db, mandant):
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id, ja=False)
    ergebnis = _google_ads(db, benutzer_id, mandant_id)
    db.commit()
    assert ergebnis.buchung_id is not None


def test_vorschau_warnt_statt_abzuweisen(db, mandant):
    """Der Nutzer soll den Satz sehen und verstehen, bevor er abgewiesen wird."""
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id)
    vorschau = buch.vorschau(
        db, soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="9", datum=date(2026, 3, 5), mandant_id=mandant_id,
    )
    assert any("§ 19" in w for w in vorschau["warnungen"])
    # Ohne Mandant keine Warnung — die Vorschau kennt ihn dann nicht.
    ohne = buch.vorschau(
        db, soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"),
        steuerschluessel="9", datum=date(2026, 3, 5),
    )
    assert not any("§ 19" in w for w in ohne["warnungen"])


# ---------------------------------------------------------------------------
# Der Erklär-Hint — S6.4 nennt ihn den Vorzeigefall des Produkts
# ---------------------------------------------------------------------------
def test_jeder_neue_schluessel_hat_einen_hint(db):
    """Ein Schlüssel, den niemand versteht, hilft niemandem.

    § 13b ist der Fall, bei dem ein Freelancer am ehesten ratlos vor der
    Rechnung sitzt: Da steht keine Umsatzsteuer drauf, und trotzdem schuldet
    er welche. Genau dafür gibt es das Hint-System.
    """
    for schluessel in ("FK-RC-EU-19", "FK-RC-KU-19", "FK-IGE-19", "FK-AUS-13B", "FK-EU-SL"):
        _, hint = buch.hint_finden(
            db, steuerschluessel=schluessel, konto_nr=None, stichtag=date(2026, 3, 10)
        )
        # Nicht der pauschale Rückfall, sondern eine Regel zu genau diesem Fall.
        assert hint.paragraph and any(
            teil in hint.paragraph for teil in ("13b", "1a", "3a")
        ), f"{schluessel}: {hint.paragraph!r}"


def test_der_kleinunternehmer_hint_sagt_die_unangenehme_folge(db):
    """Die Voranmeldungspflicht ist der Punkt, den niemand erwartet."""
    _, hint = buch.hint_finden(
        db, steuerschluessel="FK-RC-KU-19", konto_nr=None, stichtag=date(2026, 3, 10)
    )
    assert "Voranmeldung" in hint.lang
    assert not hint.verifiziert


# ---------------------------------------------------------------------------
# Die Prüfungen des Laders
# ---------------------------------------------------------------------------
def test_lader_faengt_vorsteuer_kennziffer_ohne_bemessung():
    """Kz 61 ohne 89/93 wird vom Finanzamt maschinell beanstandet."""
    beanstandung = lader.pruefe_kennziffern(
        {
            "schluessel": "TEST",
            "art": "IG_ERWERB",
            "vorsteuerabzug": "true",
            "ustva_kz_bemessung": "",
            "ustva_kz_steuer": "",
            "ustva_kz_vorsteuer": "61",
            "ustva_richtung": "S",
        }
    )
    assert beanstandung and "beanstandet" in beanstandung


def test_lader_faengt_vorsteuer_kennziffer_ohne_abzugsrecht():
    """Eine Erstattung ohne Anspruch ist der teuerste Fehler dieser Tabelle."""
    beanstandung = lader.pruefe_kennziffern(
        {
            "schluessel": "TEST",
            "art": "REVERSE_CHARGE",
            "vorsteuerabzug": "false",
            "ustva_kz_bemessung": "84",
            "ustva_kz_steuer": "85",
            "ustva_kz_vorsteuer": "67",
            "ustva_richtung": "S",
        }
    )
    assert beanstandung and "ohne Anspruch" in beanstandung


def test_lader_laesst_gewoehnliche_vorsteuer_durch():
    """Kz 66 hat keine Bemessungsgrundlage — das ist kein Fehler.

    Die Regel „Steuer-Kennziffer braucht eine Bemessungsgrundlage" gilt nur
    dort, wo der Vordruck beide Felder kennt. Bei der gewöhnlichen Vorsteuer
    tut er das nicht.
    """
    assert lader.pruefe_kennziffern(
        {
            "schluessel": "9",
            "art": "VST",
            "vorsteuerabzug": "true",
            "ustva_kz_bemessung": "",
            "ustva_kz_steuer": "66",
            "ustva_kz_vorsteuer": "",
            "ustva_richtung": "S",
        }
    ) is None


def test_seed_deckt_die_kennziffern_der_spezifikation_ab():
    """S6.2 nennt den Mindestumfang namentlich. Er muss vollständig sein."""
    ordner = __import__("pathlib").Path(lader.__file__).parent
    zeilen = lader.csv_lesen(ordner / "steuerschluessel_verifiziert.csv")
    zeilen += [
        z
        for z in lader.csv_lesen(ordner / "steuerschluessel_offen.csv")
        if (z.get("schluessel") or "").strip()
    ]
    belegt = set()
    for z in zeilen:
        for feld in ("ustva_kz_bemessung", "ustva_kz_steuer", "ustva_kz_vorsteuer"):
            wert = (z.get(feld) or "").strip()
            if wert:
                belegt.add(wert)
    # Kz 83 (Zahllast) wird gerechnet, nicht gebucht — sie steht deshalb nicht
    # an einem Schlüssel, sondern in den Summen.
    verlangt = {"81", "86", "41", "21", "60", "89", "93", "61", "46", "47", "84", "85", "67", "66"}
    assert verlangt <= belegt, f"Es fehlen: {sorted(verlangt - belegt)}"


# ---------------------------------------------------------------------------
# Kleinunternehmer: EU (Zeile 30) und Drittland (Zeile 32) getrennt — Paket a1b
# ---------------------------------------------------------------------------
def test_kleinunternehmer_eu_leistung_bucht_in_zeile_30(db, mandant):
    """EU-Leistung eines Kleinunternehmer-Mandanten: Kz 46/47, nicht 84/85.

    Norm: § 13b Abs. 1 UStG; Vordruck USt 1 A 2026 Zeile 30. Ohne den
    eigenen Schluessel landete sie in Zeile 32 (Kz 84/85) — das ist die falsche Zeile.
    """
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id)
    _google_ads(db, benutzer_id, mandant_id, schluessel="FK-RC-KU-EU-19")
    db.commit()
    zeilen = _zeilen(dienst.berechnen(db, mandant_id, 2026, monat=3))
    assert zeilen["46"] == Decimal("1000.00")
    assert zeilen["47"] == Decimal("190.00")
    assert "84" not in zeilen or zeilen["84"] == Decimal("0.00")


@pytest.mark.parametrize(
    "abgewiesen, erwartet",
    [("FK-RC-EU-19", "FK-RC-KU-EU-19"), ("FK-RC-AUSL-19", "FK-RC-KU-19")],
)
def test_abweisung_nennt_den_ku_schluessel_derselben_zeile(db, mandant, abgewiesen, erwartet):
    """Mit zwei KU-Schluesseln je Satz darf der Hinweis nicht den falschen nennen."""
    benutzer_id, mandant_id = mandant
    _kleinunternehmer(db, mandant_id)
    with pytest.raises(buch.BuchungsFehler) as fehler:
        _google_ads(db, benutzer_id, mandant_id, schluessel=abgewiesen)
    db.rollback()
    assert f"Steuerschlüssel {erwartet} hinterlegt" in str(fehler.value)

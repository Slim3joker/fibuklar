"""Tests der Einkommensteuer-Aufstellung.

Zwei Dinge können hier still falsch werden. Erstens das Schema selbst: eine
vertauschte Zeile oder ein falsches Vorzeichen fällt beim Hinsehen nicht auf,
solange nur eine Zahl eingetragen ist. Deshalb steht das Schema aus R 2 Abs. 1
EStR hier noch einmal als Erwartung, abgeschrieben aus dem Amtlichen
Einkommensteuer-Handbuch. Zweitens die Naht zur Buchhaltung: Der Gewinn muss
derselbe sein, den die Anlage EÜR ausweist, und in der Einkunftsart stehen,
die gewählt wurde — nicht in einer geratenen.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import einkommensteuer as est  # noqa: E402
from app.services import eur  # noqa: E402

# R 2 Abs. 1 EStR, Zeilen 2 bis 17: Nummer, Vorzeichen, Vorschrift.
# Quelle: Amtliches Einkommensteuer-Handbuch 2025 (BMF), abgerufen 11.10.2026.
SCHEMA_R2 = [
    (2, "=", "§ 2 Abs. 3 EStG"),
    (3, "–", "§ 24a EStG"),
    (4, "–", "§ 24b EStG"),
    (5, "–", "§ 13 Abs. 3 EStG"),
    (6, "+", "§ 52 Abs. 2 Satz 3 EStG, § 8 Abs. 5 Satz 2 AIG"),
    (7, "=", "§ 2 Abs. 3 EStG"),
    (8, "–", "§ 10d EStG"),
    (9, "–", "§§ 10, 10a, 10b, 10c EStG"),
    (10, "–", "§§ 33 bis 33b EStG"),
    (
        11,
        "–",
        "§§ 10e bis 10i EStG, § 52 Abs. 21 Satz 6 EStG i. d. F. vom 16.4.1997, "
        "§ 7 FördG",
    ),
    (12, "+", "§ 10 Abs. 4b Satz 3 EStG"),
    (13, "+", "§ 15 Abs. 1 AStG"),
    (14, "=", "§ 2 Abs. 4 EStG"),
    (15, "–", "§§ 31, 32 Abs. 6 EStG"),
    (16, "–", "§ 46 Abs. 3 EStG, § 70 EStDV"),
    (17, "=", "§ 2 Abs. 5 EStG"),
]


def _zeile(e, schluessel):
    return next(z for z in e.zeilen if z.schluessel == schluessel)


def _rechne(gewinn="0.00", art="GEWERBE", **eingaben):
    return est.rechnen(
        jahr=2025,
        gewinn=Decimal(gewinn),
        gewinn_einkunftsart=art,
        eingaben={s: Decimal(b) for s, b in eingaben.items()},
    )


# ---------------------------------------------------------------------------
# Das Schema
# ---------------------------------------------------------------------------
def test_schema_entspricht_r2_abs_1_estr():
    assert [(z.nr, z.vorzeichen, z.fundstelle) for z in est.SCHEMA] == SCHEMA_R2


def test_sieben_einkunftsarten_in_der_reihenfolge_des_gesetzes():
    """§ 2 Abs. 1 Satz 1 Nr. 1 bis 7 EStG."""
    assert [(a.nr, a.fundstelle) for a in est.EINKUNFTSARTEN] == [
        (1, "§ 13 EStG"),
        (2, "§ 15 EStG"),
        (3, "§ 18 EStG"),
        (4, "§ 19 EStG"),
        (5, "§ 20 EStG"),
        (6, "§ 21 EStG"),
        (7, "§ 22 EStG"),
    ]
    # Gewinn ist nur bei den ersten drei die Einkunft (§ 2 Abs. 2 Satz 1 Nr. 1).
    assert est.GEWINNEINKUNFTSARTEN == ("LAND_FORST", "GEWERBE", "SELBSTAENDIG")


def test_aufstellung_traegt_alle_zeilen_in_schemareihenfolge():
    e = _rechne()
    assert [z.nr for z in e.zeilen] == [1, 2, 3, 4, 5, 6, 7] + list(range(2, 18))


# ---------------------------------------------------------------------------
# Die Rechnung
# ---------------------------------------------------------------------------
def test_vom_gewinn_zum_zu_versteuernden_einkommen():
    e = _rechne(
        "40000.00",
        "SELBSTAENDIG",
        NICHTSELBSTAENDIG="12000.00",
        VERMIETUNG="-3000.00",
        ENTLASTUNGSBETRAG_ALLEINERZIEHENDE="4260.00",
        HINZURECHNUNGSBETRAG="100.00",
        VERLUSTABZUG="1000.00",
        SONDERAUSGABEN="6500.00",
        AUSSERGEWOEHNLICHE_BELASTUNGEN="800.00",
        ERSTATTUNGSUEBERHAENGE="50.00",
        FREIBETRAEGE_FUER_KINDER="9600.00",
    )
    # 40.000 + 12.000 − 3.000
    assert e.summe_der_einkuenfte == Decimal("49000.00")
    # − 4.260 + 100
    assert e.gesamtbetrag_der_einkuenfte == Decimal("44840.00")
    # − 1.000 − 6.500 − 800 + 50
    assert e.einkommen == Decimal("36590.00")
    # − 9.600
    assert e.zu_versteuerndes_einkommen == Decimal("26990.00")
    # Die Zwischensummen stehen auch in den Zeilen, nicht nur im Kopf.
    assert _zeile(e, "SUMME_DER_EINKUENFTE").betrag == Decimal("49000.00")
    assert _zeile(e, "ZU_VERSTEUERNDES_EINKOMMEN").betrag == Decimal("26990.00")


@pytest.mark.parametrize("art", ["GEWERBE", "SELBSTAENDIG", "LAND_FORST"])
def test_gewinn_steht_in_der_gewaehlten_einkunftsart(art):
    e = _rechne("1234.56", art)
    z = _zeile(e, art)
    assert z.betrag == Decimal("1234.56")
    assert z.aus_buchhaltung is True
    assert z.eingabe is False
    andere = [
        x for x in e.zeilen if x.art == "EINKUNFTSART" and x.schluessel != art
    ]
    assert all(x.betrag == 0 and x.eingabe and not x.aus_buchhaltung for x in andere)


def test_ohne_eingaben_ist_das_zve_der_gewinn():
    e = _rechne("25000.00")
    assert e.zu_versteuerndes_einkommen == Decimal("25000.00")


def test_zeile_13_entfaellt_und_nimmt_keinen_betrag():
    """Amtliche Fußnote zu R 2 Abs. 1 EStR: keine Hinzurechnung ab VZ 2013."""
    e = _rechne("1000.00")
    z = _zeile(e, "ZUZURECHNENDES_EINKOMMEN_ASTG")
    assert z.art == "ENTFAELLT" and z.eingabe is False and z.betrag == 0
    with pytest.raises(est.EinkommensteuerFehler):
        _rechne("1000.00", ZUZURECHNENDES_EINKOMMEN_ASTG="5.00")


def test_verlust_wird_ausgewiesen_und_benannt():
    e = _rechne("-5000.00", SONDERAUSGABEN="2000.00")
    assert e.summe_der_einkuenfte == Decimal("-5000.00")
    assert e.zu_versteuerndes_einkommen == Decimal("-7000.00")
    assert e.hinweise[0].startswith("Negative Zwischensumme")
    assert "§ 10d EStG" in e.hinweise[0]


# ---------------------------------------------------------------------------
# Eingaben, mit denen nicht gerechnet wird
# ---------------------------------------------------------------------------
def test_gewinn_gehoert_nur_in_eine_gewinneinkunftsart():
    for art in ("NICHTSELBSTAENDIG", "KAPITAL", "VERMIETUNG", "SONSTIGE", "", "x"):
        with pytest.raises(est.EinkommensteuerFehler):
            _rechne("100.00", art)


def test_zeile_aus_der_buchhaltung_nimmt_keine_eingabe():
    with pytest.raises(est.EinkommensteuerFehler, match="Buchhaltung"):
        _rechne("100.00", "GEWERBE", GEWERBE="50.00")


def test_abzug_wird_ohne_vorzeichen_eingetragen():
    with pytest.raises(est.EinkommensteuerFehler, match="ohne Vorzeichen"):
        _rechne("100.00", SONDERAUSGABEN="-50.00")


def test_zwischensummen_und_unbekannte_zeilen_nehmen_keine_eingabe():
    for schluessel in ("EINKOMMEN", "ZU_VERSTEUERNDES_EINKOMMEN", "GIBT_ES_NICHT"):
        with pytest.raises(est.EinkommensteuerFehler):
            _rechne("100.00", **{schluessel: "1.00"})


def test_bruchteile_von_cent_werden_abgelehnt():
    with pytest.raises(est.EinkommensteuerFehler, match="Nachkommastellen"):
        _rechne("100.00", SONDERAUSGABEN="1.005")


def test_erlaeuterungen_nennen_keine_betraege():
    """Betragsgrenzen stehen nie im Code (CLAUDE.md, „nichts erfinden").

    Eine Erläuterung, die „bis 1.000 €" sagt, wäre genau so eine Konstante —
    nur schlechter zu finden. Zahlen dürfen hier nur in Paragrafenangaben und
    der Jahreszahl der Fußnote zu Zeile 13 stehen.
    """
    for z in list(est.SCHEMA) + list(est.EINKUNFTSARTEN):
        assert "€" not in z.erlaeuterung and "Euro" not in z.erlaeuterung
        assert "%" not in z.erlaeuterung and "Prozent" not in z.erlaeuterung


# ---------------------------------------------------------------------------
# Die Summe geht immer auf — ohne Datenbank, reine Rechnung
# ---------------------------------------------------------------------------
_cent = st.integers(min_value=0, max_value=50_000_000)
_cent_mit_vorzeichen = st.integers(min_value=-50_000_000, max_value=50_000_000)


@settings(max_examples=300, deadline=None)
@given(
    gewinn=_cent_mit_vorzeichen,
    art=st.sampled_from(est.GEWINNEINKUNFTSARTEN),
    einkuenfte=st.dictionaries(
        st.sampled_from([a.schluessel for a in est.EINKUNFTSARTEN]),
        _cent_mit_vorzeichen,
    ),
    posten=st.dictionaries(
        st.sampled_from([z.schluessel for z in est.SCHEMA if z.eingabe]), _cent
    ),
)
def test_jede_stufe_ist_die_vorige_plus_ihre_zeilen(gewinn, art, einkuenfte, posten):
    einkuenfte.pop(art, None)
    eingaben = {s: Decimal(c) / 100 for s, c in {**einkuenfte, **posten}.items()}
    e = est.rechnen(
        jahr=2025,
        gewinn=Decimal(gewinn) / 100,
        gewinn_einkunftsart=art,
        eingaben=eingaben,
    )

    def summe(block):
        gesamt = Decimal("0.00")
        for z in e.zeilen:
            if z.block != block or z.art in ("SUMME", "ENTFAELLT"):
                continue
            gesamt += -z.betrag if z.art == "ABZUG" else z.betrag
        return gesamt

    assert e.summe_der_einkuenfte == summe("EINKUENFTE")
    assert e.gesamtbetrag_der_einkuenfte == e.summe_der_einkuenfte + summe("GESAMTBETRAG")
    assert e.einkommen == e.gesamtbetrag_der_einkuenfte + summe("EINKOMMEN")
    assert e.zu_versteuerndes_einkommen == e.einkommen + summe("ZVE")
    assert all(z.betrag == z.betrag.quantize(Decimal("0.01")) for z in e.zeilen)


# ---------------------------------------------------------------------------
# Die Naht zur Buchhaltung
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
    email = f"est-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "ESt-Test", None, 2025)
    db.commit()
    return benutzer_id, mandant_id


def _buche(db, mandant, *, soll, haben, brutto, schluessel="0"):
    benutzer_id, mandant_id = mandant
    return buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=soll,
        haben_konto=haben,
        brutto=Decimal(brutto),
        steuerschluessel=schluessel,
        datum=date(2025, 6, 15),
        buchungstext="Test",
    )


def test_gewinn_ist_der_ueberschuss_der_anlage_eur(db, mandant):
    _, mandant_id = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="11900.00", schluessel="3")
    _buche(db, mandant, soll="4930", haben="1200", brutto="1190.00", schluessel="9")
    db.commit()

    anlage = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    e = est.ermitteln(
        db,
        mandant_id=mandant_id,
        jahr=2025,
        gewinn_einkunftsart="GEWERBE",
        eingaben={"SONDERAUSGABEN": Decimal("710.00")},
    )
    assert e.gewinn == anlage.gewinn == Decimal("10710.00")
    assert _zeile(e, "GEWERBE").betrag == Decimal("10710.00")
    assert e.zu_versteuerndes_einkommen == Decimal("10000.00")
    assert any("Anlage EÜR 2025" in h for h in e.hinweise)


def test_ohne_wirtschaftsjahr_gibt_es_keine_null_sondern_einen_fehler(db, mandant):
    """Ein Gewinn von 0,00 € für ein Jahr ohne Buchhaltung wäre eine Aussage.
    Es ist keine — also wird nicht gerechnet."""
    _, mandant_id = mandant
    with pytest.raises(est.EinkommensteuerFehler, match="kein Wirtschaftsjahr"):
        est.ermitteln(
            db, mandant_id=mandant_id, jahr=2019, gewinn_einkunftsart="GEWERBE"
        )


def test_falsche_einkunftsart_wird_vor_der_buchhaltung_gemeldet(db, mandant):
    _, mandant_id = mandant
    with pytest.raises(est.EinkommensteuerFehler, match="§ 2 Abs. 2"):
        est.ermitteln(
            db, mandant_id=mandant_id, jahr=2019, gewinn_einkunftsart="KAPITAL"
        )

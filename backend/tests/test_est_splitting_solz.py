"""Tests für Splitting-Verfahren (§ 32a Abs. 5 EStG) und Solidaritätszuschlag
(§§ 3, 4 SolzG).

Beides sind kurze Formeln mit je einer Stelle, an der man sie falsch herum
baut: Beim Splitting wird die HÄLFTE abgerundet und der abgerundete
Steuerbetrag verdoppelt — nicht das Ganze gerechnet und halbiert. Beim
Zuschlag gilt der KLEINERE von zwei Beträgen, und unterhalb der Freigrenze
gar keiner. Geprüft wird wieder gegen den Steuerrechner des BMF als zweite
Implementierung.
"""
from __future__ import annotations

import os
from dataclasses import replace
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.seed import lade_est_tarif  # noqa: E402
from app.services import einkommensteuer as est  # noqa: E402
from app.services import est_tarif  # noqa: E402

TARIFE = {t.veranlagungszeitraum: t for t in lade_est_tarif.tarife_lesen()}
SOLZ = {s.veranlagungszeitraum: s for s in lade_est_tarif.solz_lesen()}

# Steuerrechner des BMF, https://www.bmf-steuerrechner.de/ekst/ — abgefragt am
# 11.10.2026. Spalten: Jahr, verheiratet (Splitting), zvE, Einkommensteuer,
# Solidaritätszuschlag. Je Jahr und Veranlagung mindestens ein Fall unter der
# Freigrenze, einer in der Milderungszone und einer mit vollem Zuschlagsatz.
BMF_RECHNER = [
    (2024, False, 66120, 17134, "0.00"),
    (2024, False, 70000, 18763, "75.32"),
    (2024, False, 75000, 20863, "325.22"),
    (2024, False, 100000, 31363, "1574.72"),
    (2024, False, 300000, 116028, "6381.54"),
    (2024, True, 20000, 0, "0.00"),
    (2024, True, 30000, 1096, "0.00"),
    (2024, True, 60000, 8824, "0.00"),
    (2024, True, 130000, 33338, "0.00"),
    (2024, True, 150000, 41726, "650.45"),
    (2024, True, 250000, 83726, "4604.93"),
    (2024, True, 700000, 277056, "15238.08"),
    (2025, False, 70000, 18488, "0.00"),
    (2025, False, 75000, 20588, "75.92"),
    (2025, False, 100000, 31088, "1325.42"),
    (2025, False, 300000, 115753, "6366.41"),
    (2025, True, 20000, 0, "0.00"),
    (2025, True, 30000, 970, "0.00"),
    (2025, True, 60000, 8606, "0.00"),
    (2025, True, 130000, 32818, "0.00"),
    (2025, True, 150000, 41176, "151.84"),
    (2025, True, 250000, 83176, "4574.68"),
    (2025, True, 700000, 276506, "15207.83"),
    (2026, False, 70000, 18264, "0.00"),
    (2026, False, 75000, 20364, "1.66"),
    (2026, False, 100000, 30864, "1251.16"),
    (2026, False, 300000, 115529, "6354.09"),
    (2026, True, 20000, 0, "0.00"),
    (2026, True, 30000, 870, "0.00"),
    (2026, True, 60000, 8434, "0.00"),
    (2026, True, 130000, 32410, "0.00"),
    (2026, True, 150000, 40728, "3.33"),
    (2026, True, 250000, 82728, "4550.04"),
    (2026, True, 700000, 276058, "15183.19"),
]


# ---------------------------------------------------------------------------
# Gegen den Steuerrechner des BMF
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("jahr,verheiratet,zve,est_erwartet,solz_erwartet", BMF_RECHNER)
def test_steuer_und_zuschlag_entsprechen_dem_bmf_rechner(
    jahr, verheiratet, zve, est_erwartet, solz_erwartet
):
    s = est_tarif.steuer(TARIFE[jahr], Decimal(zve), splitting=verheiratet)
    assert s.betrag == est_erwartet
    z = est_tarif.solidaritaetszuschlag(SOLZ[jahr], s.betrag, splitting=verheiratet)
    assert z.betrag == Decimal(solz_erwartet)


def test_die_beispiele_treffen_freigrenze_milderung_und_vollen_satz():
    """Sonst prüft die Liste oben weniger, als sie verspricht."""
    for jahr in SOLZ:
        for verheiratet in (False, True):
            arten = set()
            for j, v, zve, _, _ in BMF_RECHNER:
                if (j, v) != (jahr, verheiratet):
                    continue
                s = est_tarif.steuer(TARIFE[jahr], Decimal(zve), splitting=v)
                fg = SOLZ[jahr].freigrenze_splitting if v else SOLZ[jahr].freigrenze_einzel
                if s.betrag <= fg:
                    arten.add("frei")
                elif (s.betrag - fg) * Decimal("11.9") < s.betrag * Decimal("5.5"):
                    arten.add("milderung")
                else:
                    arten.add("voll")
            assert arten == {"frei", "milderung", "voll"}, (jahr, verheiratet, arten)


# ---------------------------------------------------------------------------
# Splitting-Verfahren
# ---------------------------------------------------------------------------
def test_splitting_rundet_die_haelfte_und_verdoppelt_den_steuerbetrag():
    """§ 32a Abs. 5 EStG. 60.001 € gemeinsam → Hälfte 30.000,50 € → x = 30.000 €."""
    t = TARIFE[2025]
    s = est_tarif.steuer(t, Decimal("60001.00"), splitting=True)
    einzeln = est_tarif.steuer(t, Decimal("30000.00"))
    assert s.zve_abgerundet == 30000
    assert s.betrag == 2 * einzeln.betrag == 8606
    assert s.splitting is True and s.zone == einzeln.zone
    assert s.rechenweg[0].startswith("Splitting-Verfahren")
    assert s.rechenweg[1] == "Hälfte, auf volle Euro abgerundet: x = 30.000 €"
    assert s.rechenweg[-1] == "Das Zweifache davon: 8.606 €"


def test_durchschnittssatz_bezieht_sich_auf_das_ganze_einkommen():
    s = est_tarif.steuer(TARIFE[2025], Decimal("60000.00"), splitting=True)
    # 8.606 / 60.000 = 14,34 % — nicht 28,68 % der Hälfte.
    assert s.durchschnittssatz == Decimal("14.34")


def test_doppelter_grundfreibetrag_bleibt_beim_splitting_steuerfrei():
    t = TARIFE[2025]
    assert est_tarif.steuer(t, Decimal(2 * t.grundfreibetrag), splitting=True).betrag == 0
    assert est_tarif.steuer(t, Decimal(2 * t.grundfreibetrag + 2), splitting=True).betrag >= 0
    assert est_tarif.steuer(t, Decimal(2 * t.zone2_bis), splitting=True).zone == 2


@settings(max_examples=300, deadline=None)
@given(
    jahr=st.sampled_from(sorted(TARIFE)),
    euro=st.integers(min_value=0, max_value=1_000_000),
)
def test_splitting_ist_nie_teurer_als_der_grundtarif(jahr, euro):
    """Der Tarif steigt progressiv — die halbe Bemessungsgrundlage zweimal
    kostet nie mehr als die ganze einmal."""
    t = TARIFE[jahr]
    assert (
        est_tarif.steuer(t, Decimal(euro), splitting=True).betrag
        <= est_tarif.steuer(t, Decimal(euro)).betrag
    )


# ---------------------------------------------------------------------------
# Solidaritätszuschlag
# ---------------------------------------------------------------------------
def test_bis_zur_freigrenze_kein_zuschlag():
    """§ 3 Abs. 3 SolzG: „übersteigt" — genau die Freigrenze ist noch frei."""
    s = SOLZ[2025]
    assert est_tarif.solidaritaetszuschlag(s, 19950).betrag == 0
    assert est_tarif.solidaritaetszuschlag(s, 19951).betrag == Decimal("0.11")
    assert est_tarif.solidaritaetszuschlag(s, 39900, splitting=True).betrag == 0
    assert est_tarif.solidaritaetszuschlag(s, 39901, splitting=True).betrag == Decimal("0.11")
    # Dieselbe Einkommensteuer, andere Freigrenze.
    assert est_tarif.solidaritaetszuschlag(s, 30000).betrag > 0
    assert est_tarif.solidaritaetszuschlag(s, 30000, splitting=True).betrag == 0


def test_der_kleinere_betrag_gilt_und_cents_werden_abgeschnitten():
    """§ 4 Satz 2 und 3 SolzG."""
    s = SOLZ[2025]
    # Milderungszone: 11,9 % von (31.088 − 19.950) = 1.325,422 → 1.325,42
    z = est_tarif.solidaritaetszuschlag(s, 31088)
    assert z.betrag == Decimal("1325.42")
    assert z.rechenweg == [
        "Bemessungsgrundlage (Einkommensteuer): 31.088 €",
        "Freigrenze: 19.950 €",
        "5,5 % von 31.088 € = 1.709,84 €",
        "Höchstens 11,9 % von (31.088 − 19.950) € = 1.325,42 €",
        "Der kleinere Betrag gilt: 1.325,42 €",
    ]
    # Voller Satz: 5,5 % von 115.753 = 6.366,415 → 6.366,41 (nicht ,42)
    assert est_tarif.solidaritaetszuschlag(s, 115753).betrag == Decimal("6366.41")


@settings(max_examples=300, deadline=None)
@given(
    jahr=st.sampled_from(sorted(SOLZ)),
    steuer=st.integers(min_value=0, max_value=2_000_000),
    splitting=st.booleans(),
)
def test_zuschlag_springt_nicht_und_uebersteigt_den_vollen_satz_nie(jahr, steuer, splitting):
    s = SOLZ[jahr]
    unten = est_tarif.solidaritaetszuschlag(s, steuer, splitting=splitting).betrag
    oben = est_tarif.solidaritaetszuschlag(s, steuer + 1, splitting=splitting).betrag
    assert Decimal(0) <= oben - unten <= Decimal("0.12")
    assert unten <= steuer * s.zuschlagsatz / 100


def test_unplausible_zuschlagszeilen_werden_nicht_geladen():
    s = SOLZ[2025]
    assert est_tarif.pruefen_solz(s) == []
    assert est_tarif.pruefen_solz(replace(s, freigrenze_splitting=s.freigrenze_einzel))
    assert est_tarif.pruefen_solz(replace(s, milderungssatz=Decimal("5.5")))
    with pytest.raises(SystemExit, match="wird nicht geladen"):
        lade_est_tarif.alle_pruefen([], [replace(s, zuschlagsatz=Decimal("55"))])
    with pytest.raises(SystemExit, match="als SOLZ mehrfach"):
        lade_est_tarif.alle_pruefen([], [s, s])


def test_seed_traegt_die_freigrenzen_aus_dem_bundesgesetzblatt():
    """BGBl. 2024 I Nr. 449, Artikel 3 und 4 — abgeschrieben, nicht erinnert."""
    assert [
        (j, SOLZ[j].freigrenze_einzel, SOLZ[j].freigrenze_splitting) for j in sorted(SOLZ)
    ] == [(2024, 18130, 36260), (2025, 19950, 39900), (2026, 20350, 40700)]
    assert all(
        (s.zuschlagsatz, s.milderungssatz, s.verifiziert)
        == (Decimal("5.5"), Decimal("11.9"), True)
        for s in SOLZ.values()
    )


# ---------------------------------------------------------------------------
# Die Naht zur Aufstellung und zur Datenbank
# ---------------------------------------------------------------------------
def _rechne(veranlagung="EINZEL", gewinn="100000.00", solz=SOLZ[2025], **eingaben):
    return est.rechnen(
        jahr=2025,
        gewinn=Decimal(gewinn),
        gewinn_einkunftsart="SELBSTAENDIG",
        eingaben={s: Decimal(b) for s, b in eingaben.items()},
        tarif=TARIFE[2025],
        solz=solz,
        veranlagung=veranlagung,
    )


def test_aufstellung_rechnet_grundtarif_und_zuschlag():
    e = _rechne()
    assert (e.steuer.betrag, e.steuer.splitting) == (31088, False)
    assert e.zuschlag.betrag == Decimal("1325.42")
    assert any("§ 3 Abs. 2 SolzG" in h for h in e.hinweise)


def test_aufstellung_rechnet_splitting_mit_der_hoeheren_freigrenze():
    e = _rechne("ZUSAMMEN", gewinn="150000.00")
    assert (e.steuer.betrag, e.steuer.splitting) == (41176, True)
    assert (e.zuschlag.freigrenze, e.zuschlag.betrag) == (39900, Decimal("151.84"))
    assert any("Splitting-Verfahren" in h and "§ 26b EStG" in h for h in e.hinweise)
    assert not any("Grundtarif" in h for h in e.hinweise)


def test_ohne_zuschlagswerte_wird_keiner_ausgewiesen_und_das_gesagt():
    e = _rechne(solz=None)
    assert e.steuer.betrag == 31088 and e.zuschlag is None
    assert any("keine Werte zum Solidaritätszuschlag" in h for h in e.hinweise)


def test_unbekannte_veranlagung_wird_abgelehnt():
    with pytest.raises(est.EinkommensteuerFehler, match="§ 26 EStG"):
        _rechne("GETRENNT")


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    s = sessionmaker(bind=motor, expire_on_commit=False, future=True)()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
        motor.dispose()


def test_tabelle_enthaelt_was_im_seed_steht(db):
    """Fällt auf, wenn die Testdatenbank einen alten Stand trägt — dann
    `python app/seed/lade_est_tarif.py` gegen sie laufen lassen."""
    for jahr, aus_seed in SOLZ.items():
        assert est.solz_laden(db, jahr) == aus_seed
    assert est.solz_laden(db, 1999) is None

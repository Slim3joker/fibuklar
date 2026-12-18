"""Tests des Einkommensteuertarifs (§ 32a Abs. 1 EStG).

Eine Tarifformel ist schnell hingeschrieben und schwer anzusehen, ob sie
stimmt: Ein vertauschter Abzugsbetrag gibt immer noch eine plausible Zahl.
Geprüft wird deshalb auf drei Wegen, die voneinander unabhängig sind:

1. gegen Ergebnisse des Steuerrechners des BMF — eine zweite Implementierung
   derselben Vorschrift, nicht unsere eigene Rechnung noch einmal;
2. gegen die Eigenschaft, dass der Tarif an den Zonengrenzen nicht springt;
3. gegen die beiden Rundungsvorschriften des Gesetzes.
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

# Tarifliche Einkommensteuer (Grundtarif, ohne Solidaritätszuschlag) laut
# Steuerrechner des BMF, https://www.bmf-steuerrechner.de/ekst/ — abgefragt am
# 11.10.2026. Je Jahr ein Wert unter dem Grundfreibetrag bzw. knapp darüber
# und mindestens einer in jeder der Zonen 2 bis 5.
BMF_RECHNER = [
    (2024, 12000, 30),
    (2024, 15000, 548),
    (2024, 17500, 1110),
    (2024, 40000, 7461),
    (2024, 66120, 17134),
    (2024, 100000, 31363),
    (2024, 300000, 116028),
    (2025, 12000, 0),
    (2025, 15000, 485),
    (2025, 17500, 1028),
    (2025, 40000, 7320),
    (2025, 66120, 16868),
    (2025, 100000, 31088),
    (2025, 300000, 115753),
    (2026, 12000, 0),
    (2026, 15000, 435),
    (2026, 17500, 964),
    (2026, 40000, 7209),
    (2026, 66120, 16659),
    (2026, 100000, 30864),
    (2026, 300000, 115529),
]


# ---------------------------------------------------------------------------
# 1. Gegen den Steuerrechner des BMF
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("jahr,zve,erwartet", BMF_RECHNER)
def test_steuer_entspricht_dem_bmf_rechner(jahr, zve, erwartet):
    assert est_tarif.steuer(TARIFE[jahr], Decimal(zve)).betrag == erwartet


def test_die_beispiele_treffen_jede_zone():
    """Sonst prüft die Liste oben weniger, als sie verspricht."""
    for jahr in (2024, 2025, 2026):
        zonen = {
            est_tarif.steuer(TARIFE[jahr], Decimal(zve)).zone
            for j, zve, _ in BMF_RECHNER
            if j == jahr
        }
        assert {2, 3, 4, 5} <= zonen, (jahr, zonen)


# ---------------------------------------------------------------------------
# 2. Der Tarif springt nicht
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("jahr", sorted(TARIFE))
def test_seed_besteht_die_eigene_pruefung(jahr):
    assert est_tarif.pruefen(TARIFE[jahr]) == []
    assert TARIFE[jahr].verifiziert is True
    assert TARIFE[jahr].fundstelle and "§ 32a" in TARIFE[jahr].rechtsgrundlage


def test_ein_zahlendreher_faellt_an_der_zonengrenze_auf():
    """Der Zweck der Prüfung: 10.911,92 als 10.191,92 abgeschrieben."""
    falsch = replace(TARIFE[2025], zone4_abzug=Decimal("10191.92"))
    fehler = est_tarif.pruefen(falsch)
    assert fehler and "springt" in fehler[0] and "68.480" in fehler[0]


def test_vertauschte_grenzen_werden_abgelehnt():
    falsch = replace(TARIFE[2025], zone2_bis=TARIFE[2025].zone3_bis + 1)
    assert "steigen nicht an" in est_tarif.pruefen(falsch)[0]


def test_lader_laedt_nichts_wenn_eine_zeile_falsch_ist():
    falsch = replace(TARIFE[2026], zone3_sockel=Decimal("1304.87"))
    with pytest.raises(SystemExit, match="wird nicht geladen"):
        lade_est_tarif.alle_pruefen([TARIFE[2025], falsch])
    with pytest.raises(SystemExit, match="mehrfach"):
        lade_est_tarif.alle_pruefen([TARIFE[2025], TARIFE[2025]])


@settings(max_examples=400, deadline=None)
@given(
    jahr=st.sampled_from(sorted(TARIFE)),
    euro=st.integers(min_value=0, max_value=1_000_000),
)
def test_ein_euro_mehr_kostet_nie_mehr_als_einen_euro_steuer(jahr, euro):
    t = TARIFE[jahr]
    unten = est_tarif.steuer(t, Decimal(euro)).betrag
    oben = est_tarif.steuer(t, Decimal(euro + 1)).betrag
    assert 0 <= oben - unten <= 1
    assert 0 <= unten <= euro


# ---------------------------------------------------------------------------
# 3. Die Rundungsvorschriften
# ---------------------------------------------------------------------------
def test_zve_wird_auf_volle_euro_abgerundet():
    """§ 32a Abs. 1 Satz 1 EStG — 66.120,99 € zählt wie 66.120 €."""
    t = TARIFE[2025]
    s = est_tarif.steuer(t, Decimal("66120.99"))
    assert s.zve_abgerundet == 66120
    assert s.betrag == est_tarif.steuer(t, Decimal("66120.00")).betrag == 16868


def test_bis_zum_grundfreibetrag_keine_steuer():
    t = TARIFE[2025]
    for zve in ("-5000.00", "0.00", "12096.00", "12096.99"):
        s = est_tarif.steuer(t, Decimal(zve))
        assert (s.zone, s.betrag) == (1, 0), zve
    assert est_tarif.steuer(t, Decimal("12097.00")).zone == 2


def test_durchschnittssatz_nur_bei_positivem_einkommen():
    t = TARIFE[2025]
    assert est_tarif.steuer(t, Decimal("-1.00")).durchschnittssatz is None
    assert est_tarif.steuer(t, Decimal("0.00")).durchschnittssatz is None
    # 16.868 / 66.120 = 25,5112… %, abgeschnitten
    assert est_tarif.steuer(t, Decimal("66120.00")).durchschnittssatz == Decimal("25.51")


def test_rechenweg_nennt_zone_formel_und_ergebnis():
    s = est_tarif.steuer(TARIFE[2025], Decimal("66120.50"))
    assert s.rechenweg == [
        "Zu versteuerndes Einkommen, auf volle Euro abgerundet: x = 66.120 €",
        "Tarifzone 3: von 17.444 € bis 68.480 €",
        "z = (66.120 − 17.443) / 10.000 = 4,8677",
        "(176,64 · z + 2.397) · z + 1.015,13 = 16.868,40",
        "Auf volle Euro abgerundet: 16.868 €",
    ]
    oben = est_tarif.steuer(TARIFE[2025], Decimal("300000")).rechenweg
    assert oben[1] == "Tarifzone 5: ab 277.826 €"
    assert oben[2] == "0,45 · 300.000 − 19.246,67 = 115.753,33"


# ---------------------------------------------------------------------------
# Die Naht zur Aufstellung und zur Datenbank
# ---------------------------------------------------------------------------
def _rechne(tarif, **eingaben):
    return est.rechnen(
        jahr=2025,
        gewinn=Decimal("57120.00"),
        gewinn_einkunftsart="GEWERBE",
        eingaben={s: Decimal(b) for s, b in eingaben.items()},
        tarif=tarif,
    )


def test_aufstellung_rechnet_die_steuer_auf_das_zve():
    e = _rechne(TARIFE[2025], NICHTSELBSTAENDIG="12000.50", VERMIETUNG="-3000.00")
    assert e.zu_versteuerndes_einkommen == Decimal("66120.50")
    assert e.steuer.betrag == 16868
    assert any("Grundtarif" in h and "§ 32b" in h for h in e.hinweise)
    assert not any("Splitting" in h for h in e.hinweise)
    # Gewerbebetrieb: Die Anrechnung der Gewerbesteuer fehlt — das steht da.
    assert any("§ 35 EStG" in h for h in e.hinweise)
    frei = est.rechnen(
        jahr=2025, gewinn=Decimal("57120.00"), gewinn_einkunftsart="SELBSTAENDIG",
        tarif=TARIFE[2025],
    )
    assert not any("§ 35 EStG" in h for h in frei.hinweise)


def test_ohne_tarif_endet_die_aufstellung_beim_zve():
    e = _rechne(None)
    assert e.steuer is None and e.tarif is None
    assert any("kein Einkommensteuertarif hinterlegt" in h for h in e.hinweise)


def test_ungepruefter_tarif_wird_als_solcher_benannt():
    e = _rechne(replace(TARIFE[2025], verifiziert=False))
    assert e.steuer.betrag > 0
    assert e.hinweise[0].startswith("Die Tarifwerte für 2025 sind NICHT")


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
    """Fällt auf, wenn die Testdatenbank einen alten Tarifstand trägt — dann
    `python app/seed/lade_est_tarif.py` gegen sie laufen lassen."""
    for jahr, aus_seed in TARIFE.items():
        assert est.tarif_laden(db, jahr) == aus_seed
    assert est.tarif_laden(db, 1999) is None

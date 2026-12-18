"""Tests der Einkünfte aus nichtselbständiger Arbeit (§ 9a EStG, Migration 0043).

Gerechnet wird: Arbeitslohn minus die nachgewiesenen Werbungskosten, wenn sie
höher sind als der Arbeitnehmer-Pauschbetrag, sonst minus den Pauschbetrag —
der höchstens bis zur Höhe der Einnahmen (§ 9a Satz 2). Ab 2026 zählen
Gewerkschaftsbeiträge neben dem Pauschbetrag (§ 9a Satz 3, § 52 Abs. 1).
Die Werte stehen in `est_tarif.csv` (ANPB), abgeschrieben am 20.10.2026.
"""
from __future__ import annotations

import os
from decimal import Decimal

import pytest

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.seed import lade_est_tarif  # noqa: E402
from app.services import einkommensteuer as est  # noqa: E402
from app.services import est_tarif  # noqa: E402

PB = {p.veranlagungszeitraum: p for p in lade_est_tarif.an_pauschbetraege_lesen()}


def D(wert: str) -> Decimal:
    return Decimal(wert)


def test_stammdaten_wie_im_gesetz():
    assert {j: (p.betrag, p.gewerkschaft_daneben) for j, p in PB.items()} == {
        2024: (1230, False),
        2025: (1230, False),
        2026: (1230, True),
    }
    assert all(p.verifiziert and p.fundstelle for p in PB.values())


@pytest.mark.parametrize(
    "einnahmen,wk,abzug,grundlage",
    [
        # Werbungskosten niedriger: der Pauschbetrag gilt.
        ("10000.00", "300.00", "1230.00", "PAUSCHBETRAG"),
        # Genau gleich hoch ist nicht „höher" — der Pauschbetrag gilt.
        ("10000.00", "1230.00", "1230.00", "PAUSCHBETRAG"),
        # Höher: die nachgewiesenen Werbungskosten.
        ("10000.00", "1500.00", "1500.00", "WERBUNGSKOSTEN"),
        # Pauschbetrag nur bis zur Höhe der Einnahmen (§ 9a Satz 2).
        ("500.00", "0.00", "500.00", "PAUSCHBETRAG"),
        # Werbungskosten unter dem Pauschbetrag, Einnahmen noch kleiner:
        # verglichen wird mit dem vollen Pauschbetrag, gekappt an den Einnahmen.
        ("500.00", "800.00", "500.00", "PAUSCHBETRAG"),
        # Höhere Werbungskosten dürfen einen Verlust ergeben.
        ("500.00", "1500.00", "1500.00", "WERBUNGSKOSTEN"),
        ("0.00", "0.00", "0.00", "PAUSCHBETRAG"),
    ],
)
def test_pauschbetrag_oder_werbungskosten(einnahmen, wk, abzug, grundlage):
    a = est_tarif.arbeitslohn(PB[2025], D(einnahmen), D(wk))
    assert (a.abzug, a.grundlage) == (D(abzug), grundlage)
    assert a.einkuenfte == D(einnahmen) - D(abzug)
    assert a.rechenweg[-1].startswith("Einkünfte:")


def test_gewerkschaft_ab_2026_neben_dem_pauschbetrag():
    vorher = est_tarif.arbeitslohn(PB[2025], D("10000.00"), D("300.00"), D("200.00"))
    # 2025: 300 + 200 = 500 Werbungskosten, nicht höher als 1.230.
    assert (vorher.abzug, vorher.grundlage) == (D("1230.00"), "PAUSCHBETRAG")
    ab2026 = est_tarif.arbeitslohn(PB[2026], D("10000.00"), D("300.00"), D("200.00"))
    assert (ab2026.abzug, ab2026.grundlage) == (D("1430.00"), "PAUSCHBETRAG")
    assert any("§ 9a Satz 3" in s for s in ab2026.rechenweg)


def test_gewerkschaft_vor_2026_zaehlt_zu_den_werbungskosten():
    a = est_tarif.arbeitslohn(PB[2025], D("10000.00"), D("1100.00"), D("200.00"))
    assert (a.abzug, a.grundlage) == (D("1300.00"), "WERBUNGSKOSTEN")


def test_ohne_pauschbetrag_nur_werbungskosten():
    a = est_tarif.arbeitslohn(None, D("10000.00"), D("300.00"))
    assert (a.abzug, a.grundlage) == (D("300.00"), "OHNE_PAUSCHBETRAG")


# ---------------------------------------------------------------------------
# In der Aufstellung
# ---------------------------------------------------------------------------
def _rechnen(**kw):
    werte = dict(
        jahr=2026, gewinn=D("20000.00"), gewinn_einkunftsart="GEWERBE",
        an_pauschbetrag=PB[2026],
    )
    werte.update(kw)
    return est.rechnen(**werte)


def _zeile(e, schluessel):
    return next(z for z in e.zeilen if z.schluessel == schluessel)


def test_zeile_wird_aus_dem_arbeitslohn_gerechnet():
    e = _rechnen(arbeitslohn=[{"einnahmen": D("9000.00"), "werbungskosten": D("34.90")}])
    z = _zeile(e, "NICHTSELBSTAENDIG")
    assert (z.betrag, z.gerechnet, z.eingabe) == (D("7770.00"), True, False)
    assert e.summe_der_einkuenfte == D("27770.00")
    assert e.arbeitslohn[0].grundlage == "PAUSCHBETRAG"


def test_zusammenveranlagung_jeder_ehegatte_eigener_pauschbetrag():
    e = _rechnen(
        veranlagung="ZUSAMMEN",
        arbeitslohn=[
            {"einnahmen": D("9000.00"), "werbungskosten": D("0.00")},
            {"einnahmen": D("30000.00"), "werbungskosten": D("2000.00")},
        ],
    )
    assert _zeile(e, "NICHTSELBSTAENDIG").betrag == D("7770.00") + D("28000.00")


def test_ohne_arbeitslohn_bleibt_die_zeile_eine_eingabe():
    e = _rechnen(eingaben={"NICHTSELBSTAENDIG": D("5000.00")})
    z = _zeile(e, "NICHTSELBSTAENDIG")
    assert (z.betrag, z.gerechnet, z.eingabe) == (D("5000.00"), False, True)
    assert e.arbeitslohn is None


@pytest.mark.parametrize(
    "kw,meldung",
    [
        (
            dict(arbeitslohn=[{"einnahmen": D("1.00")}, {"einnahmen": D("1.00")}]),
            "bis zu zwei Personen",
        ),
        (
            dict(
                arbeitslohn=[{"einnahmen": D("1.00")}],
                eingaben={"NICHTSELBSTAENDIG": D("1.00")},
            ),
            "nicht zusätzlich",
        ),
        (dict(arbeitslohn=[{"einnahmen": D("-1.00")}]), "ohne Vorzeichen"),
        (dict(arbeitslohn=[{"einnahmen": D("1.001")}]), "zwei Nachkommastellen"),
        (dict(arbeitslohn=[{"bonus": D("1.00")}]), "gehört nicht zum Arbeitslohn"),
    ],
)
def test_unbrauchbarer_arbeitslohn_wird_abgelehnt(kw, meldung):
    with pytest.raises(est.EinkommensteuerFehler, match=meldung):
        _rechnen(**kw)


def test_hinweis_ohne_hinterlegten_pauschbetrag():
    e = _rechnen(an_pauschbetrag=None, arbeitslohn=[{"einnahmen": D("100.00")}])
    assert "kein Arbeitnehmer-Pauschbetrag hinterlegt" in e.hinweise[0]

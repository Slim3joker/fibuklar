"""Paket a1b, Nachbesserung 06.12.2026 (Hakans Antworten).

Norm: UStVA-Kennziffern laut amtlichem Vordruck USt 1 A 2026 (BMF 29.12.2025);
§ 13b UStG; § 4 Nr. 1 bis 7 UStG.
"""
import csv
import importlib.util
from pathlib import Path

from app.seed.lade_steuerschluessel import csv_lesen, pruefe_kennziffern, pruefe_konsistenz, pruefe_zeile
from app.wartung.pruefstand import ist_echte_fundstelle

BACKEND = Path(__file__).resolve().parents[1]
SEED = BACKEND / "app" / "seed"


def _alle():
    return csv_lesen(SEED / "steuerschluessel_verifiziert.csv") + csv_lesen(SEED / "steuerschluessel_offen.csv")


def test_schluessel_1_traegt_kz_43_mit_fundstelle_und_bleibt_verifiziert():
    z = {r["schluessel"]: r for r in csv_lesen(SEED / "steuerschluessel_verifiziert.csv")}["1"]
    assert z["ustva_kz_bemessung"] == "43"
    assert z["ustva_richtung"] == "H"
    assert z["verifiziert"] == "true"  # Wert unveraendert, setzt nur Hakan
    assert ist_echte_fundstelle(z["quelle"])


def test_migration_0052_und_csv_haben_dieselbe_fundstelle():
    spec = importlib.util.spec_from_file_location(
        "m0052", BACKEND / "alembic" / "versions" / "0052_steuerschluessel_1_kz43.py"
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    z = {r["schluessel"]: r for r in csv_lesen(SEED / "steuerschluessel_verifiziert.csv")}["1"]
    assert m.NEU == z["quelle"]
    assert m.down_revision == "0051"


def test_kleinunternehmer_schluessel_sind_nach_eu_und_drittland_getrennt():
    z = {r["schluessel"]: r for r in csv_lesen(SEED / "steuerschluessel_offen.csv")}
    for satz, gk in (("19", "1787"), ("7", "1785")):
        eu, dritt = z[f"FK-RC-KU-EU-{satz}"], z[f"FK-RC-KU-{satz}"]
        assert (eu["ustva_kz_bemessung"], eu["ustva_kz_steuer"]) == ("46", "47")
        assert (dritt["ustva_kz_bemessung"], dritt["ustva_kz_steuer"]) == ("84", "85")
        for r in (eu, dritt):
            assert r["verifiziert"] == "false"
            assert r["vorsteuerabzug"] == "false" and not r["ustva_kz_vorsteuer"]
            assert r["steuersatz"] == f"{satz}.00" and r["konto_gegen"] == gk
            assert not r["konto_steuer"]


def test_regressionsschutz_kein_satz_auf_zwei_schluesseln_kein_konto_auf_zwei_saetzen():
    """CLAUDE.md Regressionstest 2 gilt weiter.

    Die zwei KU-Schluessel je Satz sind REVERSE_CHARGE; dort sind mehrere
    Schluessel zum selben Satz ausdruecklich erlaubt (verschiedene Zeilen des
    Vordrucks). Die Regel „ein Satz, ein Schluessel" betrifft nur UST und VST.
    """
    zeilen = _alle()
    assert pruefe_konsistenz(zeilen) == []
    assert [b for b in map(pruefe_kennziffern, zeilen) if b] == []
    assert [b for b in map(pruefe_zeile, zeilen) if b] == []


def test_gruppe_b_traegt_kennziffern_aber_keine_schluesselnummer():
    text = (SEED / "steuerschluessel_offen.csv").read_text(encoding="utf-8").splitlines()
    zeilen = [r for r in csv.DictReader(z for z in text if not z.startswith("#")) if not r["schluessel"]]
    assert len(zeilen) == 7
    for r in zeilen:
        assert r["verifiziert"] == "false"
        assert "vordruckmuster-USt-voranmeldung-2026.pdf" in r["quelle"]
        if r["art"] == "REVERSE_CHARGE":
            assert (r["ustva_kz_bemessung"], r["ustva_kz_steuer"], r["ustva_kz_vorsteuer"]) == ("84", "85", "67")
        else:
            assert r["ustva_kz_bemessung"] == "43"
        assert not r["konto_steuer"] and not r["konto_gegen"]


def test_prueflisten_dokument_nennt_die_offenen_konten():
    t = (BACKEND.parent / "docs" / "STEUERBERATER_PRUEFLISTE.md").read_text(encoding="utf-8")
    for konto in ("1785", "1787", "1578", "1577", "1572", "1772"):
        assert konto in t

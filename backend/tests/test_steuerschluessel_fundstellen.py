"""Paket A1b — Fundstellen der Steuerschluessel (COMMUNITY_AUSBAU, Kriterium R1).

Norm: § 12, § 13b, § 15 UStG; Kennziffern laut amtlichem Vordruck USt 1 A 2026.
Der Test haelt fest: Kein Schluessel zaehlt als belegt, dessen Quelle ein
Platzhalter ist, und die vier verifizierten Schluessel tragen eine echte Fundstelle.
"""
import csv
from pathlib import Path

from app.wartung.pruefstand import ist_echte_fundstelle

SEED = Path(__file__).resolve().parents[1] / "app" / "seed"


def _zeilen(name):
    text = (SEED / name).read_text(encoding="utf-8").splitlines()
    return [r for r in csv.DictReader(z for z in text if not z.startswith("#")) if r["schluessel"]]


def test_verifizierte_schluessel_tragen_echte_fundstelle():
    zeilen = {r["schluessel"]: r for r in _zeilen("steuerschluessel_verifiziert.csv")}
    for s in ("2", "3", "8", "9"):
        assert ist_echte_fundstelle(zeilen[s]["quelle"]), s


def test_offene_schluessel_mit_ungeklaerten_konten_zaehlen_nicht_als_belegt():
    zeilen = {r["schluessel"]: r for r in _zeilen("steuerschluessel_offen.csv")}
    for s in ("FK-RC-EU-7", "FK-RC-KU-7", "FK-IGE-7"):
        assert not ist_echte_fundstelle(zeilen[s]["quelle"]), s
    assert ist_echte_fundstelle(zeilen["FK-IGE-19"]["quelle"])


def test_kein_verifiziert_flag_gesetzt_durch_a1b():
    assert all(r["verifiziert"] == "false" for r in _zeilen("steuerschluessel_offen.csv"))

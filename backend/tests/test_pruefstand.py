"""Paket A1a: Prüfspalten, Fundstellen und das Zählskript `pruefstand`.

Norm-Bezug: COMMUNITY_AUSBAU, Kriterium R1 — Formularzahlen stammen aus einer
Primärquelle oder gelten als ungeprüft. Die Tests halten fest, dass
- jede Formular-Tabelle `verifiziert` (Standard FALSE) und eine Fundstellen-Spalte hat,
- ein Platzhalter („eur_2026.csv", „ZU PRÜFEN") nicht als Fundstelle zählt,
- die Lader die optionale Fundstellen-Spalte lesen und sonst NULL schreiben,
- das Zählskript nichts schreibt und in sich stimmig zählt.
"""
from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
from conftest import psycopg_url

from app.seed import lade_eur
from app.wartung.pruefstand import TABELLEN, ist_echte_fundstelle, tabelle_text, zaehle

SEED = Path(__file__).resolve().parents[1] / "app" / "seed"


@pytest.mark.parametrize(
    "text",
    [
        "BMF v. 29.08.2025, Anlage EÜR 2025",
        "DATEV Art.-Nr. 11174, SKR03 BilRUG, gueltig 2026",
        "https://www.gesetze-im-internet.de/ustg_1980/__12.html",
        "§ 12 Abs. 2 UStG",
    ],
)
def test_echte_fundstellen_zaehlen(text):
    assert ist_echte_fundstelle(text)


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "   ",
        "eur_2026.csv",
        "abzugsregel.csv, ZU PRÜFEN",
        "EUR_MVP0.md S6.2 — ZU PRUEFEN",
        "Spec-Review 2026-08-24",
        "AfA-Tabelle AV",
        "AfA-Tabelle AV / BMF-Schreiben zu digitalen Wirtschaftsgütern",
        # ein Platzhalter bleibt einer, auch wenn ein Paragraf danebensteht
        "§ 4 EStG, ZU PRÜFEN",
        "afa_stammdaten.csv",
    ],
)
def test_platzhalter_sind_keine_fundstelle(text):
    assert not ist_echte_fundstelle(text)


@pytest.fixture(scope="module")
def db():
    with psycopg.connect(psycopg_url()) as v:
        yield v


def test_jede_formular_tabelle_hat_pruefspalte_und_fundstellenspalte(db):
    for tabelle, spalte in TABELLEN:
        spalten = {
            r[0]: r[1:]
            for r in db.execute(
                "SELECT column_name, column_default, is_nullable"
                " FROM information_schema.columns WHERE table_name = %s",
                (tabelle,),
            )
        }
        assert spalte in spalten, f"{tabelle}.{spalte} fehlt"
        assert "verifiziert" in spalten, f"{tabelle}.verifiziert fehlt"
        assert spalten["verifiziert"][0] == "false", f"{tabelle}: Standard nicht FALSE"
        assert spalten["verifiziert"][1] == "NO"


def test_afa_methode_fundstelle_ist_nullbar(db):
    nullbar = db.execute(
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_name = 'afa_methode' AND column_name = 'fundstelle'"
    ).fetchone()
    assert nullbar == ("YES",)


def test_zaehlung_ist_in_sich_stimmig_und_schreibt_nichts(db):
    vorher = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t, _ in TABELLEN}
    zahlen = zaehle(db)
    nachher = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t, _ in TABELLEN}
    assert vorher == nachher
    assert [z["tabelle"] for z in zahlen] == [t for t, _ in TABELLEN]
    for z in zahlen:
        assert z["gesamt"] == vorher[z["tabelle"]]
        assert 0 <= z["geprueft"] <= z["gesamt"]
        assert 0 <= z["mit_fundstelle"] <= z["gesamt"]
        assert 0 <= z["geprueft_ohne_fundstelle"] <= z["geprueft"]
    assert "geprüft ohne Fundstelle" in tabelle_text(zahlen)


def test_eur_zuordnung_ohne_fundstellenspalte_bekommt_null(tmp_path):
    datei = tmp_path / "eur_2099.csv"
    datei.write_text(
        "ZEILE;2099;15;Test;BETRIEBSEINNAHMEN;1;x\n"
        "MAP;2099;15;8000;8099;SALDO;;1;REGELBESTEUERUNG\n"
        "MAP;2099;15;8100;8199;SALDO;;1;REGELBESTEUERUNG;;https://example.invalid/q\n",
        encoding="utf-8",
    )
    _, maps, _, _ = lade_eur._lies_datei(datei)
    assert maps[0]["fundstelle"] is None
    assert maps[1]["fundstelle"] == "https://example.invalid/q"


def test_echte_eur_dateien_haben_noch_keine_erfundene_fundstelle():
    """Solange niemand eine Zuordnung belegt hat, darf keine Fundstelle dastehen."""
    for jahr in lade_eur.jahrgaenge():
        _, maps, _, _ = lade_eur._lies_datei(SEED / f"eur_{jahr}.csv")
        for m in maps:
            assert not m["fundstelle"] or ist_echte_fundstelle(m["fundstelle"])


def test_lade_afa_schreibt_optionale_methoden_fundstelle(tmp_path, monkeypatch):
    """Mit zwölfter Spalte landet die Fundstelle in der Tabelle, ohne bleibt sie NULL.
    Danach wird der Originalstand neu geladen."""
    from app.seed import lade_afa

    monkeypatch.setenv("DATABASE_URL", psycopg_url())
    zeilen = (SEED / "afa_stammdaten.csv").read_text(encoding="utf-8").splitlines()
    geaendert = [
        z + ";https://example.invalid/afa" if z.startswith("METHODE;GWG;") else z
        for z in zeilen
    ]
    assert geaendert != zeilen
    kopie = tmp_path / "afa_stammdaten.csv"
    kopie.write_text("\n".join(geaendert) + "\n", encoding="utf-8")
    try:
        monkeypatch.setattr(lade_afa, "CSV_DATEI", kopie)
        lade_afa.main()
        with psycopg.connect(psycopg_url()) as v:
            f = dict(v.execute("SELECT schluessel, fundstelle FROM afa_methode").fetchall())
            ok = dict(v.execute("SELECT schluessel, verifiziert FROM afa_methode").fetchall())
        assert f["GWG"] == "https://example.invalid/afa"
        assert f["LINEAR"] is None
        assert not any(ok.values())
    finally:
        monkeypatch.setattr(lade_afa, "CSV_DATEI", SEED / "afa_stammdaten.csv")
        lade_afa.main()


def test_afa_methoden_in_der_testdatenbank_ohne_erfundene_fundstelle(db):
    rows = db.execute("SELECT schluessel, fundstelle, verifiziert FROM afa_methode").fetchall()
    assert rows
    for _, fundstelle, verifiziert in rows:
        assert verifiziert is False
        assert fundstelle is None or ist_echte_fundstelle(fundstelle)


def test_abzugsregel_csv_hat_in_jeder_zeile_dreizehn_spalten():
    """Ladefehler vom 06.12.2026: Ein unquotiertes Semikolon in
    BEWIRTUNG_MITARBEITER schob alle folgenden Spalten um eins, `fundstelle`
    enthielt einen Satzrest. Jede REGEL-Zeile hat genau 13 Spalten."""
    import csv

    from app.seed import lade_abzugsregel

    with lade_abzugsregel.CSV_DATEI.open(encoding="utf-8") as f:
        zeilen = [
            z
            for z in csv.reader(
                (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
            )
            if z[0] == "REGEL"
        ]
    assert len(zeilen) == 4
    for z in zeilen:
        assert len(z) == 13, (z[1], len(z))

    regeln = {(r["art"], r["gueltig_ab"]): r for r in lade_abzugsregel.lesen()}
    mitarbeiter = regeln[("BEWIRTUNG_MITARBEITER", "2004-01-01")]
    assert "rein betriebliche Bewirtung bleibt voll abziehbar" in mitarbeiter["rechtsgrundlage"]
    assert mitarbeiter["fundstelle"].startswith("abzugsregel.csv, ZU PRÜFEN")
    assert mitarbeiter["erlaeuterung"].startswith("Betriebsveranstaltung")

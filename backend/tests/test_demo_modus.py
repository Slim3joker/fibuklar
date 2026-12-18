"""Die oeffentliche Demo (UMGEBUNG=demo) — und was sie nicht kann.

Die Demo bietet einen Zugang ohne Passwort im offenen Netz. Das ist nur
vertretbar, wenn drei Dinge beweisbar sind:

1. Sie startet nur an einer Datenbank, die als Demo erkennbar ist.
2. Sie sperrt Uploads, Registrierung, regulaere Anmeldung und Agent-Zugang.
3. Das Zuruecksetz-Werkzeug weigert sich ausserhalb einer Demo-Datenbank.

Der Rest ist Gegenprobe: Produktion bleibt Produktion, Entwicklung bleibt
Entwicklung, und gesperrt ist nur, was gesperrt sein soll.
"""
from __future__ import annotations

import importlib

import pytest

from app.core.config import Einstellungen
from app.core.demo import MELDUNG, demo_sperre

DEMO_DB = "postgresql+psycopg://x:y@db/fibuklar_demo"


def _e(**werte) -> Einstellungen:
    grund = dict(
        DATABASE_URL=DEMO_DB,
        FELD_ENCRYPTION_KEY="k",
        SESSION_SECRET="s",
        UMGEBUNG="demo",
        ENTWICKLUNG_DIREKTANMELDUNG="demo-oeffentlich@example.de",
    )
    grund.update(werte)
    return Einstellungen(**grund)


# ---------------------------------------------------------------------------
# 1 — der Start
# ---------------------------------------------------------------------------
def test_demo_startet_an_der_demo_datenbank():
    _e().geheimnisse_pruefen()  # wirft nicht


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://x:y@db/fibuklar",
        "postgresql+psycopg://x:y@db:5433/fibuklar",
        "postgresql+psycopg://x:y@db/buchhaltung",
    ],
)
def test_demo_startet_nicht_an_einer_echten_datenbank(url):
    """Der wichtigste Test der Datei: Eine Demo, die versehentlich an der
    echten Buchfuehrung haengt, bietet dort einen Zugang ohne Passwort."""
    with pytest.raises(RuntimeError, match="demo"):
        _e(DATABASE_URL=url).geheimnisse_pruefen()


def test_demo_erkennt_den_namen_auch_mit_parametern():
    _e(DATABASE_URL=DEMO_DB + "?sslmode=disable").geheimnisse_pruefen()


def test_demo_braucht_geheimnisse():
    with pytest.raises(RuntimeError, match="Geheimnisse"):
        _e(FELD_ENCRYPTION_KEY="").geheimnisse_pruefen()
    with pytest.raises(RuntimeError, match="Geheimnisse"):
        _e(SESSION_SECRET="").geheimnisse_pruefen()


def test_demo_braucht_den_direkteinstieg():
    """Ohne ihn kaeme niemand hinein — und die Regel 'regulaere Anmeldung
    gesperrt' liefe ins Leere."""
    with pytest.raises(RuntimeError, match="ENTWICKLUNG_DIREKTANMELDUNG"):
        _e(ENTWICKLUNG_DIREKTANMELDUNG="").geheimnisse_pruefen()


def test_demo_ist_weder_produktion_noch_entwicklung():
    e = _e()
    assert e.ist_demo
    assert not e.ist_produktion


@pytest.mark.parametrize("umgebung", ["produktion", "production", "prod", "entwicklung", "test"])
def test_nur_demo_ist_demo(umgebung):
    assert not _e(UMGEBUNG=umgebung).ist_demo


def test_produktion_mit_demo_datenbank_bleibt_produktion():
    """Der Datenbankname macht aus Produktion keine Demo: Der Direkteinstieg
    bleibt dort ein Startabbruch."""
    with pytest.raises(RuntimeError, match="ENTWICKLUNG_DIREKTANMELDUNG"):
        _e(UMGEBUNG="produktion").geheimnisse_pruefen()


# ---------------------------------------------------------------------------
# 2 — die Sperren
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "pfad",
    [
        "/api/auth/registrieren",
        "/api/auth/2fa/einrichten",
        "/api/auth/2fa/bestaetigen",
        "/api/auth/anmelden",
        "/api/auth/anmelden/2fa",
        "/api/agent/buchungen/vorschau",
        "/api/agent",
    ],
)
def test_gesperrte_pfade(pfad):
    assert demo_sperre(pfad, "application/json")


@pytest.mark.parametrize(
    "inhaltstyp",
    ["multipart/form-data; boundary=x", "Multipart/Form-Data", "MULTIPART/MIXED"],
)
def test_uploads_sind_gesperrt_auf_jedem_pfad(inhaltstyp):
    assert demo_sperre("/api/belege", inhaltstyp)
    assert demo_sperre("/irgendwas", inhaltstyp)


@pytest.mark.parametrize(
    "pfad",
    [
        "/api/auth/csrf",
        "/api/auth/ich",
        "/api/auth/abmelden",
        "/api/entwicklung/anmeldung",
        "/api/entwicklung/anmelden",
        "/api/gesundheit",
        "/api/buchungen",
        "/api/eur",
    ],
)
def test_alles_andere_bleibt_offen(pfad):
    """Gegenprobe. Eine Sperre, die alles trifft, waere eine kaputte Demo —
    und der Direkteinstieg selbst muss durchkommen."""
    assert not demo_sperre(pfad, "application/json")
    assert not demo_sperre(pfad, None)


def test_meldung_ist_deutsch_und_ohne_einzelheiten():
    assert MELDUNG == "In der Demo nicht verfügbar."


# ---------------------------------------------------------------------------
# 3 — das Zuruecksetzen
# ---------------------------------------------------------------------------
def test_zuruecksetzen_weigert_sich_ausserhalb_einer_demo_datenbank(monkeypatch):
    modul = importlib.import_module("app.wartung.demo_zuruecksetzen")
    monkeypatch.setenv("DATABASE_URL_EIGENTUEMER", "postgresql+psycopg://x:y@db/fibuklar")
    with pytest.raises(SystemExit):
        modul.demo_datenbank_pruefen()


def test_zuruecksetzen_laeuft_an_der_demo_datenbank(monkeypatch):
    modul = importlib.import_module("app.wartung.demo_zuruecksetzen")
    monkeypatch.setenv("DATABASE_URL_EIGENTUEMER", DEMO_DB)
    modul.demo_datenbank_pruefen()  # wirft nicht

"""Test-Konfiguration.

Warum eine eigene Testdatenbank:
Buchungen und Belege sind per Trigger unveraenderbar — es gibt kein DELETE.
Testdaten lassen sich also nicht mehr wegraeumen. Deshalb laufen Tests
grundsaetzlich gegen `fibuklar_test`, nie gegen die Entwicklungsdatenbank.

Das ist kein Umweg, sondern eine Eigenschaft des Produkts: Wenn Aufraeumen
im Test schwerfaellt, ist die Unveraenderbarkeit korrekt umgesetzt.

Die Hilfsfunktionen heissen bewusst NICHT test_*, sonst sammelt pytest sie
als Testfaelle ein.
"""
import os

import pytest


def _lade_env() -> None:
    pfad = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
    if not os.path.exists(pfad):
        return
    with open(pfad, encoding="utf-8") as fh:
        for zeile in fh:
            zeile = zeile.strip()
            if zeile and not zeile.startswith("#") and "=" in zeile:
                schluessel, wert = zeile.split("=", 1)
                os.environ.setdefault(schluessel.strip(), wert.strip())


# Die .env wird beim IMPORT dieser Datei gelesen, nicht erst beim ersten
# Datenbankzugriff. Das ist kein Geschmack, sondern die Reparatur eines
# Fehlers, der zwei Tests dauerhaft rot gehalten hat:
#
# Jedes Testmodul beginnt mit
#     from conftest import sqlalchemy_url
#     os.environ.setdefault("FELD_ENCRYPTION_KEY", "<Testschluessel>")
#     os.environ["DATABASE_URL"] = sqlalchemy_url()
#
# Frueher las `_lade_env` die Datei erst INNERHALB von `sqlalchemy_url()` —
# also nach dem `setdefault`. Der hartkodierte Testschluessel gewann damit
# immer, und `feld_schluessel` in der Testdatenbank traegt den Fingerabdruck
# des Schluessels aus der .env. `test_startpruefung_erkennt_den_unrotierten_
# schluessel` und `test_rotation_ohne_schluesselwechsel_wird_abgewiesen`
# meldeten deshalb `rotation_offen` statt `passt` — ein Fehlalarm, der nach
# einem Befund am Code aussah und keiner war.
#
# Der hartkodierte Schluessel in den Modulen bleibt als Rueckfall fuer eine
# Installation ohne .env. Er soll nur nicht mehr die echte Angabe verdraengen.
_lade_env()


def _basis_url() -> str:
    _lade_env()
    # Reihenfolge mit Absicht: Eine ausdrueckliche TEST_DATABASE_URL gewinnt.
    # Sonst der EIGENTUEMER — Tests legen Daten an, raeumen auf und setzen
    # das Schema; der eingeschraenkte Anwendungsbenutzer aus B-08 kann das
    # nicht und soll es auch nicht koennen. Zuletzt DATABASE_URL, damit eine
    # Installation ohne getrennte Benutzer weiter laeuft.
    url = (
        os.environ.get("TEST_DATABASE_URL")
        or os.environ.get("DATABASE_URL_EIGENTUEMER")
        or os.environ.get("DATABASE_URL")
    )
    if not url:
        pytest.skip("DATABASE_URL nicht gesetzt")
    if not os.environ.get("TEST_DATABASE_URL"):
        # Der Sicherheitsstopp unten bleibt die eigentliche Bremse.
        basis, _, name = url.rpartition("/")
        name = name.split("?")[0]
        if not name.endswith("_test"):
            url = f"{basis}/{name}_test"
    if not url.rstrip("/").endswith("_test"):
        pytest.fail(
            "Sicherheitsstopp: Tests laufen nur gegen eine Datenbank auf '_test', "
            f"nicht gegen {url!r}"
        )
    return url


def psycopg_url() -> str:
    """URL fuer den direkten psycopg-Zugriff (ohne SQLAlchemy-Treiberpraefix)."""
    return _basis_url().replace("postgresql+psycopg://", "postgresql://")


def sqlalchemy_url() -> str:
    """URL fuer SQLAlchemy. Ohne den expliziten Treiber greift SQLAlchemy zu
    psycopg2 — installiert ist aber psycopg 3."""
    url = _basis_url()
    if url.startswith("postgresql+psycopg://"):
        return url
    return url.replace("postgresql://", "postgresql+psycopg://", 1)

"""Was der Code importiert, muss auch installiert werden.

DER ANLASS

Am 01.09.2026 kam ReportLab ins Projekt. Der Commit trug es in
`pyproject.toml` ein und fasste auch `Dockerfile` an — aber nur den Kommentar
ueber die apt-Pakete, mit der zutreffenden Begruendung, dass ReportLab kein
Pango braucht. Die pip-Liste darunter blieb unberuehrt.

Damit stand ReportLab in der einen Liste und nicht in der anderen. Da
`app/services/pdf.py` es auf Modulebene importiert, `berichte.py` das `pdf`
importiert, `api/anlagen.py` das `berichte` importiert und `main.py` den Router
einbindet, konnte das Produktiv-Abbild seine eigene Anwendung nicht mehr
importieren: `uvicorn app.main:app` endete mit ModuleNotFoundError, noch bevor
der erste Aufruf ankam.

Die Gegenrichtung gab es gleichzeitig: `lxml`, `pypdf` und `email-validator`
standen nur im Dockerfile. Ein frisches `pip install -e ".[dev]"` in einem
neuen worktree lieferte also eine Umgebung, in der die E-Rechnung nicht laeuft.

Zwei Listen derselben Sache laufen auseinander. Dieses Projekt hat das
inzwischen viermal gefunden — die Erklaertafel, die Kontenblattzeile, der
Fehlertext in sechzehn Masken, und hier. Das Dockerfile liest die Liste jetzt
mit `tomllib` direkt aus `pyproject.toml`; die zweite Liste ist ersatzlos weg.

Diese Tests halten fest, was danach noch schiefgehen kann.
"""
from __future__ import annotations

import ast
import pathlib
import re
import sys
import tomllib

import pytest

WURZEL = pathlib.Path(__file__).resolve().parents[1]
PYPROJECT = WURZEL / "pyproject.toml"
DOCKERFILE = WURZEL / "Dockerfile"
APP = WURZEL / "app"

# Namen, unter denen ein Paket importiert wird, wenn sie vom Paketnamen
# abweichen. Bewusst als kurze, namentliche Liste und nicht als Regel —
# es sind wenige, und jede Zeile ist nachpruefbar.
IMPORTNAME_ZU_PAKET = {
    "argon2": "argon2-cffi",
    "pydantic_settings": "pydantic-settings",
    # botocore ist kein eigener Eintrag: boto3 bringt es mit.
    "botocore": "boto3",
    "yaml": "pyyaml",
}

# Eigene Pakete des Projekts.
EIGENE = {"app", "alembic", "tests"}


def _deklariert() -> set[str]:
    """Die Paketnamen aus pyproject.toml, klein und ohne Versionsangabe."""
    daten = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    alle = list(daten["project"]["dependencies"])
    for zusatz in daten["project"].get("optional-dependencies", {}).values():
        alle.extend(zusatz)
    namen = set()
    for eintrag in alle:
        # "uvicorn[standard]>=0.32" -> "uvicorn"
        name = re.split(r"[<>=!~\[;]", eintrag, maxsplit=1)[0].strip()
        namen.add(name.lower().replace("_", "-"))
    return namen


def _fremde_importe() -> dict[str, set[str]]:
    """Alle Importe erster Ebene in app/, ohne Standardbibliothek und ohne
    eigene Pakete. Aus dem Syntaxbaum gelesen, nicht per Textsuche — ein
    Import in einem Kommentar oder einer Zeichenkette zaehlt nicht mit."""
    stdlib = set(sys.stdlib_module_names)
    treffer: dict[str, set[str]] = {}
    for datei in APP.rglob("*.py"):
        baum = ast.parse(datei.read_text(encoding="utf-8"))
        for knoten in ast.walk(baum):
            if isinstance(knoten, ast.Import):
                namen = [a.name.split(".")[0] for a in knoten.names]
            elif isinstance(knoten, ast.ImportFrom) and knoten.level == 0 and knoten.module:
                namen = [knoten.module.split(".")[0]]
            else:
                continue
            for name in namen:
                if name in stdlib or name in EIGENE:
                    continue
                treffer.setdefault(name, set()).add(str(datei.relative_to(WURZEL)))
    return treffer


def test_jeder_import_ist_deklariert():
    """Der eigentliche Waechter.

    Wird eine Bibliothek benutzt, ohne sie in `pyproject.toml` einzutragen,
    laeuft es auf dem Rechner des Entwicklers weiter (dort ist sie zufaellig
    installiert) und faellt erst im Abbild um — also dort, wo niemand zusieht.
    """
    deklariert = _deklariert()
    fehlend = {
        name: sorted(dateien)
        for name, dateien in sorted(_fremde_importe().items())
        if IMPORTNAME_ZU_PAKET.get(name, name).lower().replace("_", "-") not in deklariert
    }
    assert fehlend == {}, (
        "Diese Bibliotheken werden importiert, stehen aber in keiner "
        f"Abhaengigkeitsliste: {fehlend}. Eintragen in backend/pyproject.toml "
        "unter [project] dependencies — heisst das Paket anders als der Import, "
        "gehoert der Unterschied zusaetzlich in IMPORTNAME_ZU_PAKET."
    )


def test_reportlab_ist_deklariert():
    """Namentlich, weil genau dieses Paket den Ausfall verursacht hat.

    Der Test darueber faende es ohnehin. Dieser hier steht daneben, damit beim
    Lesen der Datei ohne Umweg klar ist, worum es ging.
    """
    assert "reportlab" in _deklariert()


def test_email_validator_ist_deklariert():
    """Kein direkter Import im Code — und deshalb besonders gefaehrdet.

    `pydantic` braucht es zur Laufzeit fuer `EmailStr`. Der Test darueber kann
    es nicht finden, weil kein `import email_validator` im Quelltext steht.
    Faellt es aus der Liste, startet die Anwendung normal und erst die
    Anmeldung scheitert.
    """
    assert "email-validator" in _deklariert()


def test_das_abbild_fuehrt_keine_zweite_paketliste():
    """Das Dockerfile installiert aus pyproject.toml, nicht aus einer Kopie.

    Eine zweite Liste ist genau der Fehler, den diese Datei behandelt. Sie
    wieder einzufuehren waere leicht — jemand fuegt beim naechsten Paket
    schnell eine pip-Zeile hinzu, statt die Projektdatei zu pflegen.

    Erkannt wird sie an ihrer Form: eine Versionsangabe in Anfuehrungszeichen,
    also `"paket>=1.2"`. Die Anweisung, die aus pyproject liest, enthaelt keine.
    """
    text = DOCKERFILE.read_text(encoding="utf-8")
    # Kommentarzeilen ausklammern: Der Docstring des Dockerfile erklaert den
    # alten Zustand und darf Paketnamen nennen.
    ohne_kommentar = "\n".join(
        z for z in text.splitlines() if not z.lstrip().startswith("#")
    )
    kopien = re.findall(r'"[A-Za-z0-9_.\-]+(?:\[[a-z]+\])?[<>=!~]=[0-9]', ohne_kommentar)
    assert kopien == [], (
        "Das Dockerfile fuehrt wieder eine eigene Paketliste: "
        f"{kopien}. Die Abhaengigkeiten gehoeren ausschliesslich in "
        "backend/pyproject.toml; das Abbild liest sie von dort."
    )
    assert "pyproject.toml" in ohne_kommentar, (
        "Das Dockerfile liest die Abhaengigkeiten nicht mehr aus pyproject.toml."
    )


@pytest.mark.parametrize(
    "modul",
    ["app.main", "app.services.pdf", "app.services.berichte", "app.services.erechnung"],
)
def test_die_module_lassen_sich_importieren(modul):
    """Die Gegenprobe zum eigentlichen Ausfall.

    Der Fehler war kein fehlendes Feature, sondern ein Import, der nicht mehr
    durchlief. Ein Test, der die vier Module anfasst, an denen die Kette hing,
    faengt genau das — unabhaengig davon, welches Paket beim naechsten Mal
    fehlt.
    """
    __import__(modul)

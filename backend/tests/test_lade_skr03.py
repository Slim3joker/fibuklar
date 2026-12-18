"""Tests des SKR03-Kontenstamms.

Der Anlass: Beim Sichtprüfen des Journals stand auf jedem Bildschirm, auf dem
eine Bürobedarfsbuchung vorkam, „Bürobedar f" — mit einem Leerzeichen vor dem
f. Die Suche danach fand 21 Konten mit demselben Muster: ein einzelner
Buchstabe, der bei der Extraktion aus der Quelle von seinem Wort abgetrennt
wurde.

Das ist keine Kosmetik. Kontobezeichnungen liest ein Steuerberater mit, sie
stehen im Journal, auf der Saldenliste und auf jedem Kontenblatt. Ein Stamm,
der offensichtlich fehlerhafte Namen trägt, macht die Zahlen daneben
unglaubwürdig.
"""
from __future__ import annotations

import csv
import io
import pathlib
import re

import pytest

CSV_PFAD = (
    pathlib.Path(__file__).resolve().parents[1] / "app" / "seed" / "skr03_konten.csv"
)


def _konten() -> list[list[str]]:
    roh = CSV_PFAD.read_text(encoding="utf-8")
    return list(csv.reader(io.StringIO(roh)))[1:]


# Ein einzelner Kleinbuchstabe als eigenständiges Wort. Im Deutschen gibt es
# kein solches Wort — jeder Treffer ist ein Extraktionsartefakt.
EINZELBUCHSTABE = re.compile(r"(?<![\w])([a-zäöüß])(?![\w])")


def test_keine_zerbrochenen_woerter_im_kontenstamm():
    """Der Stolperdraht gegen den Rückfall.

    Wird der Kontenstamm neu aus der Quelle erzeugt, kehrt das Artefakt
    zurück, wenn es niemand bemerkt. Dieser Test bemerkt es.

    Sollte der Test rot werden, ist die Reihenfolge: erst prüfen, ob es
    wirklich ein Umbruch ist (ein abgetrennter Buchstabe, der genau ein
    sinnvolles Wort ergibt) — dann in Migration 0019 und in der CSV beheben.
    Ein Wort zu erraten, das mehrdeutig ist, wäre der Fehler, den dieses
    Projekt bekämpft; solche Fälle gehören in `KORREKTUREN.md` unter SEED-01.
    """
    kaputt = []
    for zeile in _konten():
        nummer, bezeichnung = zeile[0], zeile[1]
        for treffer in EINZELBUCHSTABE.finditer(bezeichnung):
            # Abkürzungen mit Punkt sind legitim ("i. V. m.", "z. B.").
            umgebung = bezeichnung[max(0, treffer.start() - 2) : treffer.end() + 2]
            if "." not in umgebung:
                kaputt.append((nummer, bezeichnung))
                break

    assert kaputt == [], (
        f"{len(kaputt)} Kontobezeichnungen tragen einen abgetrennten "
        f"Buchstaben: {kaputt[:5]}"
    )


@pytest.mark.parametrize(
    "nummer,erwartet",
    [
        ("4930", "Bürobedarf"),
        ("0112", "Hof- und Wegebefestigungen"),
        ("2170", "Nicht abziehbare Vorsteuer"),
        ("4240", "Gas, Strom, Wasser"),
        (
            "8906",
            "Verwendung von Gegenständen für Zwecke außerhalb des "
            "Unternehmens ohne USt",
        ),
    ],
)
def test_die_korrigierten_bezeichnungen_stehen_richtig(nummer, erwartet):
    """Fünf der 21 namentlich, damit eine spätere Neuerzeugung nicht
    unbemerkt hinter den Stand zurückfällt."""
    treffer = [z for z in _konten() if z[0] == nummer]
    assert treffer, f"Konto {nummer} fehlt im Stamm"
    assert treffer[0][1] == erwartet


def test_bekannte_artefakte_sind_benannt_und_nicht_geraten():
    """Zwei Artefakte derselben Extraktion bleiben stehen — bewusst.

    Bei 8924 und 8929 klebt ein Bereichsmarker aus der Vorlage am Anfang, bei
    8931 eine Abschnittsüberschrift am Ende. Sie zu korrigieren hieße raten:
    Anders als ein abgetrennter Buchstabe hat ein weggeschnittener Textteil
    keine eindeutige Rückgängigmachung.

    Dieser Test hält den Zustand fest, damit er nicht unbemerkt „aufgeräumt"
    wird — und damit auffällt, wenn jemand ihn behebt, ohne es zu
    dokumentieren. Beide sind in `docs/KORREKTUREN.md` unter SEED-01 vermerkt.
    """
    stamm = {z[0]: z[1] for z in _konten()}
    assert stamm["8924"].startswith("M 8925-8928 "), (
        "Das Artefakt bei 8924 ist verschwunden — wurde es belegt korrigiert? "
        "Dann gehört SEED-01 in KORREKTUREN.md nachgeführt."
    )
    assert stamm["8929"].startswith("M 8930-8938 ")
    assert stamm["8931"].endswith("Erlöskonten Sonstige betriebliche Erträge")

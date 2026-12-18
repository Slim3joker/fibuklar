"""Test der Demo-Daten.

Ein einziger Punkt, aber der wichtigste: Die ausgegebenen Zugangsdaten
muessen funktionieren. Sie taten es einmal nicht — der Benutzer wird direkt
in die Datenbank geschrieben und umgeht damit die Pruefungen der
Registrierung, und die gewaehlte Adresse endete auf ".test". Die Anmeldung
weist eine Domain ohne DNS-Eintrag ab, das Konto entstand trotzdem, und
aufgefallen ist es erst dem Menschen, der sich einloggen wollte.
"""
from __future__ import annotations

import os

import pytest
from pydantic import BaseModel, EmailStr, ValidationError

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.seed import demo_daten  # noqa: E402


class _Anmeldung(BaseModel):
    """Dieselbe Pruefung, die auch die Anmeldung anwendet."""

    email: EmailStr


def test_demo_adresse_besteht_die_pruefung_der_anmeldung():
    """Die Domain der Demo-Adresse muss durch dieselbe Pruefung kommen wie
    jede andere Anmeldung. Sonst entsteht ein Konto, in das niemand hinein
    kommt."""
    adresse = f"demo-abc123@{demo_daten.DEMO_DOMAIN}"
    _Anmeldung(email=adresse)


def test_test_domain_wuerde_abgewiesen():
    """Belegt den urspruenglichen Fehler: '.test' hat keinen DNS-Eintrag und
    wird abgewiesen. Der Test haelt fest, warum die Domain nicht mehr so
    heisst."""
    with pytest.raises(ValidationError):
        _Anmeldung(email="demo-abc123@fibuklar.test")


def test_skript_prueft_die_zugangsdaten_selbst():
    """Wer Zugangsdaten ausgibt, hat sie vorher benutzt. Die Funktion muss
    existieren und im Ablauf aufgerufen werden."""
    import inspect

    assert hasattr(demo_daten, "_anmeldung_pruefen")
    quelle = inspect.getsource(demo_daten.main)
    assert "_anmeldung_pruefen" in quelle, (
        "Die Selbstpruefung wird nicht aufgerufen"
    )
    # Sie muss VOR der Ausgabe stehen — sonst waere die Anleitung schon
    # gedruckt, wenn die Pruefung scheitert.
    assert quelle.index("_anmeldung_pruefen") < quelle.index("ZUGANG")


def test_ohne_testumgebung_passiert_nichts(monkeypatch, capsys):
    """Die Umgebungssperre ist die einzige Absicherung davor, dass dieses
    Skript auf einer Installation mit echten Daten laeuft."""
    monkeypatch.delenv("FIBUKLAR_UMGEBUNG", raising=False)
    with pytest.raises(SystemExit):
        demo_daten.main()


def test_zuruecksetzen_stellt_die_trigger_als_always_wieder_her():
    """Der Rueckweg darf die Haertung aus Migration 0013 nicht zuruecknehmen.

    `zuruecksetzen()` schaltet die Unveraenderbarkeits-Trigger ab, um die
    Demodaten loeschen zu koennen, und schaltet sie danach wieder an. Ein
    schlichtes `ENABLE TRIGGER` stellt sie auf ORIGIN — dann feuern sie im
    Replikationsmodus nicht mehr, und die Datenbank waere wieder manipulierbar.
    Einmal Demodaten zuruecksetzen wuerde genuegen, und aufgefallen waere es
    niemandem.

    Geprueft wird hier am Quelltext. Den Ablauf mit echten Eintraegen und den
    Triggerzustand danach prueft `test_demo_reset.py`.
    """
    import inspect

    quelle = inspect.getsource(demo_daten._demo_loeschen)
    assert "DISABLE TRIGGER" in quelle, "Der Test prueft die falsche Funktion"
    assert "ENABLE ALWAYS TRIGGER" in quelle, (
        "Die Trigger werden nach dem Zuruecksetzen nicht als ALWAYS wiederhergestellt"
    )
    # Kein schlichtes ENABLE mehr — sonst stuende die Haertung wieder auf ORIGIN.
    ohne_always = quelle.replace("ENABLE ALWAYS TRIGGER", "")
    assert "ENABLE TRIGGER" not in ohne_always, (
        "Es gibt noch ein ENABLE TRIGGER ohne ALWAYS"
    )


# ---------------------------------------------------------------------------
# Die Umgebungssperre gehoert in die loeschende Funktion
# ---------------------------------------------------------------------------
class _DatenbankDieNichtsDarf:
    """Eine Sitzung, die jeden Zugriff meldet statt ihn auszufuehren."""

    def __init__(self) -> None:
        self.zugriffe: list[str] = []

    def execute(self, anweisung, *args, **kwargs):  # noqa: ANN001
        self.zugriffe.append(str(anweisung))
        raise AssertionError(
            "zuruecksetzen() hat die Datenbank angefasst, obwohl "
            "FIBUKLAR_UMGEBUNG nicht auf 'test' steht: " + str(anweisung)[:120]
        )

    def commit(self):
        raise AssertionError("zuruecksetzen() hat committet")


def test_zuruecksetzen_ohne_testumgebung_fasst_die_datenbank_nicht_an(monkeypatch):
    """Die Umgebungssperre muss in `zuruecksetzen` stehen, nicht nur in `main`.

    Vorher stand sie ausschliesslich in `main()`. Damit galt sie fuer den
    Skriptaufruf und fuer sonst nichts: Wer das Modul importiert — was diese
    Testdatei selbst tut — und `zuruecksetzen(db)` direkt aufruft, kam an ihr
    vorbei. Der Docstring der Funktion nannte die Sperre trotzdem als eine
    ihrer Bedingungen.

    Was dahinter haengt, ist kein Schoenheitsfehler: `zuruecksetzen` ist der
    einzige Weg im Projekt, auf dem Buchungen wirklich verschwinden. Sie
    schaltet die fuenf Unveraenderbarkeits-Trigger tabellenweit ab und loescht
    danach buchung, buchungsposition, beleg, afa_lauf und audit_log — also
    auch die Spur des Vorgangs. Der einzige Waechter davor war der
    Mandantenname, und ein Name traegt keinen Unveraenderbarkeitstrigger.

    Geprueft wird mit einer Sitzung, die bei jedem Zugriff scheitert: Die
    Sperre muss VOR der ersten Abfrage greifen, nicht irgendwann im Ablauf.
    """
    monkeypatch.delenv("FIBUKLAR_UMGEBUNG", raising=False)
    db = _DatenbankDieNichtsDarf()
    with pytest.raises(demo_daten.NichtInDerTestumgebung):
        demo_daten.zuruecksetzen(db)
    assert db.zugriffe == [], "Es gab einen Datenbankzugriff vor der Sperre"


def test_zuruecksetzen_prueft_die_umgebung_als_erste_anweisung(monkeypatch):
    """Stolperdraht am Quelltext: Die Sperre steht in der ersten Zeile des
    Rumpfes. Verschiebt sie jemand hinter die erste Abfrage, ist der Test
    oben zwar weiter gruen — die Sperre kaeme aber zu spaet, sobald jemand
    davor eine Anweisung einfuegt."""
    import inspect

    quelle = inspect.getsource(demo_daten.zuruecksetzen)
    zeilen = [z.strip() for z in quelle.splitlines()]
    ende_docstring = max(i for i, z in enumerate(zeilen) if z.endswith('"""'))
    erste = next(z for z in zeilen[ende_docstring + 1:] if z)
    assert erste.startswith("testumgebung_verlangen("), (
        f"Erste Anweisung ist nicht die Umgebungssperre, sondern: {erste}"
    )


def test_die_umgebungssperre_wird_auch_von_main_benutzt():
    """Es darf nur eine Sperre geben. Zwei getrennte Pruefungen driften
    auseinander — genau so ist der Befund ueberhaupt entstanden."""
    import inspect

    quelle = inspect.getsource(demo_daten.main)
    assert "testumgebung_verlangen" in quelle
    # Der Name darf im Hinweistext vorkommen — die Variable ein zweites Mal
    # selbst auszulesen ist die Doppelung, die auseinanderdriftet.
    assert "os.environ" not in quelle, (
        "main() liest die Umgebungsvariable ein zweites Mal selbst aus"
    )

"""Tests des Steuerschluessel-Laders.

Der Lader ist die Stelle, an der die wichtigste Projektregel technisch greift:
Kontonummern und Buchungsschluessel werden nie aus dem Gedaechtnis gesetzt,
sondern belegt — oder als unverifiziert gekennzeichnet. Seine Pruefungen sind
deshalb kein Beiwerk, sondern der Grund, warum es ihn gibt.

Geprueft wird ohne Datenbank: Die Pruefungen sind reine Funktionen ueber den
gelesenen CSV-Zeilen. Das ist Absicht — sie muessen laufen, *bevor* etwas
geschrieben wird.
"""
from __future__ import annotations

from pathlib import Path

from app.seed.lade_steuerschluessel import csv_lesen, pruefe_konsistenz, pruefe_zeile

SEED = Path(__file__).resolve().parents[1] / "app" / "seed"


def _zeile(**abweichend) -> dict:
    daten = {
        "schluessel": "9",
        "bezeichnung": "Abziehbare Vorsteuer 19 %",
        "art": "VST",
        "steuersatz": "19.00",
        "konto_steuer": "1576",
        "konto_gegen": "",
        "vorsteuerabzug": "true",
        "ustva_kz_bemessung": "",
        "ustva_kz_steuer": "66",
        "rechtsgrundlage": "§ 15 Abs. 1 S. 1 Nr. 1 UStG",
        "gueltig_ab": "2020-01-01",
        "verifiziert": "true",
        "quelle": "Test",
    }
    daten.update(abweichend)
    return daten


# ---------------------------------------------------------------------------
# Die echten Stammdaten
# ---------------------------------------------------------------------------
def test_die_verifizierte_datei_ist_in_sich_stimmig():
    """Was ausgeliefert wird, muss die eigenen Pruefungen bestehen."""
    zeilen = csv_lesen(SEED / "steuerschluessel_verifiziert.csv")
    assert zeilen, "Die verifizierte Datei ist leer"
    assert [b for b in (pruefe_zeile(r) for r in zeilen) if b] == []
    assert pruefe_konsistenz(zeilen) == []


def test_die_offene_vorlage_ist_nirgends_verifiziert():
    """Keine Zeile der Vorlage darf sich selbst fuer geprueft erklaeren.

    Der Test hiess frueher „ist noch nicht ausgefuellt" und verlangte, dass
    KEINE Zeile eine Schluesselnummer traegt. Das ist seit dem 22.09.2026
    ueberholt: Die § 13b-Zeilen tragen einen hauseigenen Schluessel (FK-…),
    damit sie ueberhaupt buchbar sind — ohne sie konnte die App keine
    Google-, Meta- oder AWS-Rechnung erfassen.

    Was die Regel dahinter schuetzt, gilt unveraendert und wird hier gepruen:
    **verifiziert bleibt false**, bis jemand die Zeile in der Kanzlei gegen
    DATEV gestellt hat. Eine ausgefuellte Zeile ist ein Entwurf, kein Beleg —
    die App kennzeichnet sie beim Buchen und schlaegt sie nicht automatisch
    vor.
    """
    zeilen = csv_lesen(SEED / "steuerschluessel_offen.csv")
    assert zeilen, "Die Vorlage ist leer oder der Kommentarkopf wird nicht uebersprungen"
    assert all(r["verifiziert"].strip().lower() != "true" for r in zeilen), (
        "Eine Zeile der Vorlage steht auf verifiziert = true. Was in der "
        "Kanzlei geprueft wurde, gehoert in die verifizierte Datei."
    )


def test_hauseigene_schluessel_sind_als_solche_erkennbar():
    """Ein Platzhalter darf nicht wie eine DATEV-Nummer aussehen.

    Die geprueften DATEV-Schluesselverzeichnisse fuehren fuer § 13b keine
    Nummern, die dieses Projekt belegen koennte. Eine zweistellige Zahl
    hinzuschreiben waere die gefaehrlichere Loesung — sie saehe richtig aus.
    Das Praefix FK- macht den Platzhalter auf einen Blick kenntlich.
    """
    zeilen = csv_lesen(SEED / "steuerschluessel_offen.csv")
    gefuellt = [r for r in zeilen if r["schluessel"].strip()]
    assert gefuellt, "Keine einzige Zeile ist ausgefuellt — § 13b waere unbuchbar"
    assert all(r["schluessel"].strip().startswith("FK-") for r in gefuellt), (
        "Ein Schluessel in der offenen Vorlage sieht aus wie eine DATEV-Nummer, "
        "ist aber keine."
    )
    # Und umgekehrt: kein FK-Schluessel in der geprueften Datei.
    geprueft = csv_lesen(SEED / "steuerschluessel_verifiziert.csv")
    assert all(not r["schluessel"].strip().startswith("FK-") for r in geprueft)


def test_kommentarkopf_wird_uebersprungen():
    """Die Vorlage beginnt mit einer Anleitung in #-Zeilen."""
    roh = (SEED / "steuerschluessel_offen.csv").read_text(encoding="utf-8")
    assert roh.startswith("#"), "Die Anleitung im Dateikopf fehlt"
    zeilen = csv_lesen(SEED / "steuerschluessel_offen.csv")
    assert "art" in zeilen[0], "Die Kopfzeile wurde nicht als Spaltennamen erkannt"


# ---------------------------------------------------------------------------
# Die Zeilenpruefung
# ---------------------------------------------------------------------------
def test_verifizierter_schluessel_ohne_steuerkonto_wird_beanstandet():
    """Verifiziert heisst: wird automatisch vorgeschlagen. Ohne Steuerkonto
    scheitert die Buchung dann erst beim Speichern."""
    beanstandung = pruefe_zeile(_zeile(konto_steuer=""))
    assert beanstandung and "kein Steuerkonto" in beanstandung


def test_unverifizierter_schluessel_darf_unvollstaendig_sein():
    """Der ganze Sinn der Vorlage: erfassen duerfen, bevor alles belegt ist."""
    assert pruefe_zeile(_zeile(verifiziert="false", konto_steuer="")) is None


def test_reverse_charge_braucht_ein_gegenkonto():
    beanstandung = pruefe_zeile(
        _zeile(art="REVERSE_CHARGE", konto_steuer="1577", konto_gegen="")
    )
    assert beanstandung and "Gegenkonto" in beanstandung


def test_steuerfrei_braucht_kein_steuerkonto():
    """Ein steuerfreier Umsatz hat keine Steuer, die auf ein Konto koennte."""
    assert pruefe_zeile(_zeile(art="STEUERFREI", steuersatz="0.00", konto_steuer="")) is None


def test_fehlende_rechtsgrundlage_wird_beanstandet():
    beanstandung = pruefe_zeile(_zeile(rechtsgrundlage=""))
    assert beanstandung and "Rechtsgrundlage" in beanstandung


# ---------------------------------------------------------------------------
# Die Konsistenzpruefung — der Befund des Spec-Reviews
# ---------------------------------------------------------------------------
def test_ein_konto_mit_zwei_steuersaetzen_wird_erkannt():
    """Der schwerste Befund des Spec-Reviews, nachgestellt.

    Die urspruengliche Tabelle legte die 7-%-Umsatzsteuer auf Konto 1776 —
    das ist die 19-%-Umsatzsteuer. Haette man das gebaut, waeren bei jedem
    Mandanten mit ermaessigten Umsaetzen saemtliche Voranmeldungen falsch
    gewesen, unbemerkt bis zur Betriebspruefung.
    """
    zeilen = [
        _zeile(schluessel="3", art="UST", steuersatz="19.00", konto_steuer="1776"),
        _zeile(schluessel="2", art="UST", steuersatz="7.00", konto_steuer="1776"),
    ]
    beanstandungen = pruefe_konsistenz(zeilen)
    assert any("1776" in b for b in beanstandungen)
    assert any("7" in b and "19" in b for b in beanstandungen)


def test_zwei_vorsteuerschluessel_zum_selben_satz_werden_erkannt():
    """Sonst waehlt der E-Rechnungs-Vorschlag willkuerlich einen davon."""
    zeilen = [
        _zeile(schluessel="9", konto_steuer="1576"),
        _zeile(schluessel="99", konto_steuer="1576"),
    ]
    beanstandungen = pruefe_konsistenz(zeilen)
    assert any("VST" in b and "9" in b and "99" in b for b in beanstandungen)


def test_mehrere_reverse_charge_schluessel_zum_selben_satz_sind_erlaubt():
    """Die Gegenprobe, und sie ist fachlich zwingend.

    § 13b UStG kennt zum Regelsatz mehrere Tatbestaende — Bauleistung,
    Gebaeudereinigung, Schrott, Mobilfunk — mit verschiedenen
    UStVA-Kennziffern. Waere die Eindeutigkeitsregel auch hier scharf
    geschaltet, liesse sich die Vorlage nach dem Ausfuellen nie laden, und der
    dokumentierte Weg fuer neue Schluessel waere wieder zu.
    """
    zeilen = [
        _zeile(schluessel="94", art="REVERSE_CHARGE", konto_steuer="1577",
               konto_gegen="1787", ustva_kz_bemessung="46"),
        _zeile(schluessel="95", art="REVERSE_CHARGE", konto_steuer="1577",
               konto_gegen="1787", ustva_kz_bemessung="84"),
    ]
    assert pruefe_konsistenz(zeilen) == []

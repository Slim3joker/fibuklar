"""Tests der PDF-Ausgabe.

Zwei Ebenen, und die zweite ist die wichtigere.

`pdf.py` wird als Werkzeug geprüft: Formatierung, Seitenzählung, Sonderzeichen.
Das sind Handwerksfehler — sie fallen sofort auf.

`berichte.py` wird darauf geprüft, ob der **Vorbehalt** im Dokument steht. Das
ist kein Handwerk, sondern die Projektregel: Ein PDF sieht amtlich aus, und
genau deshalb ist es der gefährlichste Ort für eine unbelegte Zahl. Wer eine
Bildschirmtabelle mit Warnhinweis sieht, liest den Hinweis; wer ein PDF
ausdruckt und einreicht, sieht nur noch das Papier. Die Zeilennummern der
Anlage EÜR sind bis heute nicht gegen das amtliche Formular geprüft — steht
das nicht auf dem Ausdruck, ist der Ausdruck gefährlicher als gar keiner.
"""
from __future__ import annotations

import io
import os
from datetime import date, datetime
from decimal import Decimal

import pypdf
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import berichte  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import pdf  # noqa: E402

FEST = datetime(2026, 8, 31, 12, 0)


def text_von(roh: bytes) -> str:
    leser = pypdf.PdfReader(io.BytesIO(roh))
    return "\n".join(s.extract_text() for s in leser.pages)


def seiten(roh: bytes) -> int:
    return len(pypdf.PdfReader(io.BytesIO(roh)).pages)


# ---------------------------------------------------------------------------
# Zahlen und Datum
# ---------------------------------------------------------------------------
def test_betrag_wird_deutsch_geschrieben():
    assert pdf.betrag("1234.5") == "1.234,50"
    assert pdf.betrag("1234567.89") == "1.234.567,89"
    assert pdf.betrag("-1234.56") == "-1.234,56"
    assert pdf.betrag("0") == "0,00"
    assert pdf.betrag(Decimal("42")) == "42,00"


def test_leerer_betrag_bleibt_leer():
    """Eine leere Zelle ist eine Aussage, eine 0,00 ist eine andere.

    Im Vorjahresvergleich der BWA heisst leer „es gab kein Vorjahr" und 0,00
    heisst „das Vorjahr war null". Wer das gleichsetzt, erfindet eine Zahl.
    """
    assert pdf.betrag(None) == ""
    assert pdf.betrag("") == ""


def test_betrag_rundet_kaufmaennisch():
    """Pythons Voreinstellung rundet 0,005 auf 0,00 (zur geraden Zahl).

    Im Steuerrecht wird kaufmaennisch gerundet. Der Unterschied ist ein Cent
    und faellt genau dann auf, wenn die Summe im PDF nicht zur Summe auf dem
    Bildschirm passt — und dann sucht jemand lange.
    """
    assert pdf.betrag("0.005") == "0,01"
    assert pdf.betrag("0.015") == "0,02"


def test_datum_wird_deutsch_geschrieben():
    assert pdf.datum("2026-03-15") == "15.03.2026"
    assert pdf.datum(None) == ""


# ---------------------------------------------------------------------------
# Das Dokument
# ---------------------------------------------------------------------------
def _probe(**abweichend) -> pdf.Auswertung:
    daten = {
        "titel": "Probebericht",
        "mandant": "Musterbetrieb",
        "zeitraum": "Wirtschaftsjahr 2026",
        "tabellen": [
            pdf.Tabelle(
                spalten=[pdf.Spalte("Konto", 0.3), pdf.Spalte("Betrag", 0.7, rechts=True)],
                zeilen=[["4980", "119,00"]],
            )
        ],
    }
    daten.update(abweichend)
    return pdf.Auswertung(**daten)


def test_vorbehalt_steht_sichtbar_im_dokument():
    roh = pdf.rendern(
        _probe(unverifiziert_wegen=["Die Zeilennummern sind nicht geprüft."]),
        erstellt_am=FEST,
    )
    inhalt = text_von(roh)
    assert "ungeprüfte Angaben" in inhalt
    assert "Die Zeilennummern sind nicht geprüft." in inhalt
    # Ohne den Zeilenumbruch: Der Satz bricht im Satzspiegel um.
    assert "Ein Ausdruck sieht verbindlich" in inhalt


def test_ohne_vorbehalt_kein_kasten():
    """Die Gegenprobe. Erschiene der Kasten immer, wäre er Dekoration —
    und der Nutzer würde ihn nach dem dritten Bericht nicht mehr lesen."""
    inhalt = text_von(pdf.rendern(_probe(), erstellt_am=FEST))
    assert "ungeprüfte Angaben" not in inhalt


def test_umlaute_ueberstehen_den_satz():
    """Helvetica ist eine Standardschrift ohne Einbettung. Wenn die Kodierung
    nicht stimmt, steht im Bericht „Grsse" statt „Größe"."""
    roh = pdf.rendern(
        _probe(titel="Größe, Übersicht und Straße", mandant="Müller & Söhne"),
        erstellt_am=FEST,
    )
    inhalt = text_von(roh)
    assert "Größe" in inhalt and "Übersicht" in inhalt and "Straße" in inhalt


def test_kaufmaennisches_und_spitze_klammern_brechen_nichts():
    """Absätze werden als Mini-HTML gelesen. Ein Kontoname mit `&` oder `<`
    würde den Satz ohne Maskierung mit einer Ausnahme abbrechen — und der
    SKR03 enthält beides."""
    roh = pdf.rendern(
        _probe(
            tabellen=[
                pdf.Tabelle(
                    spalten=[pdf.Spalte("Bezeichnung", 1.0)],
                    zeilen=[["Müller & Co. <Zweigstelle>"]],
                )
            ]
        ),
        erstellt_am=FEST,
    )
    assert "Müller & Co. <Zweigstelle>" in text_von(roh)


def test_jede_seite_nennt_die_gesamtzahl():
    """„Seite 3 von 7" statt „3": Bei einem Beleg muss erkennbar sein, ob eine
    Seite fehlt. Das ist der Grund, warum Behörden auf dieser Form bestehen."""
    viele = pdf.Tabelle(
        spalten=[pdf.Spalte("Konto", 0.5), pdf.Spalte("Betrag", 0.5, rechts=True)],
        zeilen=[[f"49{i:02d}", pdf.betrag(f"{i}.50")] for i in range(120)],
    )
    roh = pdf.rendern(_probe(tabellen=[viele]), erstellt_am=FEST)
    anzahl = seiten(roh)
    assert anzahl > 1, "Der Test prüft nichts, wenn alles auf eine Seite passt"

    leser = pypdf.PdfReader(io.BytesIO(roh))
    for nr, seite in enumerate(leser.pages, start=1):
        assert f"Seite {nr} von {anzahl}" in seite.extract_text()


def test_ab_seite_zwei_steht_der_titel_in_der_kopfzeile():
    """Wer Seite 4 aus der Hand legt und wieder aufnimmt, muss sehen, wozu sie
    gehört."""
    viele = pdf.Tabelle(
        spalten=[pdf.Spalte("Konto", 1.0)],
        zeilen=[[f"Zeile {i}"] for i in range(120)],
    )
    leser = pypdf.PdfReader(
        io.BytesIO(pdf.rendern(_probe(tabellen=[viele]), erstellt_am=FEST))
    )
    assert len(leser.pages) > 1
    # Die laufende Kopfzeile wird im zweiten Durchgang auf die fertige Seite
    # gezeichnet und steht deshalb nicht am Anfang des Inhaltsstroms.
    zweite = leser.pages[1].extract_text()
    assert "Probebericht" in zweite and "Musterbetrieb" in zweite
    # Auf Seite 2 steht der Titel nur in der Kopfzeile — im Inhalt selbst
    # kommen ausschliesslich Datenzeilen vor.
    datenzeilen = [z for z in zweite.splitlines() if z.startswith("Zeile ")]
    assert datenzeilen, "Seite 2 sollte Tabellenzeilen tragen"
    assert all("Probebericht" not in z for z in datenzeilen)


def test_tabellenkopf_wiederholt_sich_auf_folgeseiten():
    """Eine Zahlenspalte ohne Überschrift ist auf Seite 5 nicht mehr lesbar."""
    viele = pdf.Tabelle(
        spalten=[pdf.Spalte("Kontonummer", 0.5), pdf.Spalte("Kontostand", 0.5, rechts=True)],
        zeilen=[[f"49{i:02d}", pdf.betrag(f"{i}.00")] for i in range(120)],
    )
    leser = pypdf.PdfReader(
        io.BytesIO(pdf.rendern(_probe(tabellen=[viele]), erstellt_am=FEST))
    )
    for seite in leser.pages:
        assert "Kontonummer" in seite.extract_text()


def test_erstellungszeitpunkt_steht_auf_jeder_seite():
    roh = pdf.rendern(_probe(), erstellt_am=FEST)
    assert "31.08.2026 um 12:00" in text_von(roh)
    assert "Keine Steuerberatung" in text_von(roh)


# ---------------------------------------------------------------------------
# Die Berichte
# ---------------------------------------------------------------------------
@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
        s.commit()
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def mandant(db):
    """Ein Mandant mit einer Buchung im Jahr 2025 — dem Jahrgang, für den
    eine EÜR-Zuordnung hinterlegt ist."""
    email = f"bericht-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Berichtsbetrieb", None, 2025)
    buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4980",
        haben_konto="1200",
        brutto=Decimal("119.00"),
        steuerschluessel="9",
        datum=date(2025, 6, 15),
        buchungstext="Bürobedarf für den Bericht",
    )
    db.commit()
    return benutzer_id, mandant_id


def test_anlage_eur_traegt_den_vorbehalt_zu_den_zeilennummern(db, mandant):
    """Der wichtigste Test dieser Datei.

    Seit dem 25.09.2026 sind die Zeilennummern 2025 gegen den amtlichen
    Vordruck geprüft — die Zuordnung der Konten zu den Zeilen aber nicht. Wer
    dieses PDF ausdruckt und die Zahlen in ELSTER überträgt, muss das sehen.
    Steht der Vorbehalt nicht auf dem Papier, ist das PDF schädlicher als seine
    Abwesenheit: Es sähe geprüft aus.
    """
    _, mandant_id = mandant
    inhalt = text_von(berichte.anlage_eur(db, mandant_id, 2025))

    assert "Anlage EÜR 2025" in inhalt
    assert "ungeprüfte Angaben" in inhalt
    assert "NICHT gegen DATEV" in inhalt, "Der Vorbehalt zur Kontenzuordnung fehlt"
    assert "ELSTER" in inhalt, "Der Vorbehalt muss sagen, wofür er gilt"
    # Die Spalte „nicht abziehbar" der Zeilen 62 bis 67 steht wie im Vordruck.
    assert "nicht abziehbar" in inhalt
    # Die Kontrollrechnung gehört ins Dokument: Sie ist der einzige Hinweis
    # darauf, ob die Zuordnung vollständig war.
    assert "Kontrollrechnung" in inhalt


def test_saldenliste_zeigt_summen_und_geht_auf(db, mandant):
    _, mandant_id = mandant
    inhalt = text_von(berichte.saldenliste(db, mandant_id, 2025))

    assert "Summen- und Saldenliste" in inhalt
    assert "Berichtsbetrieb" in inhalt
    assert "4980" in inhalt and "1200" in inhalt
    assert "119,00" in inhalt
    # Geht der Satz auf, darf kein Vorbehalt erscheinen.
    assert "ungeprüfte Angaben" not in inhalt


def test_kontenblatt_zeigt_die_bewegung(db, mandant):
    _, mandant_id = mandant
    inhalt = text_von(berichte.kontenblatt(db, mandant_id, "1200", 2025))

    assert "Kontenblatt 1200" in inhalt
    assert "Bürobedarf für den Bericht" in inhalt
    assert "15.06.2025" in inhalt
    assert "119,00" in inhalt
    assert "Stornobuchung" in inhalt, "Der GoBD-Hinweis gehört auf das Kontenblatt"


def test_anlagenverzeichnis_nennt_die_rechtsgrundlage(db, mandant):
    """§ 4 Abs. 3 Satz 5 EStG ist der Grund, warum es dieses Dokument gibt.
    Ein Verzeichnis ohne Rechtsgrundlage ist eine Liste."""
    _, mandant_id = mandant
    inhalt = text_von(berichte.anlagenverzeichnis(db, mandant_id))

    assert "Anlagenverzeichnis" in inhalt
    assert "AVEÜR" in inhalt
    assert "§ 4 Abs. 3 Satz 5 EStG" in inhalt


def test_bwa_laesst_sich_erzeugen(db, mandant):
    _, mandant_id = mandant
    inhalt = text_von(berichte.bwa(db, mandant_id, 2025, 6))
    assert "Betriebswirtschaftliche Auswertung" in inhalt
    assert "Berichtsbetrieb" in inhalt


def test_es_gibt_keinen_ustva_bericht():
    """KORREKTUREN.md (GOBD-08) koppelt das UStVA-PDF an die Festschreibung
    des Zeitraums. Die Tabelle `festschreibung` gibt es noch nicht.

    Ein UStVA-PDF jetzt auszuliefern hiesse, ein Dokument zum Abschreiben in
    die Hand zu geben, das auf noch änderbaren Zahlen beruht — genau das, was
    der Befund verhindern soll. Dieser Test hält die Lücke offen, damit sie
    nicht aus Versehen geschlossen wird, bevor die Festschreibung steht.
    """
    assert not hasattr(berichte, "ustva"), (
        "Ein UStVA-PDF darf erst entstehen, wenn der Zeitraum festgeschrieben "
        "werden kann (KORREKTUREN.md, Befund GOBD-08)"
    )


def test_aufzaehlungszeichen_ist_in_der_schrift_vorhanden():
    """Der Bullet U+2022 fehlt in der Kodierung der Standardschriften.

    Gesetzt wurde er trotzdem — im PDF stand dann ein Kästchen statt eines
    Aufzählungszeichens. Das ist kein Schönheitsfehler an beliebiger Stelle:
    Es trifft die Liste im Vorbehaltskasten, also genau den Text, der ernst
    genommen werden soll.
    """
    roh = pdf.rendern(
        _probe(unverifiziert_wegen=["Ein Grund"], hinweise=["Ein Hinweis"]),
        erstellt_am=FEST,
    )
    inhalt = text_von(roh)
    assert "" not in inhalt, "Ein Zeichen fehlt in der Schrift"
    assert "– Ein Grund" in inhalt
    assert "– Ein Hinweis" in inhalt

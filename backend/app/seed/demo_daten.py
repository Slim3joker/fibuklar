"""Legt einen Demo-Mandanten mit einem vollstaendigen Geschaeftsjahr an.

Zweck: Die Anwendung mit Zahlen fuellen, damit man sie ansehen kann, ohne
vorher hundert Buchungen zu tippen. Zwei Jahre, weil die BWA sonst keine
Vorjahresspalte hat und die Anlagenbuchhaltung keine zweite Abschreibung.

AUSDRUECKLICH NUR FUER DIE TESTUMGEBUNG. Die Daten sind frei erfunden, das
Passwort steht im Klartext auf dem Bildschirm, und der zweite Faktor wird
mit ausgegeben. Auf einer Installation mit echten Mandantendaten hat dieses
Skript nichts zu suchen — es weigert sich deshalb, wenn FIBUKLAR_UMGEBUNG
nicht auf 'test' steht.

Aufruf:  python app/seed/demo_daten.py
         python app/seed/demo_daten.py --zuruecksetzen   (loescht alte Demo-Daten)
"""
from __future__ import annotations

import os
import secrets
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

# Aufruf als Skript: das Wurzelverzeichnis muss in den Suchpfad, sonst
# findet Python das Paket app nicht.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


DEMO_PRAEFIX = "Demo — "

# NICHT ".test", so naheliegend das waere: Die Anmeldung prueft die Adresse
# mit email-validator, und der weist eine Domain ohne DNS-Eintrag ab. Der
# Demo-Benutzer wird hier direkt in die Datenbank geschrieben und umgeht
# diese Pruefung — das Konto entstand, war aber nicht anmeldbar.
# "example.de" ist nach RFC 2606 fuer genau diesen Zweck reserviert und wird
# angenommen.
DEMO_DOMAIN = "example.de"


def demo_email() -> str | None:
    """Die feste Adresse des Demo-Kontos — None, wenn keine vorgegeben ist.

    DEMO_KENNUNG ist gesetzt, wo die Adresse bekannt sein muss: Die
    oeffentliche Demo meldet ueber ENTWICKLUNG_DIREKTANMELDUNG an genau dieses
    Konto an und setzt sich nachts neu auf. Ohne Vorgabe ist sie zufaellig.
    """
    kennung = os.environ.get("DEMO_KENNUNG")
    return f"demo-{kennung}@{DEMO_DOMAIN}" if kennung else None


class NichtInDerTestumgebung(RuntimeError):
    """Der Aufruf haette echte Daten anfassen koennen und wurde abgewiesen."""


def testumgebung_verlangen(zweck: str) -> None:
    """Bricht ab, wenn FIBUKLAR_UMGEBUNG nicht auf 'test' steht.

    Warum das eine eigene Funktion ist und nicht eine Zeile in main():

    Die Sperre stand urspruenglich nur in main(). Damit galt sie fuer den
    Skriptaufruf und fuer sonst nichts — wer das Modul importiert und
    `zuruecksetzen(db)` direkt aufruft, kam an ihr vorbei. Genau das tut die
    Testsuite bereits, und der Docstring von `zuruecksetzen` versprach
    trotzdem, die Umgebungssperre sei eine seiner drei Bedingungen.

    Dahinter haengt kein Schoenheitsfehler, sondern der einzige Weg im
    Projekt, auf dem Buchungen wirklich verschwinden: `zuruecksetzen`
    schaltet die Unveraenderbarkeits-Trigger (Liste TRIGGER) tabellenweit ab
    und loescht danach buchung, buchungsposition, beleg, afa_lauf — und
    audit_log, also auch die Spur des Vorgangs. Der einzige Waechter davor
    war der Mandantenname. Ein Name ist ein Feld ohne
    Unveraenderbarkeitstrigger; wer ihn setzen kann, haette sich die
    Loeschung selbst freigeschaltet.

    Die Umgebungsvariable ist kein starker Riegel, aber sie ist der Riegel,
    den die Dokumentation zusagt — und sie gehoert dorthin, wo geloescht
    wird, nicht in den Aufrufer.
    """
    if os.environ.get("FIBUKLAR_UMGEBUNG") != "test":
        raise NichtInDerTestumgebung(
            f"{zweck} laeuft nur, wenn FIBUKLAR_UMGEBUNG=test gesetzt ist. "
            "Auf einer Installation mit echten Mandantendaten waere das ein "
            "Verstoss gegen die Unveraenderbarkeit (§ 146 Abs. 4 AO)."
        )


def _lade_env() -> str:
    pfad = Path(__file__).resolve().parents[2] / ".env"
    if pfad.exists():
        for zeile in pfad.read_text(encoding="utf-8").splitlines():
            zeile = zeile.strip()
            if zeile and not zeile.startswith("#") and "=" in zeile:
                k, v = zeile.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    # B-08: Das Zuruecksetzen schaltet die Unveraenderbarkeits-Trigger ab
    # (`ALTER TABLE ... DISABLE TRIGGER`), und das darf nur der Eigentuemer.
    # Als eingeschraenkter Anwendungsbenutzer scheitert es mit „must be owner
    # of table buchung" — was richtig ist: Dieses Werkzeug gehoert nicht in
    # die Haende der laufenden Anwendung.
    url = os.environ.get("DATABASE_URL_EIGENTUEMER") or os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL_EIGENTUEMER oder DATABASE_URL fehlt.", file=sys.stderr)
        raise SystemExit(1)
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


# ---------------------------------------------------------------------------
# Das erfundene Geschaeftsjahr
# ---------------------------------------------------------------------------
# Ein kleines Medienbuero: ueberwiegend Dienstleistung zu 19 %, dazu ein
# bisschen Druckerzeugnisse zu 7 % und etwas Wareneinkauf. Die Betraege sind
# so gewaehlt, dass die BWA lesbar wird — ein Rohertrag um die 80 %, ein
# Betriebsergebnis, das die Kosten sichtbar traegt.
#
# Aufbau je Eintrag: (Monat, Tag, Soll, Haben, Brutto, Schluessel, Text)
def _jahr(jahr: int, faktor: Decimal, bis_monat: int = 12) -> list[tuple]:
    """Erzeugt ein Jahr. `faktor` skaliert alles, damit sich die Jahre
    unterscheiden und der Vorjahresvergleich etwas zeigt."""

    def b(wert: str) -> str:
        return str((Decimal(wert) * faktor).quantize(Decimal("0.01")))

    eintraege: list[tuple] = []

    # Umsaetze: zwei groessere Projektrechnungen im Quartal, dazwischen
    # kleinere Auftraege. Die Schwankung ist Absicht — ein Dashboard mit
    # zwoelfmal demselben Betrag sieht nach Testdaten aus.
    projekte = [
        (1, 12, "8330.00", "Projekt Website Relaunch — Kunde Meier"),
        (2, 9, "4165.00", "Redaktionspauschale Februar — Kunde Wagner"),
        (2, 24, "2856.00", "Fotoproduktion — Kunde Meier"),
        (3, 11, "9520.00", "Kampagne Frühjahr — Kunde Schulz"),
        (4, 8, "3570.00", "Redaktionspauschale April — Kunde Wagner"),
        (4, 22, "5950.00", "Broschüre Produktlinie — Kunde Meier"),
        (5, 14, "7140.00", "Messeauftritt Gestaltung — Kunde Schulz"),
        (6, 3, "4165.00", "Redaktionspauschale Juni — Kunde Wagner"),
        (6, 27, "11305.00", "Relaunch Onlineshop — Kunde Bergmann"),
        (7, 15, "3332.00", "Anzeigenserie — Kunde Meier"),
        (8, 5, "6545.00", "Imagefilm Konzept — Kunde Schulz"),
        (9, 18, "4760.00", "Redaktionspauschale September"),
        (10, 7, "8925.00", "Geschäftsbericht Layout — Kunde Bergmann"),
        (11, 12, "5355.00", "Kampagne Weihnachten — Kunde Meier"),
        (12, 4, "7735.00", "Jahresabschlussprojekt — Kunde Schulz"),
    ]
    for monat, tag, betrag, txt in projekte:
        if monat > bis_monat:
            continue
        eintraege.append((monat, tag, "1200", "8400", b(betrag), "3", txt))

    # Druckerzeugnisse zu 7 % — damit die UStVA und die BWA nicht nur einen
    # Steuersatz kennen.
    for monat, tag, betrag in ((3, 20, "856.00"), (7, 8, "642.00"), (11, 19, "1070.00")):
        if monat <= bis_monat:
            eintraege.append(
                (monat, tag, "1200", "8300", b(betrag), "2", "Verkauf Bildbände")
            )

    # Wareneinkauf zum Weiterverkauf
    for monat, tag, betrag in ((2, 15, "1904.00"), (6, 10, "2618.00"), (10, 21, "2261.00")):
        if monat <= bis_monat:
            eintraege.append(
                (monat, tag, "3400", "1200", b(betrag), "9", "Wareneinkauf Druckerei")
            )

    # Laufende Kosten, jeden Monat
    for monat in range(1, bis_monat + 1):
        eintraege.append(
            (monat, 1, "4210", "1200", b("1011.50"), "9", f"Büromiete {monat:02d}/{jahr}")
        )
        eintraege.append(
            (monat, 5, "4920", "1200", b("83.30"), "9", "Telefon und Internet")
        )
        eintraege.append(
            (monat, 28, "4530", "1200", b("142.80"), "9", "Tanken Firmenwagen")
        )

    # Unregelmaessiges
    gelegentlich = [
        (1, 20, "4360", b("428.40"), "9", "Betriebshaftpflicht Jahresbeitrag"),
        (2, 6, "4930", b("178.50"), "9", "Bürobedarf"),
        (3, 14, "4650", b("119.00"), "9", "Bewirtung Geschäftsfreunde"),
        (4, 17, "4940", b("59.50"), "9", "Fachliteratur"),
        (5, 22, "4945", b("952.00"), "9", "Fortbildung Typografie"),
        (6, 12, "4664", b("214.20"), "9", "Reisekosten Kundentermin"),
        (7, 3, "4930", b("95.20"), "9", "Bürobedarf"),
        (8, 19, "4650", b("178.50"), "9", "Bewirtung Projektabschluss"),
        (9, 9, "4955", b("357.00"), "9", "Buchführung Quartal"),
        (10, 15, "4940", b("83.30"), "9", "Fachliteratur"),
        (11, 6, "4664", b("321.30"), "9", "Reisekosten Messe"),
        (12, 11, "4380", b("238.00"), "9", "Beitrag Berufsverband"),
    ]
    for monat, tag, konto, betrag, schluessel, txt in gelegentlich:
        if monat <= bis_monat:
            eintraege.append((monat, tag, konto, "1200", betrag, schluessel, txt))

    # Privatentnahmen und Steuerzahlungen. Ohne sie waechst der Bankbestand
    # ins Unglaubwuerdige — ein Einzelunternehmer lebt von dem Geld, und das
    # Finanzamt holt sich die Umsatzsteuer. Beides ist gewinnneutral: die
    # Entnahme ist keine Betriebsausgabe, die abgefuehrte Umsatzsteuer war
    # nie Ertrag. Deshalb Konten der Klasse 1 und Steuerschluessel 0.
    for monat in range(1, bis_monat + 1):
        eintraege.append(
            (monat, 25, "1800", "1200", b("2800.00"), "0", "Privatentnahme")
        )
        eintraege.append(
            (
                monat,
                10,
                "1780",
                "1200",
                b("1150.00"),
                "0",
                f"Umsatzsteuer-Vorauszahlung {monat - 1 or 12:02d}/"
                f"{jahr if monat > 1 else jahr - 1}",
            )
        )

    return sorted(eintraege)



# Reihenfolge der Loeschung, von den Blaettern zur Wurzel. Handgepflegt und
# nicht generiert: Wer hier eine Tabelle vergisst, bekommt einen
# Fremdschluesselfehler und keine halbe Loeschung — das ist die sicherere
# Reihenfolge des Scheiterns. Damit eine neue Migration nicht erst nachts
# auffaellt (DEMO-02), vergleicht `tests/test_demo_reset.py` beide Listen mit
# dem Katalog der Datenbank.
LOESCH_REIHENFOLGE = [
    ("est_nachweis", "mandant_id = :m"),
    ("est_posten", "mandant_id = :m"),
    ("ki_vorschlag", "mandant_id = :m"),
    ("bank_umsatz", "mandant_id = :m"),
    ("bank_import", "mandant_id = :m"),
    ("bank_regel", "mandant_id = :m"),
    ("abschlussbuchung", "mandant_id = :m"),
    ("bewirtung", "mandant_id = :m"),
    ("geschenk", "mandant_id = :m"),
    ("wertabgabe", "mandant_id = :m"),
    ("afa_lauf", "anlagegut_id IN (SELECT id FROM anlagegut WHERE mandant_id = :m)"),
    ("anlagegut", "mandant_id = :m"),
    ("erech_position", "rechnung_id IN (SELECT id FROM erech_rechnung WHERE mandant_id = :m)"),
    ("erech_steuersatz", "rechnung_id IN (SELECT id FROM erech_rechnung WHERE mandant_id = :m)"),
    ("erech_rechnung", "mandant_id = :m"),
    ("buchungsposition", "buchung_id IN (SELECT id FROM buchung WHERE mandant_id = :m)"),
    # Stornobuchungen zeigen auf ihr Original: erst die Verweise loesen.
    ("buchung", "mandant_id = :m AND stornobuchung_von_id IS NOT NULL"),
    ("buchung", "mandant_id = :m"),
    ("beleg_extraktion", "mandant_id = :m"),
    ("beleg_herkunft", "mandant_id = :m"),
    ("beleg_verworfen", "beleg_id IN (SELECT id FROM beleg WHERE mandant_id = :m)"),
    ("beleg", "mandant_id = :m"),
    ("agent_zugang", "mandant_id = :m"),
    ("nummernkreis", "wj_id IN (SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m)"),
    ("wirtschaftsjahr", "mandant_id = :m"),
    ("mandant_ust_status", "mandant_id = :m"),
    ("audit_log", "mandant_id = :m"),
    ("konto", "mandant_id = :m"),
]

# Diese Trigger halten die Buchfuehrung unveraenderbar. Sie werden hier — und
# nur hier — fuer die Dauer der Loeschung abgeschaltet.
TRIGGER = [
    ("buchung", "trg_buchung_unveraenderbar"),
    ("buchungsposition", "trg_position_unveraenderbar"),
    ("beleg", "trg_beleg_unveraenderbar"),
    ("audit_log", "trg_audit_unveraenderbar"),
    ("afa_lauf", "trg_afa_lauf_unveraenderbar"),
    ("abschlussbuchung", "trg_abschlussbuchung_unveraenderbar"),
    ("agent_zugang", "trg_agent_zugang_schuetzen"),
    ("beleg_extraktion", "trg_beleg_extraktion_unveraenderbar"),
    ("bewirtung", "trg_bewirtung_unveraenderbar"),
    ("geschenk", "trg_geschenk_unveraenderbar"),
    ("wertabgabe", "trg_wertabgabe_unveraenderbar"),
]


def zuruecksetzen(db) -> int:
    """Loescht alle Demo-Mandanten samt ihrer Benutzer.

    Das ist die einzige Stelle im Projekt, die Buchungen loescht, und sie
    tut es unter zwei Bedingungen, die beide HIER geprueft werden:
    FIBUKLAR_UMGEBUNG steht auf 'test' — erste Anweisung, vor jedem
    Datenbankzugriff — und der Mandant ist als Demo erkennbar: Sein Name
    beginnt mit dem Demo-Praefix, oder er gehoert dem festen Demo-Konto
    (DEMO_KENNUNG). Der Name allein genuegt nicht, weil ein Besucher der
    oeffentlichen Demo ihn aendern kann (DEMO-02).
    Die Unveraenderbarkeitstrigger werden dafuer abgeschaltet und danach
    wieder eingeschaltet.

    Warum ueberhaupt: Auf einem Testrechner soll man die Demo neu aufsetzen
    koennen, ohne dass sich zwanzig Mandanten ansammeln. Auf einer
    Installation mit echten Daten waere derselbe Weg ein GoBD-Verstoss —
    deshalb die Umgebungssperre und deshalb kein API-Endpunkt dafuer.

    Die Sperre stand frueher allein in main(). Sie steht jetzt hier, weil
    ein Import am Aufrufer vorbeifuehrt; siehe `testumgebung_verlangen`.
    """
    testumgebung_verlangen("Das Zuruecksetzen der Demo-Daten")

    konto = demo_email()
    ids = db.execute(
        text(
            "SELECT id FROM mandant WHERE name LIKE :p"
            "    OR id IN (SELECT mandant_id FROM benutzer WHERE lower(email) = lower(:e))"
        ),
        {"p": f"{DEMO_PRAEFIX}%", "e": konto},
    ).scalars().all()
    if not ids and konto is None:
        return 0

    # Scheitert etwas, wird zurueckgerollt statt im finally aufgeraeumt: Auch
    # das Abschalten der Trigger gehoert zur Transaktion und ist damit
    # ungeschehen. Ein Wiedereinschalten in der abgebrochenen Transaktion
    # scheiterte selbst und verdeckte den eigentlichen Fehler im Protokoll.
    try:
        _demo_loeschen(db, ids, konto)
    except Exception:
        db.rollback()
        raise
    db.commit()
    return len(ids)


def _demo_loeschen(db, ids, konto: str | None) -> None:
    """Der loeschende Teil von `zuruecksetzen`, in dessen Transaktion.

    Prueft die Umgebungssperre selbst noch einmal: Sie gehoert dorthin, wo
    geloescht wird (siehe `testumgebung_verlangen`).
    """
    testumgebung_verlangen("Das Loeschen der Demo-Daten")

    for tabelle, trigger in TRIGGER:
        db.execute(text(f"ALTER TABLE {tabelle} DISABLE TRIGGER {trigger}"))
    for mandant_id in ids:
        db.execute(
            text("UPDATE benutzer SET mandant_id = NULL WHERE mandant_id = :m"),
            {"m": mandant_id},
        )
        for tabelle, bedingung in LOESCH_REIHENFOLGE:
            db.execute(
                text(f"DELETE FROM {tabelle} WHERE {bedingung}"), {"m": mandant_id}
            )
        db.execute(text("DELETE FROM mandant WHERE id = :m"), {"m": mandant_id})
    if ids:
        db.execute(
            text("DELETE FROM benutzer WHERE email LIKE :p"),
            {"p": f"demo-%@{DEMO_DOMAIN}"},
        )
    if konto is not None:
        # Auch ohne Mandanten: Ein abgebrochenes Seeding hinterlaesst ein Konto,
        # dessen Adresse dem naechsten Lauf sonst im Weg steht.
        db.execute(
            text("DELETE FROM benutzer WHERE lower(email) = lower(:e)"), {"e": konto}
        )
    for tabelle, trigger in TRIGGER:
        # ENABLE ALWAYS, nicht ENABLE: Migration 0013 setzt die Trigger auf
        # ALWAYS, damit sie auch im Replikationsmodus feuern. Ein schlichtes
        # ENABLE stellt sie auf ORIGIN zurueck und wuerde die Haertung hier
        # stillschweigend zuruecknehmen — einmal Demodaten zuruecksetzen,
        # und die Datenbank waere wieder manipulierbar, ohne dass es
        # irgendwo auffiele.
        db.execute(text(f"ALTER TABLE {tabelle} ENABLE ALWAYS TRIGGER {trigger}"))


def _anmeldung_pruefen(db, email: str, passwort: str, geheimnis: str) -> None:
    """Meldet sich mit den erzeugten Daten tatsaechlich an.

    Der Grund fuer diese Funktion: Das Skript hat die Zugangsdaten einmal
    ausgegeben, ohne sie je benutzt zu haben. Der Benutzer wird direkt in die
    Datenbank geschrieben und umgeht damit die Pruefungen der Registrierung —
    die Adresse endete auf ".test", die Anmeldung wies sie ab, und das fiel
    erst dem Menschen auf, der sich einloggen wollte.

    Wer Zugangsdaten ausgibt, hat sie vorher benutzt. Schlaegt das hier fehl,
    bricht das Skript ab, statt eine unbrauchbare Anleitung zu drucken.
    """
    import pyotp

    from app.services import auth as auth_dienst

    try:
        vorgang = auth_dienst.passwort_schritt(db, email, passwort, None)
        auth_dienst.zweiter_faktor_schritt(
            db, vorgang, pyotp.TOTP(geheimnis).now(), None
        )
        db.commit()
    except Exception as fehler:
        db.rollback()
        raise SystemExit(
            "Die erzeugten Zugangsdaten funktionieren nicht: "
            f"{type(fehler).__name__}: {fehler}. "
            "Es wurde nichts ausgegeben, weil die Anleitung sonst falsch waere."
        ) from fehler


def main() -> None:
    try:
        testumgebung_verlangen("Dieses Skript")
    except NichtInDerTestumgebung:
        print(
            "Dieses Skript legt frei erfundene Daten an und gibt Zugangsdaten im\n"
            "Klartext aus. Es laeuft nur, wenn FIBUKLAR_UMGEBUNG=test gesetzt ist.\n"
            "Auf einer Installation mit echten Mandantendaten hat es nichts zu suchen.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None

    url = _lade_env()
    Sitzung = sessionmaker(bind=create_engine(url, future=True), future=True)
    db = Sitzung()

    if "--zuruecksetzen" in sys.argv:
        anzahl = zuruecksetzen(db)
        print(f"{anzahl} Demo-Mandant(en) gelöscht.")
        if "--nur-loeschen" in sys.argv:
            db.close()
            return

    # Spaet importieren: die Dienste ziehen die Konfiguration nach, und die
    # steht erst nach _lade_env() bereit.
    from app.core import sicherheit as sec
    from app.services import anlage as anl
    from app.services import buchen as buch
    from app.services import storno as storno_dienst

    email = demo_email() or f"demo-{secrets.token_hex(3)}@{DEMO_DOMAIN}"
    kennung = email.removeprefix("demo-").split("@", 1)[0]
    passwort = f"Demo-{secrets.token_urlsafe(9)}"
    geheimnis = sec.totp_geheimnis_erzeugen()

    benutzer_id = db.execute(
        text(
            "INSERT INTO benutzer (email, passwort_hash, totp_secret_enc,"
            " totp_bestaetigt_am) VALUES (:e, :p, :t, now()) RETURNING id"
        ),
        {
            "e": email,
            "p": sec.passwort_hashen(passwort),
            "t": sec.feld_verschluesseln(geheimnis),
        },
    ).scalar_one()

    mandant_id = buch.mandant_anlegen(
        db, benutzer_id, f"{DEMO_PRAEFIX}Medienbüro Hansen ({kennung})", None, 2025
    )
    db.commit()

    print(f"Mandant angelegt: {DEMO_PRAEFIX}Medienbüro Hansen ({kennung})")

    # --- Buchungen ------------------------------------------------------
    anzahl = 0
    letzte_id = None
    for jahr, faktor, bis in ((2025, Decimal("0.82"), 12), (2026, Decimal("1.0"), 8)):
        for monat, tag, soll, haben, betrag, schluessel, txt in _jahr(jahr, faktor, bis):
            letzte_id = buch.buchen(
                db,
                mandant_id=mandant_id,
                benutzer_id=benutzer_id,
                soll_konto=soll,
                haben_konto=haben,
                brutto=Decimal(betrag),
                steuerschluessel=schluessel,
                datum=date(jahr, monat, tag),
                buchungstext=txt,
            ).buchung_id
            anzahl += 1
        db.commit()
        print(f"  {jahr}: gebucht")

    # --- Anlagegüter ----------------------------------------------------
    # Ein Gerät je Fall, damit die drei Wege nebeneinander sichtbar sind.
    gueter = [
        ("Laptop MacBook Pro 14\"", date(2025, 3, 10), "2350.00", "LINEAR", 3, "0420", None),
        ("Firmenwagen VW Caddy", date(2025, 1, 15), "24800.00", "LINEAR", 6, "0320", "4832"),
        ("Bürostuhl Aeron", date(2025, 9, 2), "780.00", "GWG", None, None, None),
        ("Monitor Dell 32\"", date(2026, 2, 18), "640.00", "GWG", None, None, None),
        ("Kamera Sony Alpha", date(2026, 4, 6), "3100.00", "LINEAR", 7, "0410", None),
    ]
    for bez, dat, ak, methode, dauer, ka, kauf in gueter:
        anl.anlegen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            bezeichnung=bez,
            anschaffungsdatum=dat,
            ak_netto=Decimal(ak),
            methode=methode,
            nutzungsdauer_jahre=dauer,
            anlagekonto=ka,
            aufwandskonto=kauf,
        )
    db.commit()
    print(f"  {len(gueter)} Anlagegüter erfasst")

    # Nur 2025 abschreiben. 2026 laeuft noch — die Abschreibung dafuer gehoert
    # ans Jahresende und taucht auf der Startseite ab Dezember als Aufgabe auf.
    lauf = anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2025)
    db.commit()
    print(f"  AfA 2025: {lauf['anzahl']} Buchungen, {lauf['summe']} €")

    # --- Ein Storno, damit das Journal einen zeigt -----------------------
    if letzte_id:
        storno_dienst.stornieren(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            buchung_id=letzte_id,
            grund="Beispiel: Betrag war falsch erfasst",
        )
        db.commit()
        print("  1 Storno gesetzt")

    _anmeldung_pruefen(db, email, passwort, geheimnis)
    print("  Anmeldung mit den erzeugten Daten geprüft: funktioniert")
    db.close()

    print()
    print("=" * 66)
    print("  ZUGANG — nur Testdaten, alles frei erfunden")
    print("=" * 66)
    print(f"  E-Mail:    {email}")
    print(f"  Passwort:  {passwort}")
    print(f"  2FA-Code:  {sec.totp_bereitstellungs_url(geheimnis, email)}")
    print()
    print("  ACHTUNG: Die Selbstprüfung oben hat den gerade gültigen Code")
    print("  verbraucht — jeder Code gilt nur einmal. Warte auf den nächsten.")
    print()
    print("  Den 2FA-Link in eine Authenticator-App eintragen (in Google")
    print("  Authenticator: Code hinzufügen → Setup-Schlüssel eingeben, dort")
    print(f"  den Schlüssel {geheimnis} verwenden).")
    print("=" * 66)


if __name__ == "__main__":
    main()

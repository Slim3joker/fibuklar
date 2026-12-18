"""Laedt die Steuerschluessel aus den beiden CSV-Dateien in die Datenbank.

Die Steuerschluessel waren bis hierher die einzige Stammdatentabelle **ohne
Lader** — ausgerechnet die, um die sich die wichtigste Projektregel dreht.
Geladen wurden sie von einem Inline-Schnipsel im Deploy-Skript, und der kannte
nur die verifizierte Datei. Zwei Folgen:

* Wer die Entwicklungsdatenbank frisch aufsetzt, hat einen leeren
  Schluesselvorrat und merkt es erst beim Buchen.
* Eine in der Kanzlei ausgefuellte `steuerschluessel_offen.csv` liess sich
  ueberhaupt nicht einlesen. Der dokumentierte Weg, wie neue Schluessel ins
  System kommen, endete im Nichts.

Zwei Dateien, ein Vorgang:

`steuerschluessel_verifiziert.csv`
    Gegen die DATEV-Originaldokumentation geprueft. Wird vollstaendig geladen.

`steuerschluessel_offen.csv`
    Vorlage zum Ausfuellen in der Kanzlei. Zeilen ohne Schluesselnummer sind
    noch nicht bearbeitet und werden uebersprungen — gezaehlt und benannt,
    nicht stillschweigend.

**Die Pruefungen sind der eigentliche Zweck dieses Laders.** Der schwerste
Befund des Spec-Reviews war eine Steuerschluessel-Tabelle, die die
7-%-Umsatzsteuer auf Konto 1776 legte — das ist die 19-%-Umsatzsteuer. Der
Fehler war nicht zu sehen: Die Tabelle sah vollstaendig und plausibel aus.
Deshalb prueft dieser Lader, bevor er schreibt:

1. Ein Steuerkonto darf nur zu **einem** Steuersatz gehoeren. Genau das war
   damals verletzt.
2. Innerhalb von UST und VST darf ein Steuersatz nur **einen** Schluessel
   haben. Sonst waehlt der E-Rechnungs-Vorschlag willkuerlich einen davon aus.
   Fuer REVERSE_CHARGE gilt das ausdruecklich NICHT: § 13b UStG kennt mehrere
   Tatbestaende zum selben Satz, mit verschiedenen UStVA-Kennziffern.
3. Ein Schluessel mit `verifiziert = true` muss die Konten mitbringen, die
   seine Steuerart braucht. Ein verifizierter Schluessel ohne Steuerkonto ist
   ein Widerspruch — er wird beim Buchen automatisch vorgeschlagen und
   scheitert dann.

Bei einem Verstoss wird **nicht geladen**. Ein abgebrochener Lauf kostet zehn
Minuten; eine falsche Steuerschluessel-Tabelle kostet saemtliche
Voranmeldungen des Mandanten, unbemerkt bis zur Betriebspruefung.

Aufruf:  python app/seed/lade_steuerschluessel.py
"""
from __future__ import annotations

import csv
import os
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import psycopg

# Steuerarten, bei denen ein Steuerkonto zwingend ist, sobald ein Satz
# hinterlegt ist. OHNE und STEUERFREI brauchen keins.
BRAUCHT_STEUERKONTO = {"UST", "VST", "REVERSE_CHARGE", "IG_ERWERB"}

# Steuerarten, bei denen die Anwendung aus dem Satz automatisch auf den
# Schluessel schliesst. Nur hier muss die Zuordnung eindeutig sein.
EINDEUTIG_JE_SATZ = {"UST", "VST"}

SPALTEN = [
    "schluessel", "bezeichnung", "art", "steuersatz", "konto_steuer", "konto_gegen",
    "vorsteuerabzug", "ustva_kz_bemessung", "ustva_kz_steuer", "rechtsgrundlage",
    "gueltig_ab", "verifiziert", "quelle",
]


def _lade_env() -> str:
    pfad = Path(__file__).resolve().parents[2] / ".env"
    if pfad.exists():
        for zeile in pfad.read_text(encoding="utf-8").splitlines():
            zeile = zeile.strip()
            if zeile and not zeile.startswith("#") and "=" in zeile:
                k, v = zeile.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL fehlt.")
    return url.replace("postgresql+psycopg://", "postgresql://")


def csv_lesen(pfad: Path) -> list[dict]:
    """Liest eine Schluessel-CSV und ueberspringt den Kommentarkopf.

    Die Vorlage traegt oben eine Anleitung in Zeilen mit `#`. Sie steht dort
    bewusst — wer die Datei in der Kanzlei oeffnet, soll ohne Rueckfrage
    wissen, was auszufuellen ist.
    """
    zeilen = [
        z for z in pfad.read_text(encoding="utf-8").splitlines() if not z.startswith("#")
    ]
    return list(csv.DictReader(zeilen))


# Die beiden Helfer nehmen auch native Typen entgegen, nicht nur CSV-Strings.
# Grund: Seit der Startpruefung (`db.steuerschluessel_pruefen`) laufen
# dieselben Regeln auch gegen die **Datenbank**, und von dort kommt
# `verifiziert` als bool und `steuersatz` als Decimal. Die Alternative waere,
# die Datenbankzeilen vorher in Strings zurueckzuverwandeln — ein
# Umweg, bei dem `True` von Hand auf `"true"` abgebildet werden muesste. Genau
# solche Handabbildungen laufen auseinander.
def _wahr(wert: str | bool | None) -> bool:
    if isinstance(wert, bool):
        return wert
    return (wert or "").strip().lower() == "true"


def _satz(wert: str | Decimal | None) -> Decimal | None:
    if isinstance(wert, Decimal):
        return wert
    wert = (wert or "").strip()
    return Decimal(wert) if wert else None


def pruefe_zeile(r: dict) -> str | None:
    """Prueft eine einzelne Zeile. Gibt die Beanstandung zurueck oder None."""
    art = (r.get("art") or "").strip()
    satz = _satz(r.get("steuersatz"))
    konto = (r.get("konto_steuer") or "").strip()
    gegen = (r.get("konto_gegen") or "").strip()

    if not _wahr(r.get("verifiziert")):
        # Unverifizierte Schluessel duerfen unvollstaendig sein — die Anwendung
        # kennzeichnet sie und schlaegt sie nicht automatisch vor.
        return None

    if art in BRAUCHT_STEUERKONTO and satz and satz > 0 and not konto:
        return (
            f"Schluessel {r['schluessel']} ({art}, {satz} %) ist als verifiziert "
            "gekennzeichnet, hat aber kein Steuerkonto. Verifiziert heisst: wird "
            "beim Buchen automatisch vorgeschlagen — und wuerde dann scheitern."
        )
    if art in {"REVERSE_CHARGE", "IG_ERWERB"} and satz and satz > 0 and not gegen:
        return (
            f"Schluessel {r['schluessel']} ({art}) ist als verifiziert gekennzeichnet, "
            "hat aber kein Gegenkonto fuer die geschuldete Steuer (§ 13b UStG)."
        )
    if not (r.get("rechtsgrundlage") or "").strip():
        return f"Schluessel {r['schluessel']} hat keine Rechtsgrundlage."
    return None


def pruefe_kennziffern(r: dict) -> str | None:
    """Die Kennziffern-Regeln. Sie gelten fuer JEDE Zeile, auch die offenen.

    Anders als `pruefe_zeile`, das unvollstaendige Angaben bei unverifizierten
    Schluesseln durchlaesst: Eine unvollstaendige Angabe ist harmlos, eine
    WIDERSPRUECHLICHE nicht. Ein Schluessel ohne Vorsteuerabzug, der trotzdem
    eine Vorsteuer-Kennziffer traegt, erzeugt in der Voranmeldung eine
    Erstattung ohne Anspruch — ob er verifiziert ist oder nicht.
    """
    kz_bem = (r.get("ustva_kz_bemessung") or "").strip()
    kz_st = (r.get("ustva_kz_steuer") or "").strip()
    kz_vst = (r.get("ustva_kz_vorsteuer") or "").strip()
    richtung = (r.get("ustva_richtung") or "").strip()

    # Kz 61 ohne 89/93 beanstandet das Finanzamt maschinell (EUR_MVP0.md S6.2).
    # Die Regel gilt allgemein: Vorsteuer aus einer Leistung setzt voraus, dass
    # die Leistung selbst gemeldet wird.
    if kz_vst and not kz_bem:
        return (
            f"Schluessel {r['schluessel']} traegt die Vorsteuer-Kennziffer "
            f"{kz_vst}, aber keine Bemessungsgrundlage. Eine Vorsteuer ohne die "
            "zugehoerige Bemessungsgrundlage wird vom Finanzamt maschinell "
            "beanstandet."
        )
    if kz_vst and not _wahr(r.get("vorsteuerabzug")):
        return (
            f"Schluessel {r['schluessel']} hat keinen Vorsteuerabzug, traegt aber "
            f"die Vorsteuer-Kennziffer {kz_vst}. Das waere eine Erstattung ohne "
            "Anspruch (§ 19 Abs. 1 S. 4 UStG)."
        )
    if kz_vst and (r.get("art") or "").strip() not in {"REVERSE_CHARGE", "IG_ERWERB"}:
        return (
            f"Schluessel {r['schluessel']} traegt eine Vorsteuer-Kennziffer, ist "
            f"aber weder REVERSE_CHARGE noch IG_ERWERB. Bei gewoehnlicher "
            "Vorsteuer steht die Kennziffer in ustva_kz_steuer."
        )
    if richtung and richtung not in {"S", "H"}:
        return (
            f"Schluessel {r['schluessel']} hat die Richtung „{richtung}“. "
            "Zulaessig sind S (Eingangsseite) und H (Ausgangsumsatz)."
        )
    # Bei gewoehnlicher Vorsteuer gibt es KEINE Bemessungsgrundlage-Kennziffer:
    # Der Vordruck nimmt zu Kz 66 nur den Vorsteuerbetrag entgegen. Die Regel
    # gilt deshalb nur dort, wo der Vordruck beide Felder kennt.
    if kz_st and not kz_bem and (r.get("art") or "").strip() != "VST":
        return (
            f"Schluessel {r['schluessel']} traegt eine Steuer-Kennziffer "
            f"({kz_st}), aber keine Bemessungsgrundlage."
        )
    return None


def pruefe_konsistenz(zeilen: list[dict]) -> list[str]:
    """Die beiden Regeln, an denen der Spec-Review haengt."""
    beanstandungen: list[str] = []

    # 1) Ein Steuerkonto gehoert zu genau einem Steuersatz.
    je_konto: dict[str, set[Decimal]] = defaultdict(set)
    for r in zeilen:
        konto = (r.get("konto_steuer") or "").strip()
        satz = _satz(r.get("steuersatz"))
        if konto and satz is not None:
            je_konto[konto].add(satz)
    for konto, saetze in sorted(je_konto.items()):
        if len(saetze) > 1:
            beanstandungen.append(
                f"Konto {konto} traegt {len(saetze)} verschiedene Steuersaetze: "
                f"{', '.join(str(s) for s in sorted(saetze))}. Genau dieser Fehler "
                "stand am Anfang des Projekts — die 7-%-Umsatzsteuer zeigte auf "
                "Konto 1776, das ist die 19-%-Umsatzsteuer."
            )

    # 2) Innerhalb von UST und VST muss der Satz eindeutig auf EINEN Schluessel
    #    fuehren, den die Anwendung automatisch waehlen koennte.
    #
    #    Gezaehlt wird getrennt nach verifiziert und offen, und das ist keine
    #    Feinheit, sondern die Regel selbst. Die Auswahl in
    #    `erech_verarbeitung._vorsteuerschluessel` sortiert
    #    `ORDER BY verifiziert DESC, gueltig_ab DESC LIMIT 1`: Ein
    #    unverifizierter Schluessel verdraengt nie einen verifizierten.
    #    Solange es genau einen verifizierten gibt, ist die Wahl eindeutig —
    #    egal wie viele offene daneben liegen. Und offene Schluessel gibt es
    #    von Hause aus mehrere: `steuerschluessel_offen.csv` ist die Vorlage
    #    fuer die Kanzlei.
    #
    #    Frueher zaehlte diese Regel alle Zeilen zusammen. Sie war damit
    #    strenger als die Wirklichkeit und stand zugleich im Widerspruch zu
    #    `pruefe_zeile`, das unverifizierte Zeilen mit genau dieser Begruendung
    #    ausnimmt („wird nicht automatisch vorgeschlagen"). Aufgefallen ist es,
    #    als dieselben Regeln erstmals gegen die Datenbank liefen.
    #
    #    Willkuerlich bleibt die Wahl in zwei Faellen: mehrere verifizierte
    #    Schluessel zum selben Satz — oder kein verifizierter und mehrere
    #    offene, weil dann unter den offenen ausgewaehlt wird.
    je_art_satz: dict[tuple[str, Decimal], dict[bool, set[str]]] = defaultdict(
        lambda: {True: set(), False: set()}
    )
    for r in zeilen:
        art = (r.get("art") or "").strip()
        satz = _satz(r.get("steuersatz"))
        if art in EINDEUTIG_JE_SATZ and satz is not None:
            je_art_satz[(art, satz)][_wahr(r.get("verifiziert"))].add(r["schluessel"])
    for (art, satz), nach_stand in sorted(je_art_satz.items()):
        geprueft, offen = nach_stand[True], nach_stand[False]
        if len(geprueft) > 1:
            mehrdeutig, zusatz = geprueft, ""
        elif not geprueft and len(offen) > 1:
            mehrdeutig, zusatz = offen, (
                " Keiner davon ist verifiziert, es gibt also auch keinen, der "
                "den Vorrang haette."
            )
        else:
            continue
        beanstandungen.append(
            f"{art} mit {satz} % zeigt auf mehrere Schluessel: "
            f"{', '.join(sorted(mehrdeutig))}. Die Anwendung waehlt daraus "
            "willkuerlich einen aus, wenn sie aus einem Beleg auf den "
            "Schluessel schliesst." + zusatz
        )
    return beanstandungen


def main() -> None:
    url = _lade_env()
    ordner = Path(__file__).parent

    verifiziert = csv_lesen(ordner / "steuerschluessel_verifiziert.csv")
    offen_alle = csv_lesen(ordner / "steuerschluessel_offen.csv")

    # Zeilen ohne Schluesselnummer sind in der Kanzlei noch nicht bearbeitet.
    offen = [r for r in offen_alle if (r.get("schluessel") or "").strip()]
    unbearbeitet = len(offen_alle) - len(offen)

    zeilen = verifiziert + offen

    beanstandungen = [b for b in (pruefe_zeile(r) for r in zeilen) if b]
    beanstandungen += [b for b in (pruefe_kennziffern(r) for r in zeilen) if b]
    beanstandungen += pruefe_konsistenz(zeilen)
    if beanstandungen:
        print("Nicht geladen. Die Stammdaten sind widerspruechlich:\n")
        for b in beanstandungen:
            print(f"  - {b}")
        print(
            "\nEine falsche Steuerschluessel-Tabelle faellt erst bei der "
            "Betriebspruefung auf. Bitte die CSV berichtigen und erneut laden."
        )
        sys.exit(1)

    neu = 0
    with psycopg.connect(url) as conn:
        for r in zeilen:
            ergebnis = conn.execute(
                """
                INSERT INTO steuerschluessel (schluessel, bezeichnung, art, steuersatz,
                    konto_steuer, konto_gegen, vorsteuerabzug, ustva_kz_bemessung,
                    ustva_kz_steuer, ustva_kz_vorsteuer, ustva_richtung,
                    rechtsgrundlage, gueltig_ab, verifiziert, quelle)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                -- Eine noch nicht verifizierte Zeile ist ein Entwurf und wird
                -- ueberschrieben; eine verifizierte bleibt unangetastet.
                --
                -- Warum ueberhaupt: Mit DO NOTHING liess sich eine einmal
                -- geladene Zeile nie wieder korrigieren — eine in der Kanzlei
                -- berichtigte CSV lief ins Leere, und beim Ergaenzen einer
                -- Spalte blieben die Bestandszeilen leer. Das ist derselbe
                -- Fehler, wegen dessen dieser Lader ueberhaupt entstanden ist,
                -- nur eine Ebene tiefer.
                --
                -- Die Bedingung schuetzt das Gegenstueck: Wer eine Zeile in
                -- der Kanzlei geprueft und auf verifiziert gesetzt hat, soll
                -- sie nicht durch einen aelteren Stand der CSV verlieren.
                ON CONFLICT (schluessel, gueltig_ab) DO UPDATE SET
                    bezeichnung        = EXCLUDED.bezeichnung,
                    art                = EXCLUDED.art,
                    steuersatz         = EXCLUDED.steuersatz,
                    konto_steuer       = EXCLUDED.konto_steuer,
                    konto_gegen        = EXCLUDED.konto_gegen,
                    vorsteuerabzug     = EXCLUDED.vorsteuerabzug,
                    ustva_kz_bemessung = EXCLUDED.ustva_kz_bemessung,
                    ustva_kz_steuer    = EXCLUDED.ustva_kz_steuer,
                    ustva_kz_vorsteuer = EXCLUDED.ustva_kz_vorsteuer,
                    ustva_richtung     = EXCLUDED.ustva_richtung,
                    rechtsgrundlage    = EXCLUDED.rechtsgrundlage,
                    verifiziert        = EXCLUDED.verifiziert,
                    quelle             = EXCLUDED.quelle
                  WHERE NOT steuerschluessel.verifiziert
                RETURNING id
                """,
                (
                    r["schluessel"].strip(),
                    r["bezeichnung"],
                    r["art"],
                    _satz(r.get("steuersatz")),
                    (r.get("konto_steuer") or "").strip() or None,
                    (r.get("konto_gegen") or "").strip() or None,
                    _wahr(r.get("vorsteuerabzug")),
                    (r.get("ustva_kz_bemessung") or "").strip() or None,
                    (r.get("ustva_kz_steuer") or "").strip() or None,
                    (r.get("ustva_kz_vorsteuer") or "").strip() or None,
                    (r.get("ustva_richtung") or "").strip() or None,
                    r["rechtsgrundlage"],
                    r["gueltig_ab"],
                    _wahr(r.get("verifiziert")),
                    (r.get("quelle") or "").strip() or None,
                ),
            ).fetchone()
            # RETURNING liefert die Zeile bei INSERT wie bei UPDATE.
            neu += 1 if ergebnis else 0
        conn.commit()

        gesamt, ungeprueft = conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE NOT verifiziert) FROM steuerschluessel"
        ).fetchone()

    print(f"Verarbeitet: {len(zeilen)} Zeilen ({len(verifiziert)} geprueft, {len(offen)} offen)")
    print(f"Eingefuegt oder aktualisiert: {neu}")
    print(f"In der Datenbank: {gesamt} Schluessel, davon {ungeprueft} ungeprueft")
    if unbearbeitet:
        print(
            f"\nNoch nicht ausgefuellt: {unbearbeitet} Zeilen in "
            "steuerschluessel_offen.csv ohne Schluesselnummer."
        )
        print(
            "  Vorgehen: In DATEV das Buchungsschluesselverzeichnis zum SKR03 "
            "oeffnen, die Spalten schluessel / konto_steuer / konto_gegen / "
            "ustva_kz_* fuellen, dann verifiziert auf true setzen."
        )


if __name__ == "__main__":
    main()

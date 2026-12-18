"""Traegt alle verschluesselten Felder auf einen neuen FELD_ENCRYPTION_KEY.

`SECURITY.md` Kapitel 12 verlangt je Geheimnis ein dokumentiertes
Rotationsverfahren. Fuer den Feldschluessel gab es keines — seit Migration
0026 haengen daran die Bewirtungs- und Geschenknachweise, und die sind
aufbewahrungspflichtig (§ 4 Abs. 7 EStG, § 147 AO). Das hier ist das
Verfahren.

DER ABLAUF

    1. Neuen Schluessel erzeugen:
       python -c "from cryptography.fernet import Fernet;
                  print(Fernet.generate_key().decode())"

    2. In der Umgebung eintragen — der bisherige wandert nach ALT:
       FELD_ENCRYPTION_KEY=<neu>
       FELD_ENCRYPTION_KEY_ALT=<bisher>

    3. Erst ansehen, nichts schreiben:
       python app/wartung/schluessel_rotieren.py --probe

    4. Rotieren:
       python app/wartung/schluessel_rotieren.py --notiz "planmaessig 2026"

    5. FELD_ENCRYPTION_KEY_ALT leeren und den alten Schluessel vernichten,
       auch in der Offline-Notfallkopie. Ein aufbewahrter Altschluessel ist
       ein zweiter Schluessel zu denselben Daten und macht Schritt 4 wirkungslos.

Zwischen Schritt 2 und Schritt 4 laeuft die Anwendung weiter: `MultiFernet`
entschluesselt mit beiden Schluesseln. Sie laeuft aber nicht *richtig* — die
Blindindizes stehen noch auf dem alten Schluessel, und die Startpruefung aus
Migration 0027 sagt das. In Produktion ist es ein Startabbruch. Das Fenster
zwischen 2 und 4 soll kurz sein und nicht ueber Nacht stehen bleiben.

WARUM DAS WERKZEUG DIE SPALTEN AUS DEM KATALOG HOLT

Eine handgepflegte Feldliste ist in diesem Projekt schon dreimal veraltet —
zuletzt die Tabellenliste in `db.UNVERAENDERBARE_TABELLEN`, die drei Tabellen
nicht kannte. Bei einer Rotation waere das schlimmer als anderswo: Eine
uebersehene Spalte bliebe auf dem alten Schluessel, und beim Vernichten des
Altschluessels in Schritt 5 waere sie fuer immer unlesbar. Deshalb fragt
dieses Werkzeug `information_schema` und nimmt, was es findet.

Die Blindindizes lassen sich so nicht finden — aus `empfaenger_hmac` geht
nicht hervor, aus welcher Spalte mit welcher Normierung er gebildet wird. Sie
stehen deshalb in `BLINDINDIZES`. Damit diese Liste nicht das wird, was die
Katalogabfrage vermeidet, prueft
`tests/test_schluesselrotation.test_jeder_blindindex_ist_eingetragen` sie
gegen den Katalog.

WARUM ALLES IN EINER TRANSAKTION LIEGT

Eine halb rotierte Geschenktabelle ist schlimmer als eine gar nicht rotierte:
Ein Teil der Zeilen traegt den neuen Blindindex, der Rest den alten, und die
Kumulierung je Empfaenger zerfaellt in zwei Gruppen. Die Freigrenze des § 4
Abs. 5 S. 1 Nr. 1 EStG rechnet dann zu niedrig — ohne Fehlermeldung. Der
Abbruch mitten im Lauf muss deshalb folgenlos bleiben, und das ist er nur,
wenn nichts festgeschrieben wurde.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

# Aufruf als Skript: das Wurzelverzeichnis muss in den Suchpfad, sonst findet
# Python das Paket app nicht (wie in seed/demo_daten.py).
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core import sicherheit as sec  # noqa: E402
from app.services import abzug  # noqa: E402


@dataclass(frozen=True)
class Blindindex:
    """Wie eine `_hmac`-Spalte aus ihrer `_enc`-Spalte entsteht."""

    quelle: str
    zweck: str
    normieren: Callable[[str], str]


# Jede `_hmac`-Spalte des Schemas gehoert hier hinein. Fehlt eine, bleibt sie
# beim Rotieren auf dem alten Schluessel stehen und findet ihre Zeilen nicht
# mehr — der Test wacht darueber.
BLINDINDIZES: dict[tuple[str, str], Blindindex] = {
    ("geschenk", "empfaenger_hmac"): Blindindex(
        quelle="empfaenger_enc",
        zweck=abzug.ZWECK_EMPFAENGER,
        normieren=abzug.empfaenger_normieren,
    ),
}


class RotationsFehler(RuntimeError):
    """Der Lauf wurde abgebrochen; festgeschrieben ist nichts."""


@dataclass(frozen=True)
class Ergebnis:
    """Was der Lauf getan hat — und was er nicht tun konnte.

    `unlesbar` gehoert mit ins Ergebnis und nicht nur in eine Fehlermeldung:
    Ein Lauf mit `--unlesbare-ueberspringen` ist erfolgreich und laesst
    trotzdem Felder zurueck. Wer nur die Zahl der umgeschluesselten Felder
    liest, haelt ihn faelschlich fuer vollstaendig.
    """

    umgeschluesselt: dict[str, int]
    unlesbar: dict[str, int]

    @property
    def gesamt(self) -> int:
        return sum(self.umgeschluesselt.values())


# ---------------------------------------------------------------------------
# Was ist zu tun?
# ---------------------------------------------------------------------------
def enc_spalten(verbindung: Connection) -> list[tuple[str, str]]:
    """Alle verschluesselten Spalten, aus dem Katalog statt aus einer Liste."""
    return [
        (z[0], z[1])
        for z in verbindung.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns"
                " WHERE table_schema = 'public' AND column_name LIKE :muster"
                " ORDER BY table_name, column_name"
            ),
            {"muster": r"%\_enc"},
        ).all()
    ]


def hmac_spalten(verbindung: Connection) -> list[tuple[str, str]]:
    return [
        (z[0], z[1])
        for z in verbindung.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns"
                " WHERE table_schema = 'public' AND column_name LIKE :muster"
                " ORDER BY table_name, column_name"
            ),
            {"muster": r"%\_hmac"},
        ).all()
    ]


def _schluessel_spalte(verbindung: Connection, tabelle: str) -> str:
    """Der Primaerschluessel der Tabelle — nicht `id` geraten.

    Ein mehrspaltiger Primaerschluessel wird abgewiesen statt stillschweigend
    auf die erste Spalte reduziert: Ein UPDATE, das mehr Zeilen trifft als
    gemeint, waere hier nicht zu bemerken.
    """
    spalten = verbindung.execute(
        text(
            """
            SELECT a.attname
              FROM pg_index i
              JOIN pg_attribute a ON a.attrelid = i.indrelid
                                 AND a.attnum = ANY(i.indkey)
             WHERE i.indrelid = to_regclass(:t) AND i.indisprimary
            """
        ),
        {"t": tabelle},
    ).scalars().all()
    if len(spalten) != 1:
        raise RotationsFehler(
            f"{tabelle} hat keinen einspaltigen Primaerschluessel "
            f"({spalten or 'keiner'}) — diese Tabelle kann das Werkzeug nicht "
            "zeilenweise fortschreiben."
        )
    return spalten[0]


def _geschuetzte_tabellen(
    verbindung: Connection, tabellen: set[str]
) -> list[tuple[str, str]]:
    """Die Unveraenderbarkeits-Trigger auf den betroffenen Tabellen.

    Wird aus `pg_trigger` gelesen und nicht aufgeschrieben: Die naechste
    verschluesselte Spalte kann in einer Tabelle landen, an die beim Schreiben
    dieses Werkzeugs niemand gedacht hat.
    """
    if not tabellen:
        return []
    return [
        (z[0], z[1])
        for z in verbindung.execute(
            text(
                """
                SELECT c.relname, t.tgname
                  FROM pg_trigger t
                  JOIN pg_class c ON c.oid = t.tgrelid
                  JOIN pg_proc p ON p.oid = t.tgfoid
                 WHERE NOT t.tgisinternal
                   AND p.proname = 'fibu_unveraenderbar'
                   AND c.relname = ANY(:tabellen)
                 ORDER BY c.relname
                """
            ),
            {"tabellen": sorted(tabellen)},
        ).all()
    ]


def _trigger(verbindung: Connection, trigger: list[tuple[str, str]], aktion: str) -> None:
    for tabelle, name in trigger:
        # Kein gebundener Parameter moeglich — ALTER TABLE nimmt keine. Die
        # Namen kommen aus pg_trigger und nicht von aussen; es gibt keinen
        # Weg, ueber den ein Nutzer sie beeinflussen koennte.
        verbindung.execute(text(f"ALTER TABLE {tabelle} {aktion} TRIGGER {name}"))


def _nachpruefung_trigger(verbindung: Connection) -> None:
    """Wie in 0025 und 0026: kein Trigger darf auf ORIGIN zurueckbleiben.

    `ENABLE TRIGGER` statt `ENABLE ALWAYS TRIGGER` setzt einen Trigger auf
    ORIGIN und macht ihn per `SET session_replication_role = replica`
    umgehbar. Der Fallstrick aus S0.3 — hier wie dort nachgeprueft.
    """
    offen = verbindung.execute(
        text(
            """
            SELECT string_agg(c.relname || '.' || t.tgname, ', ' ORDER BY c.relname)
              FROM pg_trigger t
              JOIN pg_class c ON c.oid = t.tgrelid
              JOIN pg_proc p ON p.oid = t.tgfoid
             WHERE NOT t.tgisinternal
               AND p.proname = 'fibu_unveraenderbar'
               AND t.tgenabled <> 'A'
            """
        )
    ).scalar()
    if offen:
        raise RotationsFehler(
            "Diese Unveraenderbarkeits-Trigger stehen nach dem Lauf nicht auf "
            f"ALWAYS und waeren zu umgehen: {offen}"
        )


# ---------------------------------------------------------------------------
# Der Lauf
# ---------------------------------------------------------------------------
def unlesbare_felder(verbindung: Connection) -> dict[str, int]:
    """Zaehlt je Spalte die Felder, die mit keinem bekannten Schluessel aufgehen.

    Eigener Lesedurchgang vor dem ersten UPDATE, und das mit Absicht: Faende
    sich ein unlesbares Feld erst mitten im Schreiben, waere der Lauf zwar
    folgenlos (er rollt zurueck), aber die Auskunft waere „das erste, ueber das
    ich gestolpert bin" statt „das ist der Stand". Bei einer Rotation ist die
    vollstaendige Liste das Einzige, was weiterhilft.
    """
    offen: dict[str, int] = {}
    for tabelle, spalte in enc_spalten(verbindung):
        zeilen = verbindung.execute(
            text(f"SELECT {spalte} FROM {tabelle} WHERE {spalte} IS NOT NULL")
        ).scalars().all()
        anzahl = 0
        for geheim in zeilen:
            try:
                sec.feld_entschluesseln(geheim)
            except RuntimeError:
                anzahl += 1
        if anzahl:
            offen[f"{tabelle}.{spalte}"] = anzahl
    return offen


def rotieren(
    verbindung: Connection,
    *,
    notiz: str | None,
    erzwingen: bool = False,
    unlesbare_ueberspringen: bool = False,
) -> Ergebnis:
    """Schluesselt alles um und schreibt den neuen Fingerabdruck fort.

    Erwartet eine offene Transaktion und schreibt sie nicht fest — ob der Lauf
    zaehlt oder verworfen wird, entscheidet der Aufrufer. Das ist der
    Unterschied zwischen `--probe` und dem Ernstfall.
    """
    neu = sec.schluessel_fingerabdruck()
    abgelegt = verbindung.execute(
        text("SELECT fingerabdruck FROM feld_schluessel WHERE id = 1")
    ).scalar()
    if abgelegt is None:
        raise RotationsFehler(
            "In feld_schluessel steht keine Zeile. Migration 0027 legt sie an "
            "— laeuft diese Datenbank auf dem aktuellen Stand?"
        )
    if bytes(abgelegt) == neu and not erzwingen:
        raise RotationsFehler(
            "Die Datenbank steht bereits auf diesem Schluessel — es gibt nichts "
            "zu rotieren. Wurde FELD_ENCRYPTION_KEY wirklich gewechselt? Ein "
            "Lauf auf demselben Schluessel ist mit --erzwingen moeglich; er "
            "erneuert die Fernet-Token, wechselt aber kein Geheimnis."
        )

    enc = enc_spalten(verbindung)
    hmacs = hmac_spalten(verbindung)

    unbekannt = [f"{t}.{s}" for t, s in hmacs if (t, s) not in BLINDINDIZES]
    if unbekannt:
        raise RotationsFehler(
            "Diese Blindindex-Spalten stehen nicht in BLINDINDIZES und wuerden "
            "auf dem alten Schluessel stehen bleiben: " + ", ".join(unbekannt)
        )

    # Vor dem ersten UPDATE: Geht ueberhaupt alles auf? Ein Feld, das jetzt
    # unlesbar ist, ist nach Schritt 5 des Verfahrens — Altschluessel
    # vernichten — endgueltig unlesbar. Der Lauf bricht deshalb ab und nennt
    # die Spalten, statt das Feld beim Umschluesseln zu ueberspringen.
    unlesbar = unlesbare_felder(verbindung)
    if unlesbar and not unlesbare_ueberspringen:
        aufstellung = ", ".join(f"{feld}: {n}" for feld, n in sorted(unlesbar.items()))
        raise RotationsFehler(
            "Diese Felder gehen mit keinem bekannten Schluessel auf und "
            f"bleiben auf dem alten Schluessel stehen: {aufstellung}. "
            "Fehlt ein frueherer Schluessel in FELD_ENCRYPTION_KEY_ALT? Dort "
            "duerfen mehrere stehen, durch Komma getrennt. Sind die Felder "
            "wirklich verloren, laeuft die Rotation mit "
            "--unlesbare-ueberspringen weiter; sie sind dann dauerhaft "
            "unlesbar, und das ist bei aufbewahrungspflichtigen Aufzeichnungen "
            "(§ 147 AO) eine Entscheidung mit Folgen."
        )

    betroffen = {t for t, _ in enc} | {t for t, _ in hmacs}
    trigger = _geschuetzte_tabellen(verbindung, betroffen)
    # Kein try/finally, aus demselben Grund wie in Migration 0026: Nach einem
    # Fehler ist die Transaktion abgebrochen, jede weitere Anweisung scheitert
    # mit InFailedSqlTransaction, und das Aufraeumen im finally wuerde nur die
    # Ursache ueberschreiben. Der Rollback nimmt das DISABLE ohnehin mit.
    _trigger(verbindung, trigger, "DISABLE")

    gezaehlt: dict[str, int] = {}

    for tabelle, spalte in enc:
        schluessel = _schluessel_spalte(verbindung, tabelle)
        zeilen = verbindung.execute(
            text(
                f"SELECT {schluessel}, {spalte} FROM {tabelle}"
                f" WHERE {spalte} IS NOT NULL"
            )
        ).all()
        getan = 0
        for kennung, geheim in zeilen:
            try:
                neuer_wert = sec.feld_umschluesseln(geheim)
            except RuntimeError:
                # Nur erreichbar mit --unlesbare-ueberspringen: Ohne das
                # Kennzeichen hat `unlesbare_felder` oben schon abgebrochen.
                continue
            verbindung.execute(
                text(f"UPDATE {tabelle} SET {spalte} = :w WHERE {schluessel} = :k"),
                {"w": neuer_wert, "k": kennung},
            )
            getan += 1
        gezaehlt[f"{tabelle}.{spalte}"] = getan

    # Erst danach die Blindindizes: Sie werden aus dem Klartext gebildet, und
    # der ist jetzt auf dem neuen Schluessel abgelegt. Entschluesseln wuerde
    # zwar auch vorher gehen — MultiFernet kann beides —, aber die Reihenfolge
    # haelt die Abhaengigkeit sichtbar.
    for (tabelle, spalte), index in BLINDINDIZES.items():
        if (tabelle, spalte) not in hmacs:
            continue  # im Schema (noch) nicht vorhanden
        schluessel = _schluessel_spalte(verbindung, tabelle)
        zeilen = verbindung.execute(
            text(
                f"SELECT {schluessel}, {index.quelle} FROM {tabelle}"
                f" WHERE {index.quelle} IS NOT NULL"
            )
        ).all()
        getan = 0
        for kennung, geheim in zeilen:
            try:
                klartext = sec.feld_entschluesseln(geheim)
            except RuntimeError:
                # Der Name ist verloren; ihn durch einen Index ueber den
                # leeren String zu ersetzen waere schlimmer als ihn zu lassen:
                # Alle verlorenen Zeilen fielen zu einem Empfaenger zusammen
                # und die Freigrenze summierte Fremdes.
                continue
            verbindung.execute(
                text(f"UPDATE {tabelle} SET {spalte} = :w WHERE {schluessel} = :k"),
                {
                    "w": sec.feld_blindindex(
                        index.normieren(klartext or ""), index.zweck
                    ),
                    "k": kennung,
                },
            )
            getan += 1
        gezaehlt[f"{tabelle}.{spalte}"] = getan

    _trigger(verbindung, trigger, "ENABLE ALWAYS")
    _nachpruefung_trigger(verbindung)

    verbindung.execute(
        text(
            "UPDATE feld_schluessel SET fingerabdruck = :f, gesetzt_am = now(),"
            " notiz = :n WHERE id = 1"
        ),
        {"f": neu, "n": notiz},
    )
    return Ergebnis(umgeschluesselt=gezaehlt, unlesbar=unlesbar)


# ---------------------------------------------------------------------------
# Aufruf
# ---------------------------------------------------------------------------
def _url() -> str:
    """Die Verbindung der Eigentuemerin.

    Die Anwendungsrolle aus B-08 darf `bewirtung` und `geschenk` nicht aendern
    und ihre Trigger nicht abschalten — das ist der Sinn der Rolle. Rotiert
    wird deshalb als Eigentuemerin, so wie migriert wird.
    """
    url = os.environ.get("DATABASE_URL_EIGENTUEMER") or os.environ.get("DATABASE_URL")
    if not url:
        raise RotationsFehler(
            "DATABASE_URL_EIGENTUEMER oder DATABASE_URL fehlt."
        )
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def main() -> None:
    zerleger = argparse.ArgumentParser(
        description="Schluesselt alle verschluesselten Felder auf den aktuellen "
        "FELD_ENCRYPTION_KEY um."
    )
    zerleger.add_argument(
        "--probe",
        action="store_true",
        help="Alles durchrechnen, nichts festschreiben. Beweist, dass jedes "
        "Feld mit den vorhandenen Schluesseln lesbar ist.",
    )
    zerleger.add_argument(
        "--notiz",
        default=None,
        help="Warum rotiert wird — planmaessig, Kompromittierungsverdacht, "
        "Personalwechsel. Wird in feld_schluessel.notiz festgehalten.",
    )
    zerleger.add_argument(
        "--erzwingen",
        action="store_true",
        help="Auch laufen, wenn die Datenbank bereits auf diesem Schluessel "
        "steht. Erneuert die Token, wechselt aber kein Geheimnis.",
    )
    zerleger.add_argument(
        "--unlesbare-ueberspringen",
        action="store_true",
        dest="unlesbare_ueberspringen",
        help="Felder, die mit keinem bekannten Schluessel aufgehen, stehen "
        "lassen statt abzubrechen. Sie sind nach dem Vernichten des "
        "Altschluessels dauerhaft unlesbar.",
    )
    args = zerleger.parse_args()

    if not args.probe and not args.notiz:
        print(
            "Bitte --notiz angeben: Kapitel 12 SECURITY.md verlangt das "
            "Rotationsverfahren dokumentiert, und der Anlass gehoert zur "
            "Dokumentation.",
            file=sys.stderr,
        )
        raise SystemExit(2)

    motor = create_engine(_url(), future=True)
    try:
        with motor.connect() as verbindung:
            # Transaktion von Hand statt als Kontextmanager: `--probe` muss am
            # Ende eines *erfolgreichen* Laufs zurueckrollen, und ein
            # Kontextmanager schriebe genau dann fest.
            transaktion = verbindung.begin()
            try:
                ergebnis = rotieren(
                    verbindung,
                    notiz=args.notiz,
                    erzwingen=args.erzwingen,
                    unlesbare_ueberspringen=args.unlesbare_ueberspringen,
                )
            except Exception:
                transaktion.rollback()
                raise
            for feld, anzahl in sorted(ergebnis.umgeschluesselt.items()):
                print(f"  {feld}: {anzahl}")

            # Das Uebersprungene steht unter dem Strich und nicht in einer
            # Randnotiz: Es ist die einzige Zahl, die nach Schritt 5 des
            # Verfahrens nicht mehr zu aendern ist.
            if ergebnis.unlesbar:
                print("\n  Uebersprungen, weil mit keinem Schluessel lesbar:")
                for feld, anzahl in sorted(ergebnis.unlesbar.items()):
                    print(f"    {feld}: {anzahl}")

            if args.probe:
                transaktion.rollback()
                print(
                    f"\nProbe: {ergebnis.gesamt} Felder waeren umgeschluesselt "
                    "worden. Nichts geschrieben."
                )
                if not ergebnis.unlesbar:
                    print(
                        "Alle Felder liessen sich lesen — der Lauf ohne --probe "
                        "wird durchgehen."
                    )
            else:
                transaktion.commit()
                print(
                    f"\n{ergebnis.gesamt} Felder umgeschluesselt. Der neue "
                    "Fingerabdruck steht in feld_schluessel."
                )
                if ergebnis.unlesbar:
                    print(
                        f"{sum(ergebnis.unlesbar.values())} Felder blieben auf "
                        "dem alten Schluessel und sind verloren, sobald er "
                        "vernichtet ist."
                    )
                print(
                    "Jetzt FELD_ENCRYPTION_KEY_ALT leeren und den alten "
                    "Schluessel vernichten — auch in der Offline-Notfallkopie."
                )
    except RotationsFehler as fehler:
        print(f"Abgebrochen: {fehler}", file=sys.stderr)
        raise SystemExit(1) from fehler
    finally:
        motor.dispose()


if __name__ == "__main__":
    main()

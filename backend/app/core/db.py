"""Datenbankzugriff.

Bewusste Entscheidung: SQLAlchemy als Verbindungs- und Transaktionsschicht,
aber explizite SQL-Anweisungen statt ORM-Modellen.

Grund: Die Alembic-Migration ist die einzige Wahrheit ueber das Schema. Ein
zweiter Satz ORM-Modelle daneben muesste dauerhaft synchron gehalten werden,
und genau dort entstehen Abweichungen zwischen dem, was der Code annimmt, und
dem, was die Datenbank durchsetzt. Bei Triggern und aufgeschobenen Constraints,
die das ORM ohnehin nicht abbildet, waere das eine Scheinsicherheit.

Alle Anweisungen laufen ueber gebundene Parameter — kein String-Zusammenbau,
damit SQL-Injection strukturell ausgeschlossen ist (SECURITY.md §8).
"""
import hmac
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import einstellungen

_engine: Engine | None = None
_factory: sessionmaker[Session] | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(
            einstellungen().datenbank_url,
            pool_pre_ping=True,   # tote Verbindungen erkennen statt Fehler zu werfen
            pool_size=5,
            max_overflow=5,
            future=True,
        )
    return _engine


def sitzungs_factory() -> sessionmaker[Session]:
    global _factory
    if _factory is None:
        _factory = sessionmaker(bind=engine(), expire_on_commit=False, future=True)
    return _factory


@contextmanager
def db_sitzung() -> Iterator[Session]:
    """Transaktionsklammer. Bei einer Ausnahme wird zurueckgerollt."""
    sitzung = sitzungs_factory()()
    try:
        yield sitzung
        sitzung.commit()
    except Exception:
        sitzung.rollback()
        raise
    finally:
        sitzung.close()


def hole_db() -> Iterator[Session]:
    """FastAPI-Abhaengigkeit."""
    with db_sitzung() as sitzung:
        yield sitzung


# ---------------------------------------------------------------------------
# B-08 — darf diese Verbindung mehr, als sie soll?
# ---------------------------------------------------------------------------

# Die Tabellen, auf denen weder geaendert noch geloescht werden darf.
#
# Die Liste war dreimal unvollstaendig: `beleg_extraktion` (0021), `bewirtung`
# und `geschenk` (0024) fehlten, und der Kommentar sprach weiter von „fuenf",
# obwohl sechs Eintraege dastanden. Die Startpruefung uebersah dadurch, wenn
# die Anwendungsverbindung auf diesen Tabellen haette aendern duerfen.
# Gegen das Wiederauftreten prueft tests/test_rechte.py aus `pg_trigger`
# statt aus dieser Liste; hier steht sie nur noch fuer die Startpruefung,
# die ohne laufende Testsuite auskommen muss.
#
# `beleg` und `beleg_extraktion` sind seit Migration 0029 nicht mehr dabei —
# siehe NUR_UPDATE_VERBOTEN darunter.
UNVERAENDERBARE_TABELLEN = (
    "buchung",
    "buchungsposition",
    "audit_log",
    "afa_lauf",
    "abschlussbuchung",
    "bewirtung",
    "geschenk",
)

# Kein UPDATE — aber DELETE unter einer Bedingung, die die Datenbank prueft.
#
# `beleg` und `beleg_extraktion` standen bis Migration 0029 in der Liste
# darueber. Der pauschale Trigger war dort strenger als die Regel, die er
# durchsetzen sollte: § 147 AO schuetzt Aufzeichnungen, und eine Datei wird
# zur Aufzeichnung, wenn eine Buchung, ein Anlagegut, eine Abschlussbuchung,
# ein AfA-Lauf oder eine E-Rechnung auf sie zeigt. Ein Fehlupload — die AGB
# des Lieferanten statt seiner Rechnung — ist nichts davon und liess sich
# trotzdem nicht mehr entfernen.
#
# Seit 0029 entscheidet das der Trigger `fibu_beleg_unveraenderbar()` Zeile
# fuer Zeile. Die Anwendung darf deshalb DELETE; dass sie es nur im
# erlaubten Fall durchbekommt, ist eine Zusage der Datenbank und keine des
# Codes.
#
# `beleg_verworfen` gehoert dazu, weil ein Verwerfen sich zuruecknehmen
# koennen muss: Der Grund soll nicht umschreibbar sein, aber dass ein Beleg
# wieder im Eingang auftaucht, ist kein GoBD-Vorgang.
#
# `beleg_herkunft` (Migration 0041) folgt demselben Muster: Woher ein Beleg
# kam, wird nicht umgeschrieben. Geht der Beleg als Fehlupload, geht seine
# Herkunft mit (ON DELETE CASCADE); die Spur bleibt im `audit_log`.
NUR_UPDATE_VERBOTEN = (
    "beleg",
    "beleg_extraktion",
    "beleg_verworfen",
    "beleg_herkunft",
)

# Kein DELETE — aendern ja, aber nur in den Spalten, die die Datenbank
# freigibt.
#
# `agent_zugang` (Migration 0041): Ein Token wird widerrufen, nicht
# geloescht. Ein geloeschter Zugang liesse im `audit_log` Eintraege
# zurueck, deren `agent_zugang_id` auf nichts mehr zeigt — und waere von
# einem nie ausgestellten nicht mehr zu unterscheiden.
NUR_DELETE_VERBOTEN = ("agent_zugang",)


class RechteZuWeit(RuntimeError):
    """Die Verbindung koennte unveraenderbare Aufzeichnungen aendern."""


def zu_weite_rechte() -> list[str]:
    """Gibt die unveraenderbaren Tabellen zurueck, auf denen die aktuelle
    Verbindung UPDATE oder DELETE ausfuehren duerfte.

    Warum genau diese Frage und nicht „ist der Benutzer Superuser?": Ein
    Eigentuemer ist kein Superuser und darf trotzdem alles auf seinen eigenen
    Tabellen — inklusive `DROP TRIGGER`. Umgekehrt kann ein Benutzer ohne
    Eigentum durch eine grosszuegige Gruppenmitgliedschaft UPDATE erhalten.
    `has_table_privilege` beantwortet beide Faelle in einer Abfrage, weil sie
    genau das prueft, worauf es ankommt: Was darf diese Verbindung mit einer
    gebuchten Zeile tun?

    Die Antwort soll leer sein. Ist sie es nicht, ruht die Unveraenderbarkeit
    allein auf den Triggern — und wer die Tabelle besitzt, darf sie loeschen.
    """
    offen: list[str] = []
    # Zwei Klassen, zwei Fragen: Bei den unveraenderbaren darf die Verbindung
    # weder aendern noch loeschen; bei den Belegtabellen nur nicht aendern —
    # das Loeschen eines Fehluploads ist seit 0029 vorgesehen und wird von
    # der Datenbank selbst begrenzt.
    zu_pruefen = [(t, ("UPDATE", "DELETE")) for t in UNVERAENDERBARE_TABELLEN]
    zu_pruefen += [(t, ("UPDATE",)) for t in NUR_UPDATE_VERBOTEN]
    zu_pruefen += [(t, ("DELETE",)) for t in NUR_DELETE_VERBOTEN]
    with engine().connect() as verbindung:
        for tabelle, rechte in zu_pruefen:
            # `to_regclass` zuerst: Beim Deploy startet die Anwendung, BEVOR die
            # Migration die Tabellen anlegt (das Deploy-Skript migriert erst, wenn
            # das Backend gesund ist). Fuehrt der Code eine neue unveraenderbare
            # Tabelle ein, existiert sie in diesem Moment noch nicht — und
            # `has_table_privilege` auf eine fehlende Relation wirft
            # UndefinedTable und liesse den Start abstuerzen. Eine nicht
            # vorhandene Tabelle hat keine Zeilen und damit kein Rechteproblem.
            #
            # Als eigene Abfrage, nicht als CASE um das Aggregat: Postgres
            # rechnet `bool_or(...)` ueber alle Zeilen aus, bevor das CASE
            # greift. So stuerzte am 20.10.2026 der Deploy von 0041 ab — das
            # Backend startete nicht, und ohne Backend lief die Migration nie.
            if verbindung.execute(
                text("SELECT to_regclass(:t) IS NULL"), {"t": tabelle}
            ).scalar():
                continue
            darf = verbindung.execute(
                text(
                    "SELECT bool_or(has_table_privilege(current_user, :t, r))"
                    " FROM unnest(CAST(:rechte AS text[])) AS r"
                ),
                {"t": tabelle, "rechte": list(rechte)},
            ).scalar()
            if darf:
                offen.append(tabelle)
    return offen


def verbindungsrechte_pruefen(*, produktion: bool) -> list[str]:
    """Beim Start aufzurufen. In Produktion ein Startabbruch, sonst eine
    Warnung — dieselbe Abstufung wie bei den fehlenden Geheimnissen in
    `config.geheimnisse_pruefen()`.

    Bewusst keine Warnung in der Entwicklung *unterdruecken*: Der Fall, den
    dieses Projekt wiederholt gefunden hat, ist „Struktur da, Wirkung nicht".
    Eine Rolle, die niemand benutzt, sieht in der Datenbank genauso aus wie
    eine, die greift. Der Unterschied wird nur sichtbar, wenn jemand ihn
    ausspricht.
    """
    offen = zu_weite_rechte()
    if not offen:
        return []

    hinweis = (
        "Die Datenbankverbindung darf UPDATE oder DELETE auf "
        + ", ".join(offen)
        + ". Diese Tabellen sind als unveraenderbar erklaert (§ 146 Abs. 4 AO). "
        "Die Trigger greifen weiterhin, aber wer eine Tabelle besitzt, darf "
        "ihren Trigger loeschen — die Sperre ist dann eine Vereinbarung, kein "
        "Riegel. Abhilfe: einen Login-Benutzer anlegen, der Mitglied von "
        "fibuklar_app ist, und DATABASE_URL darauf zeigen lassen. Anleitung in "
        "backend/.env.example."
    )
    if produktion:
        raise RechteZuWeit(hinweis)

    import warnings

    warnings.warn(hinweis, stacklevel=2)
    return offen


class SchluesselPasstNicht(RuntimeError):
    """Der Feldschluessel ist nicht der, unter dem die Daten hier liegen."""


def feldschluessel_stand() -> str:
    """Steht die Datenbank auf dem aktuellen Feldschluessel?

    Antworten: `"passt"`, `"rotation_offen"` (der Schluessel wurde gewechselt,
    `wartung/schluessel_rotieren.py` ist noch nicht gelaufen) oder
    `"unbekannt"` (die Tabelle gibt es noch nicht oder sie ist leer).

    `"unbekannt"` ist kein Fehler: Beim Deploy startet die Anwendung, bevor
    die Migration laeuft — dieselbe Reihenfolge, die schon `zu_weite_rechte`
    beruecksichtigt. Eine Datenbank ohne `feld_schluessel` hat noch keine
    Aussage, nicht die falsche.
    """
    from app.core import sicherheit as sec

    with engine().connect() as verbindung:
        if verbindung.execute(
            text("SELECT to_regclass('feld_schluessel')")
        ).scalar() is None:
            return "unbekannt"
        abgelegt = verbindung.execute(
            text("SELECT fingerabdruck FROM feld_schluessel WHERE id = 1")
        ).scalar()
    if abgelegt is None:
        return "unbekannt"
    # `compare_digest`, obwohl hier kein Geheimnis verglichen wird: Die
    # Gewohnheit ist billiger als die Einzelfallpruefung, ob ein Vergleich
    # ueber kryptografischem Material ausnahmsweise harmlos ist.
    return (
        "passt"
        if hmac.compare_digest(bytes(abgelegt), sec.schluessel_fingerabdruck())
        else "rotation_offen"
    )


def feldschluessel_pruefen(*, produktion: bool) -> str:
    """Beim Start aufzurufen. Dieselbe Abstufung wie bei den Rechten: in
    Produktion ein Startabbruch, sonst eine Warnung.

    Warum das ein Startabbruch wert ist: Ein gewechselter Schluessel macht die
    Blindindizes der Bestandszeilen unauffindbar. Die Freigrenze des § 4
    Abs. 5 S. 1 Nr. 1 EStG faende zu jedem Empfaenger keine Vorgeschenke, und
    jedes Geschenk liefe als das erste durch. Das erzeugt keinen Fehler,
    sondern falsche Zahlen — der einzige Fehlertyp, bei dem Weiterlaufen
    schlimmer ist als Stehenbleiben.
    """
    stand = feldschluessel_stand()
    if stand != "rotation_offen":
        return stand

    hinweis = (
        "Der Feldschluessel ist nicht der, unter dem die Blindindizes dieser "
        "Datenbank gebildet wurden. Die Verschluesselung laeuft weiter, solange "
        "der abgeloeste Schluessel in FELD_ENCRYPTION_KEY_ALT steht — die Suche "
        "nach Geschenkempfaengern nicht: Sie findet die Bestandszeilen nicht "
        "mehr und die Freigrenze (§ 4 Abs. 5 S. 1 Nr. 1 EStG) rechnet still "
        "falsch. Abhilfe: python app/wartung/schluessel_rotieren.py"
    )
    if produktion:
        raise SchluesselPasstNicht(hinweis)

    import warnings

    warnings.warn(hinweis, stacklevel=2)
    return stand


# ---------------------------------------------------------------------------
# S0.8 — stimmen die Steuerstammdaten, die wirklich in der Datenbank stehen?
# ---------------------------------------------------------------------------

class SteuerschluesselWiderspruechlich(RuntimeError):
    """Die Steuerschluessel-Tabelle verletzt die Regeln aus S0.8."""


def steuerschluessel_beanstandungen(verbindung=None) -> list[str]:
    """Prueft die Tabelle `steuerschluessel` gegen die Regeln aus S0.8.

    `verbindung` ist fuer Tests da: Ohne sie oeffnet die Funktion ihre eigene
    und saehe nur Festgeschriebenes. Ein Test, der einen widerspruechlichen
    Schluessel einfuegt und am Ende zurueckrollt, braucht seine eigene
    Transaktion — festschreiben darf er nicht, die Testdatenbank ist
    gemeinsam.

    Die Regeln selbst stehen in `seed/lade_steuerschluessel.py` und werden
    hier nur ein zweites Mal *angewendet*, nicht ein zweites Mal
    aufgeschrieben. Der Lader prueft die CSV-Zeilen, bevor er schreibt; diese
    Funktion prueft, was tatsaechlich in der Datenbank steht.

    Warum das nicht dasselbe ist: Wer die Tabelle am Lader vorbei aendert —
    SQL von Hand, ein aelterer Dump, ein halb gelaufenes Deployment —,
    bekommt eine Anwendung, die startet und unauffaellig arbeitet, mit
    widerspruechlichen Steuerstammdaten. Genau der Fehler, den der Spec-Review
    als schwersten gefunden hat: Die 7-%-Umsatzsteuer zeigte auf Konto 1776,
    das ist die 19-%-Umsatzsteuer. Die Tabelle sah vollstaendig und plausibel
    aus, und saemtliche Voranmeldungen waeren falsch gewesen.

    Eine leere oder fehlende Tabelle ist **keine** Beanstandung: Beim Deploy
    startet die Anwendung, bevor Migration und Lader gelaufen sind (siehe
    `zu_weite_rechte`). Ungeladen ist nicht widerspruechlich.
    """
    # Lokal importiert: Der Lader ist ein Skript-Modul, und der Kern soll
    # nicht beim Import an `app.seed` haengen.
    from contextlib import nullcontext

    from app.seed import lade_steuerschluessel as lader

    with nullcontext(verbindung) if verbindung is not None else engine().connect() as v:
        if v.execute(text("SELECT to_regclass('steuerschluessel')")).scalar() is None:
            return []
        zeilen = [
            dict(z)
            for z in v.execute(
                text(
                    "SELECT schluessel, art, steuersatz, konto_steuer, konto_gegen,"
                    " rechtsgrundlage, verifiziert FROM steuerschluessel"
                )
            ).mappings()
        ]
    if not zeilen:
        return []

    beanstandungen = lader.pruefe_konsistenz(zeilen)
    beanstandungen.extend(
        hinweis for z in zeilen if (hinweis := lader.pruefe_zeile(z)) is not None
    )
    return beanstandungen


def steuerschluessel_pruefen() -> int:
    """Beim Start aufzurufen. Bei einem Verstoss startet die Anwendung nicht.

    Kein `produktion`-Schalter, anders als bei den beiden Pruefungen darueber
    — und der Unterschied ist Absicht. Jene melden, dass eine *Haertung* fehlt:
    Die Daten sind richtig, sie sind nur schlechter geschuetzt, als sie sein
    sollten. Hier sind die Daten selbst falsch, und jede Buchung, die darauf
    aufsetzt, wird es auch. Eine Entwicklungsinstallation mit widerspruechlichen
    Steuerschluesseln produziert dieselben falschen Zahlen wie eine
    produktive; sie faellt nur spaeter jemandem auf.

    S0.8 sagt es woertlich: „Bricht der Test, startet die App nicht."
    """
    beanstandungen = steuerschluessel_beanstandungen()
    if not beanstandungen:
        return 0
    raise SteuerschluesselWiderspruechlich(
        "Die Steuerschluessel-Tabelle ist widerspruechlich (S0.8). Jede "
        "Buchung und jede Voranmeldung, die darauf aufsetzt, waere falsch — "
        "unbemerkt bis zur Betriebspruefung. Deshalb startet die Anwendung "
        "nicht.\n  - " + "\n  - ".join(beanstandungen) + "\n"
        "Abhilfe: die Stammdaten richtigstellen und "
        "python app/seed/lade_steuerschluessel.py laufen lassen."
    )


__all__ = [
    "RechteZuWeit",
    "SchluesselPasstNicht",
    "SteuerschluesselWiderspruechlich",
    "steuerschluessel_beanstandungen",
    "steuerschluessel_pruefen",
    "NUR_DELETE_VERBOTEN",
    "NUR_UPDATE_VERBOTEN",
    "UNVERAENDERBARE_TABELLEN",
    "db_sitzung",
    "engine",
    "feldschluessel_pruefen",
    "feldschluessel_stand",
    "hole_db",
    "text",
    "verbindungsrechte_pruefen",
    "zu_weite_rechte",
]

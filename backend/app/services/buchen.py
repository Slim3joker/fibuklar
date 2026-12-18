"""Mandant, Wirtschaftsjahr und das Anlegen von Buchungen."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sperre
from app.services import kette as kette_dienst
from app.services import plausibilitaet
# `mandant` importiert nichts aus den Diensten — kein Kreis.
from app.services import mandant as mandant_dienst
from app.services.steuerlogik import (
    Erfassungszeile,
    Position,
    SteuerFehler,
    Steuerschluessel,
    positionen_aus_zeilen,
    pruefe_ausgeglichen,
)


class BuchungsFehler(ValueError):
    pass


@dataclass(frozen=True)
class ZeileEingabe:
    """Eine Buchungszeile, wie sie von aussen hereinkommt.

    Noch ohne aufgeloesten Steuerschluessel — der wird erst gegen die
    Stammdaten geladen, weil er zum Buchungsdatum passen muss.

    `betrag` ist der Bruttobetrag der Zeile. `steuerschluessel = None`
    bedeutet: keine Steuer, kein Schluessel — so wird das Gegenkonto erfasst.

    `steuersatz` ist die Eingabe der Buchungsmaske: nur der Satz, der auf dem
    Beleg steht. Ob das Vorsteuer oder Umsatzsteuer ist, ergibt sich aus dem
    Konto — `_saetze_aufloesen` macht daraus den Schluessel. Entweder Satz
    oder Schluessel, nie beides.
    """

    konto_nr: str
    soll_haben: str  # 'S' oder 'H'
    betrag: Decimal
    steuerschluessel: str | None = None
    steuersatz: Decimal | None = None


@dataclass(frozen=True)
class HintAnzeige:
    kurz: str
    lang: str | None
    paragraph: str | None
    verifiziert: bool


@dataclass(frozen=True)
class Buchungsergebnis:
    """Was nach dem Buchen zurueckkommt.

    Nicht nur die ID: Eine Buchung ist unveraenderbar, und genau deshalb
    muessen Hinweise, die der Nutzer in der Vorschau vielleicht uebersprungen
    hat, spaetestens hier erscheinen. Wer sie erst beim Jahresabschluss sieht,
    kann nur noch stornieren — und weiss dann nicht mehr, warum.
    """

    buchung_id: UUID
    warnungen: list[str]


@dataclass(frozen=True)
class BuchungAnsicht:
    id: UUID
    beleg_nr: int
    buchungsdatum: date
    buchungstext: str
    positionen: list[dict]
    storniert: bool


# ---------------------------------------------------------------------------
# Mandant und Wirtschaftsjahr
# ---------------------------------------------------------------------------
def mandant_anlegen(
    db: Session, benutzer_id: UUID, name: str, rechtsform: str | None, jahr: int
) -> UUID:
    """Legt Mandant, USt-Status und Wirtschaftsjahr in einem Zug an.

    Ein Mandant ohne Wirtschaftsjahr kann nichts buchen, und ein Mandant ohne
    USt-Status hat keine bestimmbare Besteuerungsart. Beides gleich mitanzulegen
    erspart einen Zustand, in dem die Anwendung halb eingerichtet ist.
    """
    name = name.strip()
    if len(name) < 2:
        raise BuchungsFehler("Bitte einen Namen für den Mandanten angeben.")

    vorhanden = db.execute(
        text("SELECT mandant_id FROM benutzer WHERE id = :id"), {"id": benutzer_id}
    ).scalar()
    if vorhanden:
        raise BuchungsFehler("Für dieses Konto ist bereits ein Mandant angelegt.")

    mandant_id = db.execute(
        text(
            "INSERT INTO mandant (name, rechtsform, gewinnermittlungsart, kontenrahmen)"
            " VALUES (:n, :r, 'EUR', 'SKR03') RETURNING id"
        ),
        {"n": name, "r": (rechtsform or "").strip() or None},
    ).scalar_one()

    db.execute(
        text(
            "INSERT INTO mandant_ust_status (mandant_id, ust_verfahren, kleinunternehmer,"
            " gueltig_ab, grund) VALUES (:m, 'SOLL', false, :ab, 'Ersteinrichtung')"
        ),
        {"m": mandant_id, "ab": date(jahr, 1, 1)},
    )

    wj_id = db.execute(
        text(
            "INSERT INTO wirtschaftsjahr (mandant_id, jahr, beginnt_am, endet_am)"
            " VALUES (:m, :j, :von, :bis) RETURNING id"
        ),
        {"m": mandant_id, "j": jahr, "von": date(jahr, 1, 1), "bis": date(jahr, 12, 31)},
    ).scalar_one()

    _nummernkreise_anlegen(db, wj_id)
    db.execute(
        text("UPDATE benutzer SET mandant_id = :m, updated_at = now() WHERE id = :b"),
        {"m": mandant_id, "b": benutzer_id},
    )
    return mandant_id


def aktuelles_wirtschaftsjahr(db: Session, mandant_id: UUID, jahr: int | None = None) -> UUID:
    """Das Wirtschaftsjahr zu einem Jahr — und legt es an, wenn es fehlt.

    Bisher wurde nur bei der Ersteinrichtung ein Wirtschaftsjahr erzeugt.
    Am 1. Januar scheiterte damit jede Buchung, und der AfA-Lauf funktionierte
    ueberhaupt nur im Gruendungsjahr: Ein Laptop, der ueber drei Jahre
    abzuschreiben ist, kam nie ueber das erste Jahr hinaus.

    Angelegt wird nur ein KALENDERJAHR, und nur wenn die bestehenden Jahre
    ebenfalls Kalenderjahre sind. Bei einem abweichenden Wirtschaftsjahr
    liegen Beginn und Ende nicht auf dem 1.1. und 31.12.; dann waere jede
    automatisch erzeugte Periode falsch, und der Nutzer muss sie selbst
    anlegen. Lieber eine klare Fehlermeldung als ein stillschweigend
    falscher Zeitraum.
    """
    zeile = db.execute(
        text(
            "SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m"
            + (" AND jahr = :j" if jahr else "")
            + " ORDER BY jahr DESC LIMIT 1"
        ),
        {"m": mandant_id, **({"j": jahr} if jahr else {})},
    ).scalar()
    if zeile:
        return zeile

    if jahr is None:
        raise BuchungsFehler("Für diesen Mandanten ist noch kein Wirtschaftsjahr angelegt.")

    vorhanden = db.execute(
        text(
            "SELECT beginnt_am, endet_am FROM wirtschaftsjahr"
            " WHERE mandant_id = :m ORDER BY jahr DESC LIMIT 1"
        ),
        {"m": mandant_id},
    ).first()
    if not vorhanden:
        raise BuchungsFehler("Für diesen Mandanten ist noch kein Wirtschaftsjahr angelegt.")
    if (vorhanden[0].month, vorhanden[0].day) != (1, 1) or (
        vorhanden[1].month,
        vorhanden[1].day,
    ) != (12, 31):
        raise BuchungsFehler(
            f"Das Wirtschaftsjahr {jahr} fehlt. Weil dieser Mandant ein vom "
            "Kalenderjahr abweichendes Wirtschaftsjahr hat, kann es nicht "
            "automatisch angelegt werden — bitte von Hand einrichten."
        )

    wj_id = db.execute(
        text(
            "INSERT INTO wirtschaftsjahr (mandant_id, jahr, beginnt_am, endet_am)"
            " VALUES (:m, :j, :von, :bis)"
            " ON CONFLICT (mandant_id, jahr) DO NOTHING RETURNING id"
        ),
        {"m": mandant_id, "j": jahr, "von": date(jahr, 1, 1), "bis": date(jahr, 12, 31)},
    ).scalar()
    if wj_id is None:
        # Zwei gleichzeitige Buchungen im neuen Jahr: der andere war schneller.
        return db.execute(
            text("SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = :j"),
            {"m": mandant_id, "j": jahr},
        ).scalar_one()

    _nummernkreise_anlegen(db, wj_id)
    return wj_id


def _nummernkreise_anlegen(db: Session, wj_id: UUID) -> None:
    """Beide Zaehler eines Wirtschaftsjahres, immer zusammen.

    Jedes Wirtschaftsjahr hat seinen eigenen Belegnummernkreis — sonst laufen
    die Nummern ueber den Jahreswechsel weiter. Seit Migration 0018 gilt
    dasselbe fuer die Hash-Kette: Sie laeuft je (Mandant, Wirtschaftsjahr), und
    ohne ihren Zaehler laesst sich in diesem Jahr nicht buchen.

    Die beiden Zeilen entstehen deshalb an EINER Stelle. Die Liste der Aufrufer
    ist damit aber nicht geschlossen: `aktuelles_wirtschaftsjahr` hat einen
    Rueckweg, bei dem ein bereits vorhandenes Wirtschaftsjahr zurueckgegeben
    wird, ohne dass `nummernkreis` beruehrt wird. Kein Fremdschluessel und kein
    Trigger erzwingt das Zaehlerpaar; was es absichert, ist der laute Abbruch
    in `kette.kette_vorbereiten`.
    """
    db.execute(
        text(
            "INSERT INTO nummernkreis (wj_id, art, naechste_nr)"
            " VALUES (:wj, 'BELEG', 1), (:wj, 'KETTE', 1)"
            " ON CONFLICT DO NOTHING"
        ),
        {"wj": wj_id},
    )


# ---------------------------------------------------------------------------
# Stammdaten laden
# ---------------------------------------------------------------------------
def steuerschluessel_laden(db: Session, schluessel: str, stichtag: date) -> Steuerschluessel:
    zeile = db.execute(
        text(
            "SELECT schluessel, bezeichnung, art, steuersatz, konto_steuer, konto_gegen,"
            "       vorsteuerabzug, verifiziert, ustva_richtung"
            "  FROM steuerschluessel"
            " WHERE schluessel = :s AND gueltig_ab <= :t"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"s": schluessel, "t": stichtag},
    ).first()
    if not zeile:
        raise BuchungsFehler(f"Steuerschlüssel {schluessel} ist nicht hinterlegt.")
    return Steuerschluessel(
        schluessel=zeile[0],
        bezeichnung=zeile[1],
        art=zeile[2],
        steuersatz=zeile[3],
        konto_steuer=zeile[4],
        konto_gegen=zeile[5],
        vorsteuerabzug=zeile[6],
        verifiziert=zeile[7],
        ustva_richtung=zeile[8],
    )


def konto_pruefen(db: Session, nummer: str) -> tuple[str, bool]:
    """Gibt (Bezeichnung, verifiziert) zurueck. Wirft, wenn das Konto fehlt."""
    zeile = db.execute(
        text(
            "SELECT bezeichnung, verifiziert FROM konto"
            " WHERE nummer = :n AND mandant_id IS NULL LIMIT 1"
        ),
        {"n": nummer},
    ).first()
    if not zeile:
        raise BuchungsFehler(f"Konto {nummer} gibt es im SKR03 nicht.")
    return zeile[0], zeile[1]


# ---------------------------------------------------------------------------
# Erklaer-Hint
# ---------------------------------------------------------------------------
def hint_finden(
    db: Session, *, steuerschluessel: str | None, konto_nr: str | None, stichtag: date
) -> tuple[UUID | None, HintAnzeige]:
    """Loest genau eine Regel auf.

    Reihenfolge: exakte Kontoregel schlaegt Steuerschluesselregel, diese schlaegt
    Kontenklassenregel, und ganz unten steht ein Fallback, der immer passt.
    Es darf nie ein leerer Hint erscheinen — sonst wirkt genau das Feature
    unfertig, mit dem das Produkt wirbt.
    """
    zeile = db.execute(
        text(
            """
            SELECT id, hint_kurz, hint_lang_md, paragraph_referenz, verifiziert
              FROM hint_regel
             WHERE gueltig_ab <= :t AND (gueltig_bis IS NULL OR gueltig_bis >= :t)
               AND (match_steuerschluessel IS NULL OR match_steuerschluessel = :s)
               AND (match_konto_nr IS NULL OR match_konto_nr = :k)
               AND (match_konto_praefix IS NULL OR :k LIKE match_konto_praefix || '%')
             ORDER BY prioritaet DESC, created_at ASC
             LIMIT 1
            """
        ),
        {"t": stichtag, "s": steuerschluessel, "k": konto_nr or ""},
    ).first()
    if not zeile:
        return None, HintAnzeige(
            kurz="Für diesen Fall ist noch keine Erklärung hinterlegt.",
            lang=None,
            paragraph=None,
            verifiziert=False,
        )
    return zeile[0], HintAnzeige(
        kurz=zeile[1], lang=zeile[2], paragraph=zeile[3], verifiziert=zeile[4]
    )


# ---------------------------------------------------------------------------
# Buchen
# ---------------------------------------------------------------------------

def _aktivierungspflicht_pruefen(
    db: Session, *, positionen: Sequence[Position], datum: date
) -> list[str]:
    """Warnt, wenn ein groesserer Betrag direkt in den Aufwand gebucht wird.

    Wer einen Laptop fuer 1.400 Euro auf 4930 Buerobedarf bucht, hat das Jahr
    um 1.400 Euro zu schlecht dargestellt und die drei Folgejahre um je rund
    467 Euro zu gut. Das faellt niemandem auf, bis es der Betriebspruefer
    findet. Deshalb der Hinweis genau in dem Moment, in dem es passiert.

    Nur ein Hinweis, keine Sperre: Eine Reparatur fuer 2.000 Euro ist
    sofort abziehbarer Aufwand, und das kann nur der Mensch entscheiden.

    Geprueft wird jedes Aufwandskonto im Soll einzeln. Bei einer Rechnung mit
    mehreren Positionen ist die Grenze des § 6 Abs. 2 EStG je Wirtschaftsgut
    zu pruefen, nicht auf die Rechnungssumme — zwei Stuehle zu je 600 Euro
    sind zwei geringwertige Wirtschaftsgueter, kein aktivierungspflichtiges
    Anlagegut ueber 1.200 Euro. Die Kontosumme ist dafuer eine Naeherung: Sie
    liegt naeher am Wirtschaftsgut als die Rechnungssumme, trifft es aber
    nicht, wenn zwei Gueter auf dasselbe Konto laufen.
    """
    # Reine Steuerpositionen bleiben aussen vor: Die Grenze ist eine
    # Nettogrenze, und die Vorsteuer ist kein Anschaffungskosten-Bestandteil.
    netto_je_konto: dict[str, Decimal] = {}
    for pos in positionen:
        if pos.soll_haben != "S":
            continue
        if pos.steuerschluessel is None and pos.steuersatz is not None:
            continue
        # Abschreibungskonten sind selbst das Ergebnis einer Aktivierung — dort
        # waere der Hinweis Unsinn.
        if pos.konto_nr.startswith("48"):
            continue
        netto_je_konto[pos.konto_nr] = (
            netto_je_konto.get(pos.konto_nr, Decimal("0.00")) + pos.betrag
        )
    if not netto_je_konto:
        return []

    grenze = db.execute(
        text(
            "SELECT betrag FROM afa_grenze WHERE schluessel = 'GWG_BIS'"
            "   AND gueltig_ab <= :d AND (gueltig_bis IS NULL OR gueltig_bis >= :d)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"d": datum},
    ).scalar()
    if grenze is None:
        return []
    grenze = Decimal(grenze)

    ueberschritten = [nr for nr, netto in netto_je_konto.items() if netto > grenze]
    if not ueberschritten:
        return []

    aufwandskonten = {
        z[0]
        for z in db.execute(
            text(
                "SELECT nummer FROM konto"
                " WHERE mandant_id IS NULL AND art = 'AUFWAND' AND nummer = ANY(:nummern)"
            ),
            {"nummern": ueberschritten},
        ).all()
    }

    return [
        f"{netto_je_konto[nr]} € netto auf Konto {nr}, ein Aufwandskonto — ist das "
        f"aktivierungspflichtig? Was länger als ein Jahr nutzbar ist und über "
        f"{grenze} € netto kostet, gehört ins Anlagevermögen und wird über die "
        "Nutzungsdauer abgeschrieben (§ 7 EStG), nicht sofort abgesetzt. "
        "Verbrauchsmaterial, Reparaturen und Dienstleistungen sind dagegen richtig "
        "hier. Im Zweifel unter „Anlagen und AfA“ erfassen."
        for nr in ueberschritten
        if nr in aufwandskonten
    ]


def kleinunternehmer_beanstandung(
    db: Session,
    *,
    mandant_id: UUID | None,
    schluessel_liste: Sequence[Steuerschluessel | None],
    datum: date,
) -> str | None:
    """Darf dieser Mandant an diesem Tag Vorsteuer ziehen? (§ 19 Abs. 1 S. 4 UStG)

    § 19 UStG schliesst den Vorsteuerabzug aus. Wer als Kleinunternehmer mit
    einem Vorsteuerschluessel bucht, legt eine Forderung ans Finanzamt an, die
    es nicht gibt — und die Buchung ist unveraenderbar. Sie liesse sich nur
    noch stornieren.

    Bisher fiel das erst in der Voranmeldung auf, wo `ustva.py` die Betraege
    zurueckhaelt und benennt. Das ist der richtige zweite Riegel, aber ein
    schlechter erster: Bis dahin stehen die Betraege auf 1576 beziehungsweise
    1577, die Salden sind falsch, und die BWA weist einen zu niedrigen Aufwand
    aus. Der Fehler gehoert dahin, wo er entsteht.

    Drei Faelle, drei Antworten:

    * **Gewoehnliche Vorsteuer** (Schluessel 8, 9): Der Bruttobetrag ist
      Aufwand. Richtig ist Schluessel 0.
    * **Reverse Charge und innergemeinschaftlicher Erwerb mit Abzug**: Die
      Steuer schuldet der Kleinunternehmer sehr wohl (§ 13b Abs. 5, § 1a UStG)
      — nur abziehen darf er sie nicht. Es gibt dafuer eigene Schluessel; der
      Dienst sucht den passenden heraus und nennt ihn.
    * **Kein Status hinterlegt**: keine Beanstandung. Es wird nicht geraten —
      dieselbe konservative Linie wie in `ustva.berechnen`.

    Gibt den Beanstandungstext zurueck oder None.
    """
    if mandant_id is None:
        return None

    betroffen = [
        s
        for s in schluessel_liste
        if s is not None
        and s.vorsteuerabzug
        and (s.art == "VST" or (s.art in {"REVERSE_CHARGE", "IG_ERWERB"} and s.steuersatz))
    ]
    if not betroffen:
        return None

    stand = mandant_dienst.status(db, mandant_id, datum)
    if stand is None or not stand.kleinunternehmer:
        return None

    s = betroffen[0]
    if s.art == "VST":
        return (
            f"Steuerschlüssel {s.schluessel} zieht Vorsteuer ab. Für diesen "
            f"Mandanten ist zum {datum.isoformat()} die Kleinunternehmerregelung "
            "hinterlegt, und § 19 Abs. 1 S. 4 UStG schließt den Vorsteuerabzug "
            "aus: Der Bruttobetrag ist in voller Höhe Aufwand. Bitte mit "
            "Steuerschlüssel 0 buchen."
        )

    ersatz = db.execute(
        text(
            "SELECT schluessel FROM steuerschluessel"
            " WHERE art = :a AND steuersatz = :satz AND NOT vorsteuerabzug"
            "   AND gueltig_ab <= :t AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            # Gibt es mehrere Schluessel ohne Vorsteuerabzug zum selben Satz
            # (Kleinunternehmer: EU-Leistung Zeile 30 gegen uebrige Zeile 32),
            # kommt zuerst der mit derselben Bemessungs-Kennziffer wie der
            # abgewiesene Schluessel — sonst wuerde fuer eine Drittlandsleistung
            # der EU-Schluessel genannt.
            " ORDER BY (ustva_kz_bemessung IS NOT DISTINCT FROM"
            "          (SELECT k.ustva_kz_bemessung FROM steuerschluessel k"
            "            WHERE k.schluessel = :sk AND k.gueltig_ab <= :t"
            "            ORDER BY k.gueltig_ab DESC LIMIT 1)) DESC,"
            "          verifiziert DESC, gueltig_ab DESC, schluessel LIMIT 1"
        ),
        {"a": s.art, "satz": s.steuersatz, "t": datum, "sk": s.schluessel},
    ).scalar()
    hinweis = (
        f" Für diesen Fall ist Steuerschlüssel {ersatz} hinterlegt."
        if ersatz
        else (
            " Ein Schlüssel ohne Vorsteuerabzug ist für diesen Steuersatz noch "
            "nicht hinterlegt — bitte in app/seed/steuerschluessel_offen.csv "
            "ergänzen und laden."
        )
    )
    return (
        f"Steuerschlüssel {s.schluessel} zieht die geschuldete Steuer zugleich "
        "als Vorsteuer ab. Für diesen Mandanten ist zum "
        f"{datum.isoformat()} die Kleinunternehmerregelung hinterlegt: Die "
        "Steuer als Leistungsempfänger ist zu zahlen (§ 13b Abs. 5 bzw. § 1a "
        "UStG), der Abzug besteht nicht (§ 19 Abs. 1 S. 4 UStG)." + hinweis
    )


def _warnungen_sammeln(
    db: Session,
    *,
    schluessel_liste: Sequence[Steuerschluessel | None],
    konten: Sequence[tuple[str, bool]],
    positionen: Sequence[Position],
    datum: date,
    mandant_id: UUID | None = None,
    beleg_id: UUID | None = None,
) -> list[str]:
    """Alle Hinweise zu einem Buchungssatz an EINER Stelle.

    Warum gemeinsam und nicht je Aufrufer: Die Vorschau hatte diese Liste
    frueher allein. Der Buchungsweg kam ohne aus — wer die Vorschau
    uebersprang, buchte einen Laptop ohne jeden Hinweis in den Aufwand.
    Zwei getrennte Listen driften auseinander, ohne dass es auffaellt.
    """
    warnungen: list[str] = []

    gesehene_schluessel: set[str] = set()
    for schluessel in schluessel_liste:
        if schluessel is None or schluessel.verifiziert:
            continue
        if schluessel.schluessel in gesehene_schluessel:
            continue
        gesehene_schluessel.add(schluessel.schluessel)
        warnungen.append(
            f"Der Steuerschlüssel {schluessel.schluessel} ist noch nicht gegen die "
            "DATEV-Originaldokumentation geprüft. Bitte vor dem Buchen bestätigen."
        )

    gesehene_konten: set[str] = set()
    for nr, ok in konten:
        if ok or nr in gesehene_konten:
            continue
        gesehene_konten.add(nr)
        warnungen.append(
            f"Die Bezeichnung von Konto {nr} stammt aus einer maschinellen "
            "Auswertung der SKR03-Unterlagen und ist noch nicht geprüft."
        )

    # In der Vorschau eine Warnung, beim Buchen ein Abbruch: Der Nutzer soll
    # den Satz schon sehen und verstehen koennen, bevor er abgewiesen wird.
    beanstandung = kleinunternehmer_beanstandung(
        db, mandant_id=mandant_id, schluessel_liste=schluessel_liste, datum=datum
    )
    if beanstandung:
        warnungen.append(beanstandung)

    warnungen.extend(_aktivierungspflicht_pruefen(db, positionen=positionen, datum=datum))

    # Der Beleg gegen den gewaehlten Schluessel (EUR_MVP0.md S1.3). Steht am
    # Ende, weil er der einzige Hinweis ist, der von aussen kommt: Die drei
    # darueber folgen aus den Stammdaten, dieser aus dem, was auf dem Papier
    # steht. Ohne Beleg gibt es nichts zu vergleichen, und der Dienst gibt
    # dann eine leere Liste zurueck.
    warnungen.extend(
        plausibilitaet.steuersatz_warnungen(
            db,
            mandant_id=mandant_id,
            beleg_id=beleg_id,
            schluessel_liste=schluessel_liste,
        )
    )
    return warnungen


# ---------------------------------------------------------------------------
# Vom Steuersatz zum Steuerschluessel
# ---------------------------------------------------------------------------
def schluessel_fuer_satz(
    db: Session, *, konto_nr: str, soll_haben: str, satz: Decimal, datum: date
) -> str:
    """Welcher Steuerschluessel gehoert zu diesem Satz auf diesem Konto?

    Auf dem Beleg steht ein Satz, kein Schluessel. Ob er Vorsteuer oder
    Umsatzsteuer bedeutet, haengt daran, was gebucht wird:

      Aufwandskonto   -> Vorsteuer   (§ 15 Abs. 1 S. 1 Nr. 1 UStG)
      Ertragskonto    -> Umsatzsteuer (§ 1 Abs. 1 Nr. 1 UStG)

    und zwar unabhaengig von der Seite: Eine Erloesminderung steht im Soll
    und mindert trotzdem die Umsatzsteuer, eine Erstattung vom Lieferanten
    steht im Haben und mindert die Vorsteuer.

    Ein Konto, das weder Aufwand noch Ertrag ist (Anlagegut, Forderung,
    durchlaufender Posten), verraet es nicht selbst. Dort entscheidet die
    Seite: im Soll kommt etwas herein — Vorsteuer —, im Haben geht etwas
    hinaus — Umsatzsteuer. Das trifft den Kauf einer Anlage und ihren Verkauf.

    Ein Zahlungsmittelkonto traegt nie Steuer. Stuende der Satz dort, wuerde
    die Steuer aus der Bankzeile herausgerechnet, und die Bank taeuchte in
    der Voranmeldung auf.

    Gewaehlt wird nur ein GEPRUEFTER Schluessel, und nur wenn genau einer
    passt. Sonderfaelle (§ 13b, innergemeinschaftlicher Erwerb, nicht
    abziehbare Vorsteuer) waehlt der Nutzer weiter ausdruecklich.
    """
    zeile = db.execute(
        text(
            "SELECT art, geldkonto FROM konto"
            " WHERE nummer = :n AND mandant_id IS NULL LIMIT 1"
        ),
        {"n": konto_nr},
    ).first()
    if not zeile:
        raise BuchungsFehler(f"Konto {konto_nr} gibt es im SKR03 nicht.")
    kontoart, geldkonto = zeile
    if geldkonto:
        raise BuchungsFehler(
            f"Konto {konto_nr} ist ein Zahlungsmittelkonto und trägt keine "
            "Steuer. Die Steuer gehört zum Aufwands- oder Erlöskonto — "
            "bitte Konto und Gegenkonto tauschen oder die Steuer dort angeben."
        )

    if kontoart == "AUFWAND":
        steuerart = "VST"
    elif kontoart == "ERTRAG":
        steuerart = "UST"
    else:
        steuerart = "VST" if soll_haben == "S" else "UST"

    treffer = db.execute(
        text(
            "SELECT DISTINCT schluessel FROM steuerschluessel"
            " WHERE art = :a AND steuersatz = :s AND verifiziert"
            "   AND vorsteuerabzug"
            "   AND gueltig_ab <= :t AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
        ),
        {"a": steuerart, "s": satz, "t": datum},
    ).all()
    wort = "Vorsteuer" if steuerart == "VST" else "Umsatzsteuer"
    if not treffer:
        raise BuchungsFehler(
            f"Für {wort} zu {satz.normalize():f} % ist am {datum:%d.%m.%Y} kein "
            "geprüfter Steuerschlüssel hinterlegt. Bitte den Schlüssel von Hand "
            "wählen."
        )
    if len(treffer) > 1:
        raise BuchungsFehler(
            f"Für {wort} zu {satz.normalize():f} % passen mehrere Steuerschlüssel "
            f"({', '.join(sorted(t[0] for t in treffer))}). Bitte von Hand wählen."
        )
    return treffer[0][0]


def _saetze_aufloesen(
    db: Session, zeilen: Sequence[ZeileEingabe], datum: date
) -> list[ZeileEingabe]:
    """Ersetzt in jeder Zeile den Steuersatz durch den passenden Schluessel.

    Danach sehen alle weiteren Schritte — Stammdatenpruefung, Warnungen,
    Kleinunternehmer-Sperre — dieselben Zeilen wie bei von Hand gewaehltem
    Schluessel. Die Automatik ist damit kein zweiter Buchungsweg.
    """
    ergebnis: list[ZeileEingabe] = []
    for zeile in zeilen:
        if zeile.steuersatz is None:
            ergebnis.append(zeile)
            continue
        if zeile.steuerschluessel:
            raise BuchungsFehler(
                "Bitte je Zeile entweder einen Steuersatz oder einen "
                "Steuerschlüssel angeben, nicht beides."
            )
        if zeile.steuersatz <= 0:
            ergebnis.append(replace(zeile, steuersatz=None))
            continue
        schluessel = schluessel_fuer_satz(
            db,
            konto_nr=zeile.konto_nr,
            soll_haben=zeile.soll_haben,
            satz=zeile.steuersatz,
            datum=datum,
        )
        ergebnis.append(replace(zeile, steuerschluessel=schluessel, steuersatz=None))
    return ergebnis


# ---------------------------------------------------------------------------
# Erfassungszeilen aufloesen
# ---------------------------------------------------------------------------
def _zeilen_aufloesen(
    db: Session, zeilen: Sequence[ZeileEingabe], datum: date
) -> tuple[
    list[Erfassungszeile],
    list[tuple[str, bool]],
    list[Steuerschluessel | None],
    dict[str, str],
]:
    """Prueft jede Zeile gegen die Stammdaten.

    Gibt zurueck: die aufgeloesten Erfassungszeilen, die beruehrten Konten mit
    ihrem Pruefstand, die geladenen Steuerschluessel je Zeile und die
    Kontobezeichnungen fuer die Anzeige.
    """
    if not zeilen:
        raise BuchungsFehler("Bitte mindestens eine Buchungszeile angeben.")

    erfassung: list[Erfassungszeile] = []
    konten: list[tuple[str, bool]] = []
    schluessel_liste: list[Steuerschluessel | None] = []
    bezeichnungen: dict[str, str] = {}

    for zeile in zeilen:
        if zeile.soll_haben not in ("S", "H"):
            raise BuchungsFehler(
                f"Unbekannte Buchungsseite {zeile.soll_haben!r}. Erlaubt sind S und H."
            )
        bezeichnung, geprueft = konto_pruefen(db, zeile.konto_nr)
        bezeichnungen[zeile.konto_nr] = bezeichnung
        konten.append((zeile.konto_nr, geprueft))

        schluessel = (
            steuerschluessel_laden(db, zeile.steuerschluessel, datum)
            if zeile.steuerschluessel
            else None
        )
        schluessel_liste.append(schluessel)
        erfassung.append(
            Erfassungszeile(zeile.konto_nr, zeile.soll_haben, zeile.betrag, schluessel)
        )

    return erfassung, konten, schluessel_liste, bezeichnungen


def _bezeichnung(db: Session, zwischenspeicher: dict[str, str], nummer: str) -> str:
    """Kontobezeichnung mit Zwischenspeicher.

    Die erzeugten Steuerpositionen bringen Konten mit, die in keiner
    Erfassungszeile stehen (1576, 1776). Ohne Zwischenspeicher entstuende je
    Position eine eigene Abfrage.
    """
    if nummer not in zwischenspeicher:
        zwischenspeicher[nummer] = konto_pruefen(db, nummer)[0]
    return zwischenspeicher[nummer]


def _summen(positionen: Sequence[Position]) -> tuple[Decimal, Decimal]:
    soll = sum((p.betrag for p in positionen if p.soll_haben == "S"), Decimal("0.00"))
    haben = sum((p.betrag for p in positionen if p.soll_haben == "H"), Decimal("0.00"))
    return soll, haben


def _kurzform_zeilen(
    schluessel: Steuerschluessel,
    *,
    soll_konto: str,
    haben_konto: str,
    brutto: Decimal,
) -> list[ZeileEingabe]:
    """Der einfache Buchungssatz als zwei Erfassungszeilen.

    Welche Seite den Steuerschluessel traegt, haengt an der Steuerart — bei
    Umsatzsteuer die Erloesseite, sonst die Aufwandsseite. Das Gegenkonto
    bekommt keinen Schluessel, sonst taeuchte die Bank in der
    Umsatzsteuer-Voranmeldung auf.
    """
    kennung = schluessel.schluessel
    if schluessel.art in {"OHNE", "STEUERFREI"} or not schluessel.steuersatz:
        # Ohne Steuerbetrag gibt es keine Steuerseite, an der sich festmachen
        # liesse, welche Zeile den Schluessel traegt. Bisher bekamen ihn
        # deshalb BEIDE — was harmlos war, solange kein solcher Schluessel eine
        # UStVA-Kennziffer hatte.
        #
        # Seit es Kz 60, 21 und 41 gibt, ist es das nicht mehr: Die Auswertung
        # zaehlt die Umsatzseite positiv und die Gegenseite negativ, beide
        # heben sich auf, und die Kennziffer stuende auf 0,00 € — bei einem
        # Umsatz, den es gegeben hat. Traegt der Schluessel eine Richtung, geht
        # er deshalb nur auf diese Seite.
        if schluessel.ustva_richtung == "H":
            return [
                ZeileEingabe(soll_konto, "S", brutto, None),
                ZeileEingabe(haben_konto, "H", brutto, kennung),
            ]
        if schluessel.ustva_richtung == "S":
            return [
                ZeileEingabe(soll_konto, "S", brutto, kennung),
                ZeileEingabe(haben_konto, "H", brutto, None),
            ]
        return [
            ZeileEingabe(soll_konto, "S", brutto, kennung),
            ZeileEingabe(haben_konto, "H", brutto, kennung),
        ]
    if schluessel.art == "UST":
        return [
            ZeileEingabe(soll_konto, "S", brutto, None),
            ZeileEingabe(haben_konto, "H", brutto, kennung),
        ]
    return [
        ZeileEingabe(soll_konto, "S", brutto, kennung),
        ZeileEingabe(haben_konto, "H", brutto, None),
    ]


# ---------------------------------------------------------------------------
# Vorschau
# ---------------------------------------------------------------------------
def vorschau_zeilen(
    db: Session,
    *,
    zeilen: Sequence[ZeileEingabe],
    datum: date,
    mandant_id: UUID | None = None,
    beleg_id: UUID | None = None,
) -> dict:
    """Berechnet den Buchungssatz aus n Zeilen, OHNE zu speichern.

    `beleg_id` ist der bereits abgelegte Beleg zu diesem Vorgang. Er wird hier
    zu nichts gebraucht ausser fuer die Plausibilitaetspruefung S1.3 — und
    genau dafuer muss er hier stehen: Eine Buchung ist unveraenderbar, ein
    Widerspruch zwischen Beleg und Schluessel gehoert deshalb in die Vorschau
    und nicht in die Meldung danach.

    Anders als beim Buchen ist ein Satz, der nicht aufgeht, hier **kein
    Fehler**: Die Maske muss den halbfertigen Stand samt Differenz anzeigen
    koennen, sonst kann sie nicht sagen, wie viel zum Ausgleich fehlt
    (EUR_MVP0.md S1.2 — „speichert erst, wenn Soll- und Habensumme
    uebereinstimmen“). Ausgeglichen wird deshalb nur gemeldet, nicht erzwungen.
    """
    zeilen = _saetze_aufloesen(db, zeilen, datum)
    erfassung, konten, schluessel_liste, bezeichnungen = _zeilen_aufloesen(db, zeilen, datum)

    try:
        positionen = positionen_aus_zeilen(erfassung)
    except SteuerFehler as fehler:
        raise BuchungsFehler(str(fehler)) from fehler

    hints = [
        hint_finden(
            db, steuerschluessel=z.steuerschluessel, konto_nr=z.konto_nr, stichtag=datum
        )[1]
        for z in zeilen
    ]

    soll, haben = _summen(positionen)
    erste_soll = next((z for z in zeilen if z.soll_haben == "S"), None)
    erste_haben = next((z for z in zeilen if z.soll_haben == "H"), None)
    erster_schluessel = next((s for s in schluessel_liste if s is not None), None)

    return {
        "positionen": [
            {
                "position_nr": p.position_nr,
                "konto_nr": p.konto_nr,
                "konto_bezeichnung": _bezeichnung(db, bezeichnungen, p.konto_nr),
                "soll_haben": p.soll_haben,
                "betrag": str(p.betrag),
                "steuersatz": str(p.steuersatz) if p.steuersatz else None,
            }
            for p in positionen
        ],
        "zeilen": [
            {
                "konto_nr": z.konto_nr,
                "konto_bezeichnung": bezeichnungen[z.konto_nr],
                "soll_haben": z.soll_haben,
                "betrag": str(z.betrag),
                "steuerschluessel": z.steuerschluessel,
                "steuerschluessel_bezeichnung": (
                    schluessel_liste[i].bezeichnung if schluessel_liste[i] else None
                ),
                "hint": {
                    "kurz": hints[i].kurz,
                    "lang": hints[i].lang,
                    "paragraph": hints[i].paragraph,
                    "verifiziert": hints[i].verifiziert,
                },
            }
            for i, z in enumerate(zeilen)
        ],
        "summe_soll": str(soll),
        "summe_haben": str(haben),
        "differenz": str(soll - haben),
        "ausgeglichen": soll == haben and len(positionen) >= 2,
        # Die drei folgenden Felder beschreiben den einfachen Buchungssatz und
        # bleiben fuer die Kurzform erhalten. Bei mehr als zwei Zeilen sind sie
        # nur noch eine Naeherung — die Maske liest dann `zeilen`.
        "soll_bezeichnung": bezeichnungen[erste_soll.konto_nr] if erste_soll else None,
        "haben_bezeichnung": bezeichnungen[erste_haben.konto_nr] if erste_haben else None,
        "steuerschluessel_bezeichnung": (
            erster_schluessel.bezeichnung if erster_schluessel else None
        ),
        "hint": {
            "kurz": hints[0].kurz,
            "lang": hints[0].lang,
            "paragraph": hints[0].paragraph,
            "verifiziert": hints[0].verifiziert,
        },
        "warnungen": _warnungen_sammeln(
            db,
            schluessel_liste=schluessel_liste,
            konten=konten,
            positionen=positionen,
            datum=datum,
            mandant_id=mandant_id,
            beleg_id=beleg_id,
        ),
    }


def vorschau(
    db: Session,
    *,
    soll_konto: str,
    haben_konto: str,
    brutto: Decimal,
    steuerschluessel: str,
    datum: date,
    mandant_id: UUID | None = None,
    beleg_id: UUID | None = None,
) -> dict:
    """Vorschau fuer den einfachen Buchungssatz: ein Konto gegen ein Konto.

    Kurzform von `vorschau_zeilen`. Sie bleibt bestehen, weil der AfA-Lauf und
    der E-Rechnungs-Vorschlag den einfachen Fall erzeugen und nicht jedes Mal
    zwei Zeilen zusammenbauen sollen.
    """
    schluessel = steuerschluessel_laden(db, steuerschluessel, datum)
    zeilen = _kurzform_zeilen(
        schluessel, soll_konto=soll_konto, haben_konto=haben_konto, brutto=brutto
    )
    return vorschau_zeilen(
        db, zeilen=zeilen, datum=datum, mandant_id=mandant_id, beleg_id=beleg_id
    )


# ---------------------------------------------------------------------------
# Buchen
# ---------------------------------------------------------------------------
def _beleg_pruefen(db: Session, mandant_id: UUID, beleg_id: UUID | None) -> None:
    """Gehoert der Beleg diesem Mandanten?

    Der Fremdschluessel `buchung.beleg_id -> beleg(id)` (Migration 0001)
    kennt den Mandanten nicht: Er laesst JEDE gueltige Beleg-ID zu, auch die
    eines fremden Mandanten. Bis hierher kam die ID aus dem unmittelbar
    vorangegangenen Upload, war also zwangslaeufig die eigene. Seit der
    Belegeingang sie in der Adresszeile an die Maske weiterreicht
    (`/buchen?beleg=...`), steht sie an einer Stelle, die jeder aendern kann.

    Die Datei bekaeme ein Fremder dadurch nicht zu sehen — `belege.abrufen`
    filtert nach Mandant. Es entstuende aber eine Buchung, die auf einen
    Beleg verweist, der ihr nicht gehoert, und die ist unveraenderbar
    (§ 146 Abs. 4 AO): Der falsche Bezug liesse sich nur noch durch Storno
    aus der Welt schaffen.
    """
    if beleg_id is None:
        return
    # Seit Migration 0047 haelt kein Fremdschluessel den Beleg mehr fest. Bis
    # zum Ende dieser Transaktion darf ihn niemand loeschen (AUDIT-01).
    sperre.beleg_benutzen(db, beleg_id)
    gehoert = db.execute(
        text("SELECT 1 FROM beleg WHERE id = :b AND mandant_id = :m"),
        {"b": beleg_id, "m": mandant_id},
    ).first()
    if not gehoert:
        raise BuchungsFehler(
            "Dieser Beleg gehoert nicht zu diesem Mandanten und kann nicht "
            "zugeordnet werden."
        )


def buchen_zeilen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    zeilen: Sequence[ZeileEingabe],
    datum: date,
    buchungstext: str,
    belegdatum: date | None = None,
    leistungsdatum: date | None = None,
    beleg_id: UUID | None = None,
    ip: str | None = None,
) -> Buchungsergebnis:
    """Schreibt einen Buchungssatz aus n Zeilen. Danach ist er unveraenderbar.

    Der Ausgleich wird hier erzwungen — anders als in der Vorschau. Der
    Datenbank-Trigger prueft dasselbe noch einmal; die Pruefung hier existiert,
    damit der Nutzer einen erklaerenden Satz sieht statt eines Datenbankfehlers.
    """
    if not buchungstext.strip():
        raise BuchungsFehler("Bitte einen Buchungstext angeben.")

    _beleg_pruefen(db, mandant_id, beleg_id)

    wj_id = aktuelles_wirtschaftsjahr(db, mandant_id, datum.year)
    zeilen = _saetze_aufloesen(db, zeilen, datum)
    erfassung, konten, schluessel_liste, _ = _zeilen_aufloesen(db, zeilen, datum)

    # Vor dem Rechnen: Ein Kleinunternehmer darf keine Vorsteuer buchen
    # (§ 19 Abs. 1 S. 4 UStG). Hier ein Abbruch und nicht nur eine Warnung,
    # weil die Buchung danach unveraenderbar ist — ein Hinweis, den man
    # wegklicken kann, kostet hinterher eine Stornobuchung.
    beanstandung = kleinunternehmer_beanstandung(
        db, mandant_id=mandant_id, schluessel_liste=schluessel_liste, datum=datum
    )
    if beanstandung:
        raise BuchungsFehler(beanstandung)

    try:
        positionen = positionen_aus_zeilen(erfassung)
        pruefe_ausgeglichen(positionen)
    except SteuerFehler as fehler:
        raise BuchungsFehler(str(fehler)) from fehler

    # Belegnummer aus dem Zaehler, in derselben Transaktion. Keine SEQUENCE:
    # die reisst bei jedem Rollback eine Luecke, und GoBD verlangt
    # Vollstaendigkeit (Befund GOBD-09).
    beleg_nr = db.execute(
        text(
            "UPDATE nummernkreis SET naechste_nr = naechste_nr + 1"
            " WHERE wj_id = :wj AND art = 'BELEG' RETURNING naechste_nr - 1"
        ),
        {"wj": wj_id},
    ).scalar()
    if beleg_nr is None:
        raise BuchungsFehler("Für dieses Wirtschaftsjahr ist kein Nummernkreis angelegt.")

    # Ein Hint je Erfassungszeile — nicht einer je Buchung. Wer eine Rechnung
    # mit Bewirtungsanteil bucht, braucht die Erklaerung an der Zeile 4654,
    # nicht am Bankkonto in Zeile 1 (E_RECHNUNG.md § 91).
    hint_je_zeile = [
        hint_finden(
            db, steuerschluessel=z.steuerschluessel, konto_nr=z.konto_nr, stichtag=datum
        )[0]
        for z in zeilen
    ]

    # --- Hash-Kette ------------------------------------------------------
    # Reihenfolge: erst 'BELEG' (oben), dann 'KETTE'. Zwei Zaehlerzeilen in
    # fester Ordnung; bei umgekehrter Reihenfolge in einem der beiden
    # Schreibpfade entstuende ein Deadlock.
    platz = kette_dienst.kette_vorbereiten(db, mandant_id=mandant_id, wj_id=wj_id)

    # EIN Zeitwert je Buchung, aus der Datenbank. Er geht an erfasst_am UND
    # created_at und wird genauso gehasht. Die Zeitquelle bleibt damit die
    # Serveruhr (GoBD-Nachweiszeitpunkt, NTP-synchronisiert) statt zur Uhr des
    # Anwendungsprozesses zu werden — und der Wert ist trotzdem VOR dem INSERT
    # bekannt und damit hashbar. Aus einem DB-DEFAULT waere er das nicht.
    jetzt = db.execute(text("SELECT now()")).scalar_one()

    text_kanonisch = kette_dienst.text_normalisieren(buchungstext)

    # Die Positionsdicts werden VOR dem Hashen vollstaendig gebaut und danach
    # unveraendert als INSERT-Parameter gebunden. Es gibt damit keinen Weg, den
    # Hash ueber andere Werte zu bilden als die geschriebenen.
    positions_daten = [
        {
            "position_nr": pos.position_nr,
            "konto_nr": pos.konto_nr,
            "soll_haben": pos.soll_haben,
            "betrag": pos.betrag,
            "steuerschluessel": pos.steuerschluessel,
            "steuersatz": pos.steuersatz,
            "steuerbetrag": pos.steuerbetrag,
            "oss_land_code": None,
            # Erzeugte Steuerpositionen tragen keinen Hint: Sie entsprechen
            # keiner Eingabe des Nutzers, und die Kontoregel zu 1576 steht
            # ohnehin schon an der Zeile, aus der sie entstanden sind.
            "hint_regel_id": (
                None if pos.zeile_nr is None else hint_je_zeile[pos.zeile_nr]
            ),
        }
        for pos in positionen
    ]

    kopf_daten = {
        "mandant_id": mandant_id,
        "wj_id": wj_id,
        "beleg_nr": beleg_nr,
        "buchungsdatum": datum,
        "belegdatum": belegdatum or datum,
        "leistungsdatum": leistungsdatum,
        "ust_periode": f"{datum.year:04d}-{datum.month:02d}",
        "wirtschaftliche_zuordnung_wj_id": None,
        "buchungstext": text_kanonisch,
        "waehrung": "EUR",
        "betrag_waehrung": None,
        "umrechnungskurs": Decimal("1.000000"),
        "kursdatum": None,
        "kursquelle": None,
        "beleg_id": beleg_id,
        "stornobuchung_von_id": None,
        "erfasst_am": jetzt,
        "created_at": jetzt,
        "created_by": benutzer_id,
        "hash_algo": kette_dienst.FASSUNG,
        "kette_seq": platz.kette_seq,
    }
    kopf_daten["hash"] = kette_dienst.buchung_hash(
        platz.hash_prev, kopf_daten, positions_daten
    )
    kopf_daten["hash_prev"] = platz.hash_prev

    buchung_id = db.execute(
        text(
            "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, belegdatum,"
            " leistungsdatum, ust_periode, wirtschaftliche_zuordnung_wj_id, buchungstext,"
            " waehrung, betrag_waehrung, umrechnungskurs, kursdatum, kursquelle,"
            " beleg_id, stornobuchung_von_id, erfasst_am, created_at, created_by,"
            " created_ip, hash_prev, hash, hash_algo, kette_seq)"
            " VALUES (:m, :wj, :nr, :d, :bd, :ld, :periode, :wzwj, :txt,"
            " :waehrung, :betrag_waehrung, :kurs, :kursdatum, :kursquelle,"
            " :beleg, :storno_von, :erfasst_am, :created_at, :u,"
            " :ip, :hash_prev, :hash, :hash_algo, :kette_seq)"
            " RETURNING id"
        ),
        {
            "m": mandant_id,
            "wj": wj_id,
            "nr": beleg_nr,
            "d": datum,
            "bd": belegdatum or datum,
            # NULL heisst ab hier: nicht erfasst. Der Ersatzwert steht jetzt
            # sichtbar im Lesefilter der UStVA (COALESCE), nicht unsichtbar in
            # der Zeile. An den Zahlen aendert das nichts — COALESCE liefert
            # dasselbe. Es entscheidet aber darueber, ob die App zwischen
            # „erfasst" und „ersetzt" unterscheiden und ihre eigene Luecke
            # benennen kann. Solange der Ersatzwert hier stand, war jede Zeile
            # aus diesem Dienst ungleich NULL und die Luecke unsichtbar.
            #
            # `belegdatum` behaelt seinen Ersatzwert bewusst: dieselbe
            # Fabrikation, aber es haengt an keinem Rechenweg. Tragend wird es
            # erst mit der Vorsteuerregel (§ 15 Abs. 1 S. 1 Nr. 1 UStG,
            # docs/EUR_MVP0.md:138) — dann faellt es mit.
            "ld": leistungsdatum,
            "periode": kopf_daten["ust_periode"],
            "wzwj": None,
            "txt": text_kanonisch,
            "waehrung": "EUR",
            "betrag_waehrung": None,
            "kurs": kopf_daten["umrechnungskurs"],
            "kursdatum": None,
            "kursquelle": None,
            "beleg": beleg_id,
            "storno_von": None,
            "erfasst_am": jetzt,
            "created_at": jetzt,
            "u": benutzer_id,
            "ip": ip,
            "hash_prev": kopf_daten["hash_prev"],
            "hash": kopf_daten["hash"],
            "hash_algo": kopf_daten["hash_algo"],
            "kette_seq": kopf_daten["kette_seq"],
        },
    ).scalar_one()

    for pos_daten in positions_daten:
        db.execute(
            text(
                "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr, soll_haben,"
                " betrag, steuerschluessel, steuersatz, steuerbetrag, oss_land_code,"
                " hint_regel_id)"
                " VALUES (:b, :position_nr, :konto_nr, :soll_haben, :betrag,"
                " :steuerschluessel, :steuersatz, :steuerbetrag, :oss_land_code,"
                " :hint_regel_id)"
            ),
            {"b": buchung_id, **pos_daten},
        )

    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, ip, aktion, objekt_typ, objekt_id)"
            " VALUES (:m, :u, :ip, 'CREATE_BUCHUNG', 'BUCHUNG', :o)"
        ),
        {"m": mandant_id, "u": benutzer_id, "ip": ip, "o": buchung_id},
    )
    return Buchungsergebnis(
        buchung_id=buchung_id,
        warnungen=_warnungen_sammeln(
            db,
            schluessel_liste=schluessel_liste,
            konten=konten,
            positionen=positionen,
            datum=datum,
            mandant_id=mandant_id,
            beleg_id=beleg_id,
        ),
    )


def buchen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    soll_konto: str,
    haben_konto: str,
    brutto: Decimal,
    steuerschluessel: str,
    datum: date,
    buchungstext: str,
    belegdatum: date | None = None,
    leistungsdatum: date | None = None,
    beleg_id: UUID | None = None,
    ip: str | None = None,
) -> Buchungsergebnis:
    """Kurzform: ein Sollkonto gegen ein Habenkonto.

    Bleibt bestehen, weil der AfA-Lauf und die Demodaten genau diesen Fall
    erzeugen. Gerechnet und geschrieben wird in `buchen_zeilen` — zwei Wege in
    dieselbe unveraenderbare Tabelle waeren einer zu viel.
    """
    schluessel = steuerschluessel_laden(db, steuerschluessel, datum)
    return buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=_kurzform_zeilen(
            schluessel, soll_konto=soll_konto, haben_konto=haben_konto, brutto=brutto
        ),
        datum=datum,
        buchungstext=buchungstext,
        belegdatum=belegdatum,
        leistungsdatum=leistungsdatum,
        beleg_id=beleg_id,
        ip=ip,
    )


def journal(db: Session, mandant_id: UUID, grenze: int = 100) -> list[dict]:
    """Alle Buchungen chronologisch, mit Positionen und Stornokennzeichen.

    Chronologisch nach dem BUCHUNGSDATUM. Die Belegnummer taugt dafuer nicht:
    sie beginnt in jedem Wirtschaftsjahr wieder bei 1, und danach sortiert
    stand das Jahr mit den meisten Buchungen oben statt des juengsten.
    """
    zeilen = db.execute(
        text(
            """
            SELECT b.id, b.beleg_nr, b.buchungsdatum, b.buchungstext,
                   s.storniert, s.ist_stornobuchung, b.beleg_id,
                   p.position_nr, p.konto_nr, k.bezeichnung, p.soll_haben,
                   p.betrag, p.steuerschluessel
              FROM buchung b
              JOIN buchung_status s ON s.id = b.id
              JOIN buchungsposition p ON p.buchung_id = b.id
              LEFT JOIN konto k ON k.nummer = p.konto_nr AND k.mandant_id IS NULL
             WHERE b.mandant_id = :m
             -- Chronologisch heisst nach dem Datum, nicht nach der
             -- Belegnummer: Der Nummernkreis beginnt in JEDEM Wirtschaftsjahr
             -- wieder bei 1 (siehe nummernkreis, je wj_id). Nach beleg_nr
             -- sortiert stand deshalb das Jahr mit den meisten Buchungen oben
             -- — bei den Demodaten dauerhaft 2025 vor 2026.
             --
             -- erfasst_am als zweiter Schluessel, damit zwei Buchungen
             -- desselben Tages in der Reihenfolge ihrer Erfassung stehen;
             -- beleg_nr als dritter, damit die Reihenfolge ueberhaupt
             -- eindeutig ist.
             ORDER BY b.buchungsdatum DESC, b.erfasst_am DESC,
                      b.beleg_nr DESC, p.position_nr ASC
             LIMIT :grenze
            """
        ),
        {"m": mandant_id, "grenze": grenze * 6},
    ).all()

    nach_id: dict[UUID, dict] = {}
    for z in zeilen:
        eintrag = nach_id.setdefault(
            z[0],
            {
                "id": str(z[0]),
                "beleg_nr": z[1],
                "buchungsdatum": z[2].isoformat(),
                "buchungstext": z[3],
                "storniert": z[4],
                "ist_stornobuchung": z[5],
                "beleg_id": str(z[6]) if z[6] else None,
                "positionen": [],
            },
        )
        eintrag["positionen"].append(
            {
                "position_nr": z[7],
                "konto_nr": z[8],
                "konto_bezeichnung": z[9],
                "soll_haben": z[10],
                "betrag": str(z[11]),
                "steuerschluessel": z[12],
            }
        )
    return list(nach_id.values())[:grenze]

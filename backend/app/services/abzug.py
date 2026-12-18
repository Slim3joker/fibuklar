"""Beschraenkt abziehbare Betriebsausgaben: Bewirtung und Geschenke (S6.14).

§ 4 Abs. 5 S. 1 EStG:

    Nr. 2  Bewirtung aus geschaeftlichem Anlass — 70 % abziehbar, 30 % nicht.
           Die Vorsteuer bleibt zu 100 % abziehbar (§ 15 Abs. 1a S. 2 UStG).
    Nr. 1  Geschenke an Geschaeftspartner — abziehbar nur, wenn die Summe je
           Empfaenger und Wirtschaftsjahr die Freigrenze nicht ueberschreitet
           (50 EUR seit 2024). Freigrenze, nicht Freibetrag: ein Cent darueber,
           und die GESAMTE Zuwendung ist nicht abziehbar — und mit ihr die
           Vorsteuer (§ 15 Abs. 1a S. 1 UStG).

Dieser Dienst bucht nicht selbst anders als jede andere Buchung: Er baut die
Zeilen und gibt sie an `buchen.buchen_zeilen`, denselben Weg wie Maske,
Bankimport und KI-Freigabe. Was er hinzufuegt, ist die Rechnung davor (wie
teilen, welches Konto) und das Protokoll danach (`bewirtung`, `geschenk`),
das die Aufzeichnungspflicht des § 4 Abs. 7 EStG erfuellt.

Drei Dinge, an denen die Sache still falsch wuerde:

**Der USt-Status entscheidet ueber die Bemessung.** Ein Kleinunternehmer hat
keinen Vorsteuerabzug; bei ihm ist die Umsatzsteuer Betriebsausgabe
(§ 9b Abs. 1 EStG). Die 70/30-Teilung laeuft dann auf das Brutto, und die
Geschenke-Freigrenze wird am Bruttowert gemessen (R 9b Abs. 2 S. 3 EStR).
Beim Regelunternehmer teilt sich das Netto, die Vorsteuer bleibt ganz — und
die Freigrenze misst netto. Wer das stur netto rechnet, verschenkt jedem
Kleinunternehmer 70 % der Umsatzsteuer als Betriebsausgabe.

**Die Freigrenze kumuliert.** Nicht das einzelne Geschenk zaehlt, sondern
die Summe an denselben Empfaenger im Jahr. Deshalb braucht jedes Geschenk
einen Empfaenger, und das dritte Geschenk zu 20 EUR kann die beiden ersten
nachtraeglich nicht abziehbar machen. Weil Buchungen unveraenderbar sind,
kann der Dienst die frueheren nicht umbuchen — er nennt sie und verlangt
Storno und Neubuchung.

**Nichts erfinden.** Prozentsatz, Freigrenze, Konten und Geltungszeitraeume
stehen in `abzugsregel` mit `verifiziert = false`, bis sie in der Kanzlei
geprueft sind. Der Vorbehalt wird in jede Antwort durchgereicht.

Zur Ablage: Was dieser Dienst aufzeichnet, sind ueberwiegend Angaben ueber
Dritte — wer bewirtet wurde, worum es ging, wer beschenkt wurde. Die
Aufzeichnung ist pflichtig (§ 4 Abs. 7 EStG, Art. 6 Abs. 1 lit. c DSGVO), die
Ablage im Klartext war es nicht: `teilnehmer_enc`, `anlass_enc` und
`empfaenger_enc` sind seit Migration 0026 verschluesselt (Art. 32 DSGVO).
Suchen und Gruppieren nach dem Empfaenger laeuft seither ueber den Blindindex
`empfaenger_hmac` — siehe `empfaenger_index` weiter unten. Offen im Klartext
bleiben `ort` und `gegenstand`: der Bewirtungsbetrieb und die verschenkte
Sache sind keine Angaben ueber eine natuerliche Person.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sicherheit as sec
from app.services import buchen as buch
from app.services import mandant as mandant_dienst
from app.services import steuerlogik
from app.services.buchen import BuchungsFehler, ZeileEingabe

CENT = Decimal("0.01")

# Zweck des Blindindex ueber den Empfaengernamen (Migration 0026). Geht in die
# Schluesselableitung ein; aendert er sich, sind die Altdaten nicht mehr
# auffindbar — deshalb eine Konstante und kein Literal an drei Stellen.
ZWECK_EMPFAENGER = "geschenk.empfaenger"

ANLASS_ARTEN = ("GESCHAEFTLICH", "MITARBEITER")

# Welche Regel gilt fuer welchen Bewirtungsanlass.
_BEWIRTUNG_REGEL = {
    "GESCHAEFTLICH": "BEWIRTUNG_GESCHAEFTLICH",
    "MITARBEITER": "BEWIRTUNG_MITARBEITER",
}


@dataclass(frozen=True)
class Regel:
    art: str
    bezeichnung: str
    abziehbar_prozent: Decimal | None
    freigrenze: Decimal | None
    konto_abziehbar: str
    konto_nicht_abziehbar: str | None
    paragraph: str
    rechtsgrundlage: str
    erlaeuterung: str | None
    verifiziert: bool


@dataclass(frozen=True)
class Nachweis:
    """Die Angaben nach § 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG."""

    ort: str | None
    teilnehmer: str | None
    anlass: str | None


# ---------------------------------------------------------------------------
# Regeln
# ---------------------------------------------------------------------------
def _regel_laden(db: Session, art: str, stichtag: date) -> Regel:
    zeile = db.execute(
        text(
            "SELECT art, bezeichnung, abziehbar_prozent, freigrenze, konto_abziehbar,"
            "       konto_nicht_abziehbar, paragraph, rechtsgrundlage, erlaeuterung,"
            "       verifiziert"
            "  FROM abzugsregel"
            " WHERE art = :a AND gueltig_ab <= :t"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"a": art, "t": stichtag},
    ).first()
    if not zeile:
        raise BuchungsFehler(
            f"Für „{art}“ ist zum {stichtag.isoformat()} keine Abzugsregel "
            "hinterlegt. Bitte app/seed/abzugsregel.csv ergänzen und laden."
        )
    return Regel(
        art=zeile[0],
        bezeichnung=zeile[1],
        abziehbar_prozent=Decimal(zeile[2]) if zeile[2] is not None else None,
        freigrenze=Decimal(zeile[3]) if zeile[3] is not None else None,
        konto_abziehbar=zeile[4],
        konto_nicht_abziehbar=zeile[5],
        paragraph=zeile[6],
        rechtsgrundlage=zeile[7],
        erlaeuterung=zeile[8],
        verifiziert=zeile[9],
    )


def _regel_dict(db: Session, r: Regel) -> dict:
    abz_bez, _ = buch.konto_pruefen(db, r.konto_abziehbar)
    nicht_bez = None
    if r.konto_nicht_abziehbar:
        nicht_bez, _ = buch.konto_pruefen(db, r.konto_nicht_abziehbar)
    return {
        "art": r.art,
        "bezeichnung": r.bezeichnung,
        "abziehbar_prozent": str(r.abziehbar_prozent) if r.abziehbar_prozent is not None else None,
        "freigrenze": str(r.freigrenze) if r.freigrenze is not None else None,
        "konto_abziehbar": r.konto_abziehbar,
        "konto_abziehbar_bezeichnung": abz_bez,
        "konto_nicht_abziehbar": r.konto_nicht_abziehbar,
        "konto_nicht_abziehbar_bezeichnung": nicht_bez,
        "paragraph": r.paragraph,
        "rechtsgrundlage": r.rechtsgrundlage,
        "erlaeuterung": r.erlaeuterung,
        "verifiziert": r.verifiziert,
    }


def regeln(db: Session, jahr: int) -> list[dict]:
    """Die am Jahresende geltenden Regeln — fuer die Masken."""
    stichtag = date(jahr, 12, 31)
    arten = db.execute(
        text(
            "SELECT DISTINCT art FROM abzugsregel"
            " WHERE gueltig_ab <= :t AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY art"
        ),
        {"t": stichtag},
    ).scalars().all()
    return [_regel_dict(db, _regel_laden(db, art, stichtag)) for art in arten]


def _vorbehalt(r: Regel) -> str | None:
    if r.verifiziert:
        return None
    return (
        f"Die Regel „{r.bezeichnung}“ ({r.paragraph}) — Prozentsatz bzw. "
        "Freigrenze, Konten und Geltungszeitraum — ist noch nicht gegen den "
        "Gesetzestext und DATEV geprüft."
    )


# ---------------------------------------------------------------------------
# USt-Status: entscheidet ueber netto/brutto
# ---------------------------------------------------------------------------
def _vorsteuerabzug(db: Session, mandant_id: UUID, datum: date) -> tuple[bool, list[str]]:
    """Darf der Mandant am Buchungstag Vorsteuer abziehen?

    Ohne hinterlegten Status wird Regelbesteuerung angenommen — mit Warnung,
    wie `eur.besteuerungsart` es auch tut. Still zu raten waere hier
    gefaehrlich: Die Annahme entscheidet, ob 70 % vom Netto oder vom Brutto
    abziehbar sind.
    """
    status = mandant_dienst.status(db, mandant_id, datum)
    if status is None:
        return True, [
            "Für den Mandanten ist kein Umsatzsteuer-Status hinterlegt. "
            "Angenommen wird Regelbesteuerung mit Vorsteuerabzug. Als "
            "Kleinunternehmer wäre die Umsatzsteuer Teil der Betriebsausgabe "
            "und die Rechnung liefe auf das Brutto."
        ]
    return (not status.kleinunternehmer), []


def _netto(db: Session, brutto: Decimal, steuerschluessel: str | None, datum: date) -> Decimal:
    """Der Nettobetrag zu einem Bruttobetrag und Steuerschluessel."""
    if steuerschluessel is None:
        return brutto
    s = buch.steuerschluessel_laden(db, steuerschluessel, datum)
    if s.art not in ("VST", "UST") or s.steuersatz is None:
        return brutto
    return brutto - steuerlogik.steuer_aus_brutto(brutto, Decimal(s.steuersatz))


def _betrag_pruefen(brutto: Decimal) -> Decimal:
    brutto = Decimal(brutto).quantize(CENT, rounding=ROUND_HALF_UP)
    if brutto <= 0:
        raise BuchungsFehler("Der Betrag muss größer als 0,00 sein.")
    return brutto


# ---------------------------------------------------------------------------
# Bewirtung
# ---------------------------------------------------------------------------
def bewirtung_teilen(brutto: Decimal, prozent: Decimal) -> tuple[Decimal, Decimal]:
    """(abziehbar, nicht abziehbar) — der Rest ist die Differenz, nie eine
    zweite Rundung. So geht die Summe immer exakt auf."""
    abziehbar = (brutto * prozent / Decimal(100)).quantize(CENT, rounding=ROUND_HALF_UP)
    return abziehbar, brutto - abziehbar


def bewirtung_vorschlag(
    db: Session,
    *,
    mandant_id: UUID,
    brutto: Decimal,
    datum: date,
    anlass_art: str,
    zahlungsweg: str,
    steuerschluessel: str | None = "9",
) -> dict:
    """Rechnet den Bewirtungssatz vor — bucht nicht.

    Regelunternehmer, geschaeftlich, 119,00 brutto, Schluessel 9:
        4650 S 83,30 (9) → 70,00 + 1576 19 %
        4654 S 35,70 (9) → 30,00 + 1576 (zusammengefasst zu 19,00)
        1200 H 119,00
    Kleinunternehmer: dieselben Zeilen ohne Schluessel — 83,30 / 35,70 / 119,00.
    """
    if anlass_art not in ANLASS_ARTEN:
        raise BuchungsFehler("Bitte angeben, wer bewirtet wurde: Geschäftspartner oder ausschließlich eigene Mitarbeiter.")
    brutto = _betrag_pruefen(brutto)
    regel = _regel_laden(db, _BEWIRTUNG_REGEL[anlass_art], datum)
    if regel.abziehbar_prozent is None:
        raise BuchungsFehler(f"Die Regel „{regel.art}“ hat keinen Prozentsatz.")

    vorsteuer, warnungen = _vorsteuerabzug(db, mandant_id, datum)
    schluessel = steuerschluessel if vorsteuer else None
    if not vorsteuer and steuerschluessel:
        warnungen.append(
            "Als Kleinunternehmer ohne Vorsteuerabzug gehört die Umsatzsteuer "
            "zur Betriebsausgabe (§ 9b Abs. 1 EStG). Die Aufteilung erfolgt auf "
            "den Bruttobetrag, ohne Vorsteuerposition."
        )

    abziehbar, nicht_abziehbar = bewirtung_teilen(brutto, regel.abziehbar_prozent)
    zeilen = [ZeileEingabe(regel.konto_abziehbar, "S", abziehbar, schluessel)]
    if nicht_abziehbar > 0:
        if regel.konto_nicht_abziehbar is None:
            raise BuchungsFehler(
                f"Die Regel „{regel.art}“ kürzt, nennt aber kein Konto für den "
                "nicht abziehbaren Teil."
            )
        zeilen.append(ZeileEingabe(regel.konto_nicht_abziehbar, "S", nicht_abziehbar, schluessel))
    zeilen.append(ZeileEingabe(zahlungsweg, "H", brutto, None))

    vorschau = buch.vorschau_zeilen(db, zeilen=zeilen, datum=datum)
    vorbehalte = [v for v in [_vorbehalt(regel)] if v]
    if anlass_art == "MITARBEITER":
        vorbehalte.append(
            "Das Aufwandskonto für die zu 100 % abziehbare Mitarbeiterbewirtung "
            "ist noch nicht gegen den DATEV-Kontenplan geprüft (SPEC ESTG-04)."
        )
    return {
        "anlass_art": anlass_art,
        "regel": _regel_dict(db, regel),
        "vorsteuerabzug": vorsteuer,
        "brutto": str(brutto),
        "abziehbar": str(abziehbar),
        "nicht_abziehbar": str(nicht_abziehbar),
        "zeilen": [_zeile_dict(z) for z in zeilen],
        "vorschau": vorschau,
        "vorbehalte": vorbehalte,
        "warnungen": warnungen + list(vorschau.get("warnungen", [])),
    }


def _zeile_dict(z: ZeileEingabe) -> dict:
    return {
        "konto": z.konto_nr,
        "soll_haben": z.soll_haben,
        "betrag": str(z.betrag),
        "steuerschluessel": z.steuerschluessel,
    }


def _nachweis_pruefen(anlass_art: str, n: Nachweis) -> Nachweis:
    n = Nachweis(
        ort=(n.ort or "").strip() or None,
        teilnehmer=(n.teilnehmer or "").strip() or None,
        anlass=(n.anlass or "").strip() or None,
    )
    if anlass_art != "GESCHAEFTLICH":
        return n
    fehlend = [
        name
        for name, wert in (("Ort", n.ort), ("Teilnehmer", n.teilnehmer), ("Anlass", n.anlass))
        if not wert
    ]
    if fehlend:
        raise BuchungsFehler(
            "Bei Bewirtung aus geschäftlichem Anlass verlangt § 4 Abs. 5 S. 1 "
            "Nr. 2 S. 2 EStG Ort, Tag, Teilnehmer und Anlass. Es fehlt: "
            + ", ".join(fehlend)
            + ". Ohne diese Angaben ist nicht 30 %, sondern nichts abziehbar."
        )
    if n.anlass and len(n.anlass) < 8:
        raise BuchungsFehler(
            "Der Anlass muss konkret sein — „Geschäftsessen“ genügt der "
            "Finanzverwaltung nicht. Bitte angeben, worum es ging."
        )
    return n


def bewirtung_buchen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    brutto: Decimal,
    datum: date,
    anlass_art: str,
    zahlungsweg: str,
    nachweis: Nachweis,
    buchungstext: str | None = None,
    steuerschluessel: str | None = "9",
    beleg_id: UUID | None = None,
    ip: str | None = None,
) -> dict:
    """Bucht eine Bewirtung und legt den Nachweis ab.

    Der Nachweis wird VOR dem Buchen geprueft: Eine Buchung ohne die Angaben
    waere unveraenderbar und der Abzug verloren.
    """
    n = _nachweis_pruefen(anlass_art, nachweis)
    v = bewirtung_vorschlag(
        db,
        mandant_id=mandant_id,
        brutto=brutto,
        datum=datum,
        anlass_art=anlass_art,
        zahlungsweg=zahlungsweg,
        steuerschluessel=steuerschluessel,
    )
    zeilen = [
        ZeileEingabe(z["konto"], z["soll_haben"], Decimal(z["betrag"]), z["steuerschluessel"])
        for z in v["zeilen"]
    ]
    text_ = (buchungstext or "").strip() or (
        f"Bewirtung {n.ort or 'eigene Mitarbeiter'} {datum.isoformat()}"
    )
    ergebnis = buch.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=zeilen,
        datum=datum,
        buchungstext=text_[:500],
        belegdatum=datum,
        beleg_id=beleg_id,
        ip=ip,
    )
    db.execute(
        text(
            "INSERT INTO bewirtung (mandant_id, buchung_id, anlass_art, brutto,"
            " abziehbar, ort, tag, teilnehmer_enc, anlass_enc, created_by)"
            " VALUES (:m, :b, :a, :brutto, :abz, :ort, :tag, :tn, :anlass, :u)"
        ),
        {
            "m": mandant_id,
            "b": ergebnis.buchung_id,
            "a": anlass_art,
            "brutto": Decimal(v["brutto"]),
            "abz": Decimal(v["abziehbar"]),
            "ort": n.ort,
            "tag": datum,
            # Teilnehmer und Anlass benennen Dritte — verschluesselt nach
            # Art. 32 DSGVO (Migration 0026).
            "tn": sec.feld_verschluesseln(n.teilnehmer),
            "anlass": sec.feld_verschluesseln(n.anlass),
            "u": benutzer_id,
        },
    )
    warnungen = list(ergebnis.warnungen) + v["vorbehalte"]
    if beleg_id is None:
        warnungen.append(
            "Ohne die Rechnung des Bewirtungsbetriebs (maschinell erstellt, "
            "elektronisch aufgezeichnet) fehlt der Beleg zur Buchung. Bitte "
            "nachreichen — sonst ist der Abzug gefährdet."
        )
    return {
        "buchung_id": str(ergebnis.buchung_id),
        "brutto": v["brutto"],
        "abziehbar": v["abziehbar"],
        "nicht_abziehbar": v["nicht_abziehbar"],
        "warnungen": warnungen,
    }


def bewirtungen(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Die wirksamen Bewirtungen des Jahres — abgeleitet ueber buchung_status."""
    zeilen = db.execute(
        text(
            """
            SELECT b.id, b.buchung_id, b.anlass_art, b.brutto, b.abziehbar, b.ort,
                   b.tag, b.teilnehmer_enc, b.anlass_enc, bu.beleg_id
              FROM bewirtung b
              JOIN buchung_status s ON s.id = b.buchung_id
              JOIN buchung bu ON bu.id = b.buchung_id
             WHERE b.mandant_id = :m
               AND EXTRACT(YEAR FROM b.tag) = :j
               AND NOT s.storniert AND NOT s.ist_stornobuchung
             ORDER BY b.tag DESC, b.created_at DESC
            """
        ),
        {"m": mandant_id, "j": jahr},
    ).all()
    return [
        {
            "id": str(z[0]),
            "buchung_id": str(z[1]),
            "anlass_art": z[2],
            "brutto": str(Decimal(z[3]).quantize(CENT)),
            "abziehbar": str(Decimal(z[4]).quantize(CENT)),
            "ort": z[5],
            "tag": z[6].isoformat(),
            "teilnehmer": sec.feld_entschluesseln(z[7]),
            "anlass": sec.feld_entschluesseln(z[8]),
            "beleg_id": str(z[9]) if z[9] else None,
        }
        for z in zeilen
    ]


# ---------------------------------------------------------------------------
# Geschenke
# ---------------------------------------------------------------------------
def empfaenger_normieren(name: str) -> str:
    """Schluessel fuer die Kumulierung: klein, einfache Leerzeichen."""
    return " ".join(name.split()).casefold()


def empfaenger_index(name: str) -> bytes | None:
    """Der Blindindex, unter dem ein Empfaenger wiedergefunden wird.

    Der Name selbst liegt verschluesselt (Migration 0026) und ist damit nicht
    mehr vergleichbar — Fernet ist nicht deterministisch. Die Kumulierung je
    Empfaenger, an der die Freigrenze des § 4 Abs. 5 S. 1 Nr. 1 EStG haengt,
    laeuft deshalb ueber diesen schluesselabhaengigen Hash des normierten
    Namens.
    """
    return sec.feld_blindindex(empfaenger_normieren(name), ZWECK_EMPFAENGER)


def _wj_fuer_datum(db: Session, mandant_id: UUID, datum: date) -> UUID:
    """Das Wirtschaftsjahr, in das der Tag faellt — legt ein Kalenderjahr an,
    wenn es fehlt (wie beim Buchen)."""
    wj = db.execute(
        text(
            "SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m"
            " AND beginnt_am <= :d AND endet_am >= :d"
        ),
        {"m": mandant_id, "d": datum},
    ).scalar()
    if wj is not None:
        return wj
    return buch.aktuelles_wirtschaftsjahr(db, mandant_id, datum.year)


def _bisherige_geschenke(
    db: Session, mandant_id: UUID, wj_id: UUID, empfaenger_hmac: bytes | None
) -> list[dict]:
    zeilen = db.execute(
        text(
            """
            SELECT g.id, g.buchung_id, g.empfaenger_enc, g.brutto, g.wert, g.abziehbar,
                   g.gegenstand, bu.buchungsdatum, bu.beleg_nr
              FROM geschenk g
              JOIN buchung_status s ON s.id = g.buchung_id
              JOIN buchung bu ON bu.id = g.buchung_id
             WHERE g.mandant_id = :m AND g.wj_id = :wj AND g.empfaenger_hmac = :e
               AND NOT s.storniert AND NOT s.ist_stornobuchung
             ORDER BY bu.buchungsdatum, g.created_at
            """
        ),
        {"m": mandant_id, "wj": wj_id, "e": empfaenger_hmac},
    ).all()
    return [
        {
            "id": str(z[0]),
            "buchung_id": str(z[1]),
            "empfaenger": sec.feld_entschluesseln(z[2]),
            "brutto": str(Decimal(z[3]).quantize(CENT)),
            "wert": str(Decimal(z[4]).quantize(CENT)),
            "abziehbar": bool(z[5]),
            "gegenstand": z[6],
            "datum": z[7].isoformat(),
            "beleg_nr": z[8],
        }
        for z in zeilen
    ]


def geschenk_vorschlag(
    db: Session,
    *,
    mandant_id: UUID,
    empfaenger: str,
    brutto: Decimal,
    datum: date,
    zahlungsweg: str,
    steuerschluessel: str | None = "9",
) -> dict:
    """Rechnet ein Geschenk vor — bucht nicht.

    Entscheidet anhand der Summe je Empfaenger und Wirtschaftsjahr, ob das
    Geschenk auf das abziehbare (4630) oder das nicht abziehbare Konto (4635)
    gehoert. Beim Ueberschreiten faellt auch die Vorsteuer weg
    (§ 15 Abs. 1a S. 1 UStG): die Zeile laeuft dann ohne Steuerschluessel.
    """
    empfaenger = " ".join((empfaenger or "").split())
    if not empfaenger:
        raise BuchungsFehler(
            "Ein Geschenk braucht einen Empfänger. Ohne ihn lässt sich die "
            "Freigrenze je Empfänger und Jahr nicht prüfen (§ 4 Abs. 5 S. 1 Nr. 1 EStG)."
        )
    brutto = _betrag_pruefen(brutto)
    regel = _regel_laden(db, "GESCHENK", datum)
    if regel.freigrenze is None or regel.konto_nicht_abziehbar is None:
        raise BuchungsFehler("Die Geschenke-Regel ist unvollständig konfiguriert.")

    vorsteuer, warnungen = _vorsteuerabzug(db, mandant_id, datum)
    schluessel = steuerschluessel if vorsteuer else None
    wert = _netto(db, brutto, schluessel, datum)

    wj_id = _wj_fuer_datum(db, mandant_id, datum)
    bisher = _bisherige_geschenke(db, mandant_id, wj_id, empfaenger_index(empfaenger))
    summe_bisher = sum((Decimal(g["wert"]) for g in bisher), Decimal("0.00"))
    summe_neu = summe_bisher + wert
    ueberschritten = summe_neu > regel.freigrenze

    if ueberschritten:
        konto = regel.konto_nicht_abziehbar
        # Kein Vorsteuerabzug fuer nicht abziehbare Geschenke.
        schluessel_zeile = None
        warnungen.append(
            f"Mit diesem Geschenk erreicht {empfaenger} im Wirtschaftsjahr "
            f"{summe_neu:.2f} € und überschreitet die Freigrenze von "
            f"{regel.freigrenze:.2f} €. Das Geschenk ist vollständig nicht "
            "abziehbar und wird ohne Vorsteuerabzug gebucht (§ 15 Abs. 1a UStG)."
        )
        fruehere_abziehbar = [g for g in bisher if g["abziehbar"]]
        if fruehere_abziehbar:
            nummern = ", ".join(
                f"Beleg-Nr. {g['beleg_nr']} vom {g['datum']}" for g in fruehere_abziehbar
            )
            warnungen.append(
                "Damit werden auch die früheren Geschenke an diesen Empfänger "
                f"im selben Jahr nicht abziehbar ({nummern}). Sie wurden auf das "
                "abziehbare Konto gebucht und sind unveränderbar: bitte "
                "stornieren und neu erfassen — die Maske bucht sie dann auf "
                f"{regel.konto_nicht_abziehbar}."
            )
    else:
        konto = regel.konto_abziehbar
        schluessel_zeile = schluessel

    zeilen = [
        ZeileEingabe(konto, "S", brutto, schluessel_zeile),
        ZeileEingabe(zahlungsweg, "H", brutto, None),
    ]
    vorschau = buch.vorschau_zeilen(db, zeilen=zeilen, datum=datum)
    return {
        "empfaenger": empfaenger,
        "regel": _regel_dict(db, regel),
        "vorsteuerabzug": vorsteuer,
        "brutto": str(brutto),
        "wert": str(wert),
        "summe_bisher": str(summe_bisher),
        "summe_neu": str(summe_neu),
        "freigrenze": str(regel.freigrenze),
        "abziehbar": not ueberschritten,
        "konto": konto,
        "bisherige": bisher,
        "zeilen": [_zeile_dict(z) for z in zeilen],
        "vorschau": vorschau,
        "vorbehalte": [v for v in [_vorbehalt(regel)] if v],
        "warnungen": warnungen + list(vorschau.get("warnungen", [])),
    }


def geschenk_buchen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    empfaenger: str,
    brutto: Decimal,
    datum: date,
    zahlungsweg: str,
    gegenstand: str | None = None,
    buchungstext: str | None = None,
    steuerschluessel: str | None = "9",
    beleg_id: UUID | None = None,
    ip: str | None = None,
) -> dict:
    """Bucht ein Geschenk und protokolliert Empfaenger und Wert."""
    v = geschenk_vorschlag(
        db,
        mandant_id=mandant_id,
        empfaenger=empfaenger,
        brutto=brutto,
        datum=datum,
        zahlungsweg=zahlungsweg,
        steuerschluessel=steuerschluessel,
    )
    zeilen = [
        ZeileEingabe(z["konto"], z["soll_haben"], Decimal(z["betrag"]), z["steuerschluessel"])
        for z in v["zeilen"]
    ]
    gegenstand = (gegenstand or "").strip() or None
    text_ = (buchungstext or "").strip() or (
        f"Geschenk an {v['empfaenger']}" + (f": {gegenstand}" if gegenstand else "")
    )
    ergebnis = buch.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=zeilen,
        datum=datum,
        buchungstext=text_[:500],
        belegdatum=datum,
        beleg_id=beleg_id,
        ip=ip,
    )
    wj_id = _wj_fuer_datum(db, mandant_id, datum)
    db.execute(
        text(
            "INSERT INTO geschenk (mandant_id, wj_id, buchung_id, empfaenger_enc,"
            " empfaenger_hmac, brutto, wert, abziehbar, gegenstand, created_by)"
            " VALUES (:m, :wj, :b, :e, :en, :brutto, :wert, :abz, :g, :u)"
        ),
        {
            "m": mandant_id,
            "wj": wj_id,
            "b": ergebnis.buchung_id,
            "e": sec.feld_verschluesseln(v["empfaenger"]),
            "en": empfaenger_index(v["empfaenger"]),
            "brutto": Decimal(v["brutto"]),
            "wert": Decimal(v["wert"]),
            "abz": v["abziehbar"],
            "g": gegenstand,
            "u": benutzer_id,
        },
    )
    return {
        "buchung_id": str(ergebnis.buchung_id),
        "empfaenger": v["empfaenger"],
        "brutto": v["brutto"],
        "wert": v["wert"],
        "abziehbar": v["abziehbar"],
        "konto": v["konto"],
        "summe_neu": v["summe_neu"],
        "freigrenze": v["freigrenze"],
        "warnungen": list(ergebnis.warnungen) + v["warnungen"] + v["vorbehalte"],
    }


def geschenke_uebersicht(db: Session, mandant_id: UUID, jahr: int) -> dict:
    """Je Empfaenger: Summe, Anzahl, Stand zur Freigrenze — fuer die Maske.

    Zeigt auch, wo die Grenze gerissen ist, obwohl fruehere Geschenke noch
    als abziehbar gebucht sind: Das ist der Fall, den der Nutzer per Storno
    bereinigen muss.
    """
    stichtag = date(jahr, 12, 31)
    try:
        regel = _regel_laden(db, "GESCHENK", stichtag)
        freigrenze: Decimal | None = regel.freigrenze
        regel_dict = _regel_dict(db, regel)
    except BuchungsFehler:
        freigrenze = None
        regel_dict = None

    zeilen = db.execute(
        text(
            """
            SELECT (array_agg(g.empfaenger_enc ORDER BY g.created_at, g.id))[1],
                   count(*), sum(g.wert), sum(g.brutto), bool_or(g.abziehbar)
              FROM geschenk g
              JOIN wirtschaftsjahr wj ON wj.id = g.wj_id
              JOIN buchung_status s ON s.id = g.buchung_id
             WHERE g.mandant_id = :m AND wj.jahr = :j
               AND NOT s.storniert AND NOT s.ist_stornobuchung
             GROUP BY g.empfaenger_hmac
            """
        ),
        {"m": mandant_id, "j": jahr},
    ).all()
    empfaenger = []
    for z in zeilen:
        summe = Decimal(z[2]).quantize(CENT)
        ueber = freigrenze is not None and summe > freigrenze
        empfaenger.append(
            {
                # Der angezeigte Name ist die zuerst erfasste Schreibweise.
                # Frueher war es die alphabetisch kleinste (`min(empfaenger)`);
                # ueber Schluesseltexten ergibt ein Minimum keinen Sinn mehr.
                # Die Gruppe ist dieselbe — normiert wird vor dem Blindindex,
                # „Müller GmbH" und „müller gmbh" fallen weiter zusammen.
                # `id` als zweites Ordnungsmerkmal, weil `created_at` der
                # Transaktionszeitpunkt ist: Zwei Geschenke aus einem Vorgang
                # tragen denselben, und ohne Tiebreak waere die angezeigte
                # Schreibweise von Lauf zu Lauf eine andere.
                "empfaenger": sec.feld_entschluesseln(z[0]),
                "anzahl": int(z[1]),
                "summe_wert": str(summe),
                "summe_brutto": str(Decimal(z[3]).quantize(CENT)),
                "ueberschritten": ueber,
                # Grenze gerissen, aber mindestens ein Geschenk steht noch als
                # abziehbar: Storno und Neubuchung noetig.
                "korrektur_noetig": ueber and bool(z[4]),
            }
        )
    # Sortiert wird erst hier: Nach dem Namen laesst sich in SQL nicht mehr
    # ordnen, er liegt dort verschluesselt. Die Reihenfolge ist dieselbe wie
    # vorher — groesste Summe zuerst, bei Gleichstand nach Name.
    empfaenger.sort(key=lambda e: (-Decimal(e["summe_wert"]), e["empfaenger"] or ""))
    return {
        "jahr": jahr,
        "regel": regel_dict,
        "freigrenze": str(freigrenze) if freigrenze is not None else None,
        "empfaenger": empfaenger,
    }


def geschenke(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Alle wirksamen Geschenke des Jahres, einzeln."""
    zeilen = db.execute(
        text(
            """
            SELECT g.id, g.buchung_id, g.empfaenger_enc, g.brutto, g.wert, g.abziehbar,
                   g.gegenstand, bu.buchungsdatum, bu.beleg_nr, bu.beleg_id
              FROM geschenk g
              JOIN wirtschaftsjahr wj ON wj.id = g.wj_id
              JOIN buchung_status s ON s.id = g.buchung_id
              JOIN buchung bu ON bu.id = g.buchung_id
             WHERE g.mandant_id = :m AND wj.jahr = :j
               AND NOT s.storniert AND NOT s.ist_stornobuchung
             ORDER BY bu.buchungsdatum DESC, g.created_at DESC
            """
        ),
        {"m": mandant_id, "j": jahr},
    ).all()
    return [
        {
            "id": str(z[0]),
            "buchung_id": str(z[1]),
            "empfaenger": sec.feld_entschluesseln(z[2]),
            "brutto": str(Decimal(z[3]).quantize(CENT)),
            "wert": str(Decimal(z[4]).quantize(CENT)),
            "abziehbar": bool(z[5]),
            "gegenstand": z[6],
            "datum": z[7].isoformat(),
            "beleg_nr": z[8],
            "beleg_id": str(z[9]) if z[9] else None,
        }
        for z in zeilen
    ]

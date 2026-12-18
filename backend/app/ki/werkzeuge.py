"""Die Werkzeuge, die ein angebundenes Sprachmodell bekommt.

Slice 1 der KI-Buchungsoberflaeche (19.09.2026): NUR LESEN UND VORSCHLAGEN.
Es gibt hier absichtlich kein Werkzeug, das bucht. Eine Buchung ist
unveraenderbar (§ 146 Abs. 4 AO, DB-Trigger); was ein Modell auf Zuruf
bucht, muesste ein Mensch per Storno wieder einfangen. Der Vorschlag kommt
deshalb als Buchungssatz zurueck, der in FibuKlar freigegeben wird — wie beim
Bankimport: „der Import bucht nicht".

Zweite Leitplanke, aus der Regel „nichts erfinden": `buchung_vorschlagen`
prueft jedes Konto gegen den SKR03-Stamm und jeden Steuerschluessel gegen
die Stammdaten. Ein unbekanntes Konto ist ein Fehler, kein Naeherungswert.
Was im Stamm als `verifiziert = false` steht, wird als Vorbehalt
durchgereicht, nicht verschwiegen.

Die Funktionen nehmen `db` und `mandant_id` entgegen und kennen kein MCP:
So sind sie mit pytest pruefbar, und der Transport (mcp_server.py) bleibt
eine duenne Huelle.
"""
from __future__ import annotations

import os
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ki import vorschlaege
from app.services import beleg_herkunft, beleg_vorschlag
from app.services import buchen as buch_dienst
from app.services import eur as eur_dienst
from app.services import kategorien as kat_dienst

# Der Mandant, an den ein lokaler Server gebunden ist. Slice 1 kennt einen
# Nutzer und einen Rechner; echte Mehrbenutzer-Anmeldung (Token je Nutzer)
# ist Slice 2.
MANDANT_UMGEBUNG = "FIBUKLAR_MCP_MANDANT_ID"

NICHT_GEBUCHT = (
    "Das ist ein Vorschlag, keine Buchung. FibuKlar bucht über die "
    "KI-Anbindung nicht — der Vorschlag liegt jetzt in FibuKlar unter "
    "„KI-Vorschläge zur Freigabe“ und wird dort von einem Menschen gebucht "
    "oder verworfen."
)


class KIFehler(ValueError):
    """Eine Antwort, die das Modell dem Nutzer wörtlich zeigen kann."""


# ---------------------------------------------------------------------------
# Mandant
# ---------------------------------------------------------------------------
def mandanten(db: Session) -> list[dict]:
    zeilen = db.execute(
        text(
            "SELECT id, name, rechtsform, kontenrahmen, gewinnermittlungsart"
            " FROM mandant ORDER BY name"
        )
    ).all()
    return [
        {
            "mandant_id": str(z.id),
            "name": z.name,
            "rechtsform": z.rechtsform,
            "kontenrahmen": z.kontenrahmen,
            "gewinnermittlungsart": z.gewinnermittlungsart,
        }
        for z in zeilen
    ]


def mandant_bestimmen(db: Session) -> UUID:
    """Der Mandant dieses Servers: aus der Umgebung, sonst der einzige.

    Bei mehreren Mandanten ohne Vorgabe wird nicht geraten — der Nutzer
    setzt FIBUKLAR_MCP_MANDANT_ID in der Client-Konfiguration.
    """
    vorgabe = os.environ.get(MANDANT_UMGEBUNG, "").strip()
    alle = mandanten(db)
    if vorgabe:
        for m in alle:
            if m["mandant_id"] == vorgabe:
                return UUID(vorgabe)
        raise KIFehler(
            f"{MANDANT_UMGEBUNG} zeigt auf einen Mandanten, den es nicht gibt. "
            "Vorhanden: " + ", ".join(f"{m['name']} ({m['mandant_id']})" for m in alle)
        )
    if len(alle) == 1:
        return UUID(alle[0]["mandant_id"])
    if not alle:
        raise KIFehler("In dieser FibuKlar-Datenbank ist noch kein Mandant angelegt.")
    raise KIFehler(
        f"Mehrere Mandanten, aber {MANDANT_UMGEBUNG} ist nicht gesetzt. "
        "Zur Auswahl: " + ", ".join(f"{m['name']} ({m['mandant_id']})" for m in alle)
    )


# ---------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------
def kategorien(db: Session, mandant_id: UUID, jahr: int) -> dict:
    """Die Alltagssprache-Kategorien mit Konto, Steuerschluessel und EÜR-Zeile."""
    return kat_dienst.uebersicht(db, mandant_id=mandant_id, jahr=jahr)


def konten_suchen(db: Session, suchtext: str, grenze: int = 20) -> list[dict]:
    """Sucht im SKR03-Stamm nach Nummer oder Bezeichnung.

    Nur der gemeinsame Stamm (mandant_id IS NULL); automatisch angelegte
    Konten anderer Mandanten gehen niemanden etwas an.
    """
    suchtext = suchtext.strip()
    if len(suchtext) < 2:
        raise KIFehler("Bitte mindestens zwei Zeichen zum Suchen angeben.")
    grenze = max(1, min(int(grenze), 100))
    zeilen = db.execute(
        text(
            "SELECT nummer, bezeichnung, art, verifiziert FROM konto"
            " WHERE mandant_id IS NULL"
            "   AND (nummer LIKE :praefix OR bezeichnung ILIKE :muster)"
            " ORDER BY (nummer LIKE :praefix) DESC, nummer"
            " LIMIT :grenze"
        ),
        {"praefix": f"{suchtext}%", "muster": f"%{suchtext}%", "grenze": grenze},
    ).all()
    return [
        {
            "konto": z.nummer,
            "bezeichnung": z.bezeichnung,
            "art": z.art,
            # false heisst: Bezeichnung maschinell aus dem Kontenrahmen gelesen,
            # noch nicht gegen DATEV geprueft. Das Modell soll das mitsagen.
            "verifiziert": bool(z.verifiziert),
        }
        for z in zeilen
    ]


def offene_belege(db: Session, mandant_id: UUID) -> list[dict]:
    """Belege im Archiv, zu denen noch keine Buchung gehoert — mit dem, was
    sicher gelesen wurde. Mehrdeutiges wird nicht als Wert ausgegeben."""

    def sicher(fund: dict | None) -> str | None:
        if fund and fund.get("zustand") == "GELESEN":
            return fund.get("wert")
        return None

    ergebnis = []
    for b in beleg_vorschlag.liste(db, mandant_id):
        if b["gebucht"]:
            continue
        lesart = b.get("lesart") or {}
        ergebnis.append(
            {
                "beleg_id": b["id"],
                "dateiname": b.get("dateiname"),
                "abgelegt_am": b["erfasst_am"][:10],
                "belegdatum": sicher(lesart.get("belegdatum")),
                "betrag_brutto": sicher(lesart.get("betrag_brutto")),
                "waehrung": sicher(lesart.get("waehrung")),
                "reverse_charge": bool(lesart.get("reverse_charge")),
                "nicht_sicher_gelesen": list(lesart.get("fehlende_felder") or []),
                "aehnliche_belege": len(b.get("aehnliche") or []),
            }
        )
    return ergebnis


def eur_stand(db: Session, mandant_id: UUID, jahr: int) -> dict:
    """Die Anlage EÜR nach aktuellem Buchungsstand, mit allen Vorbehalten."""
    try:
        a = eur_dienst.berechnen(db, mandant_id=mandant_id, jahr=jahr)
    except ValueError as fehler:
        # Kein Formularjahrgang, kein Wirtschaftsjahr: eine Antwort, die
        # der Nutzer versteht — keine erfundenen Zeilen.
        raise KIFehler(str(fehler)) from fehler
    return {
        "veranlagungszeitraum": a.veranlagungszeitraum,
        "besteuerungsart": a.besteuerungsart,
        "gewinn": str(a.gewinn),
        "zeilen": [
            {
                "zeile": z.zeile,
                "bezeichnung": z.bezeichnung,
                "betrag": str(z.betrag),
                "ist_summe": z.ist_summe,
                "verifiziert": z.verifiziert,
            }
            for z in a.zeilen
            if z.betrag != 0 or z.ist_summe
        ],
        "nicht_zugeordnet": a.nicht_zugeordnet,
        "hinweise": list(a.hinweise),
        # Solange die Zeilenzuordnung nicht vollstaendig geprueft ist, ist das
        # Ganze eine Vorschau — das Modell soll es so nennen.
        "verifiziert": a.verifiziert,
    }


# ---------------------------------------------------------------------------
# Vorschlagen
# ---------------------------------------------------------------------------
def _betrag(wert: str | int | float | Decimal) -> Decimal:
    """Wie an der HTTP-Schnittstelle: 1234.56 und 1.234,56 sind beide gueltig.

    float wird ueber str genommen, damit 0.1 nicht als
    0.1000000000000000055 ankommt (CLAUDE.md: Betraege nie als float).
    """
    if isinstance(wert, Decimal):
        return wert
    t = str(wert).strip().replace(" ", "").replace("€", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        betrag = Decimal(t)
    except InvalidOperation as fehler:
        raise KIFehler(f"„{wert}“ ist kein Betrag.") from fehler
    if betrag <= 0:
        raise KIFehler("Beträge müssen größer als null sein; die Seite steht in soll_haben.")
    return betrag.quantize(Decimal("0.01"))


def _datum(wert: str) -> date:
    t = wert.strip()
    for form in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(t, form).date()
        except ValueError:
            continue
    raise KIFehler(f"„{wert}“ ist kein Datum. Erwartet: 2026-03-15 oder 15.03.2026.")


# Was eine Zeile tragen darf. Alles andere wird abgewiesen statt uebergangen:
# Bis Block C fiel hier ein `steuersatz` still weg, und der Vorschlag wurde
# zur Buchung OHNE Vorsteuer — ausgeglichen, ohne Warnung (Befund Block A,
# fibuklar-konten.md § 2.4).
ZEILENFELDER = frozenset({"konto", "soll_haben", "betrag", "steuerschluessel"})


def buchung_vorschlagen(
    db: Session,
    mandant_id: UUID,
    *,
    datum: str,
    zeilen: list[dict],
    buchungstext: str = "",
    eingabe_text: str | None = None,
    ablegen: bool = True,
    quelle: str = "MCP",
    beleg_id: UUID | None = None,
    belegdatum: date | None = None,
    leistungsdatum: date | None = None,
    konfidenz: int | None = None,
    begruendung: str | None = None,
    fundstellen: list[dict] | None = None,
    agent_zugang_id: UUID | None = None,
) -> dict:
    """Rechnet einen Buchungssatz durch und legt ihn als Vorschlag ab —
    OHNE zu buchen.

    `zeilen`: je {"konto": "4650", "soll_haben": "S", "betrag": "83,30",
    "steuerschluessel": "9"}. `betrag` ist brutto; `steuerschluessel`
    entfaellt beim Gegenkonto. `buchungstext` ist Pflicht fuer die Ablage
    (eine Buchung ohne Text gibt es nicht); `eingabe_text` ist der Satz des
    Nutzers, aus dem der Vorschlag entstand — die einzige Spur, WARUM.

    Unbekannte Konten und Schluessel werden abgewiesen, nicht ersetzt. Alles,
    was im Stamm ungeprueft ist, steht in `vorbehalte`. Ein Satz, der nicht
    aufgeht, wird abgelegt und als solcher gekennzeichnet — der Mensch sieht
    die Differenz, statt dass das Modell sie rundet.

    `beleg_id` bis `agent_zugang_id` kommen vom Agent-Weg (Migration 0042,
    `vorschlag_zum_beleg`). Mit `beleg_id` vergleicht die Vorschau den Satz
    auch mit dem, was auf dem Beleg gelesen wurde (EUR_MVP0.md S1.3).
    """
    if not zeilen:
        raise KIFehler("Ohne Zeilen gibt es keinen Buchungssatz.")
    for nr, z in enumerate(zeilen, start=1):
        fremd = sorted(set(z) - ZEILENFELDER)
        if fremd:
            raise KIFehler(
                f"Zeile {nr}: {', '.join(fremd)} wird hier nicht angenommen. Eine "
                "Zeile trägt konto, soll_haben, betrag und — nur am Aufwands- oder "
                "Erlöskonto — steuerschluessel (z. B. 9 für 19 % Vorsteuer). Ein "
                "Steuersatz ginge sonst verloren, und die Buchung hätte keine Steuer."
            )
    if ablegen and not buchungstext.strip():
        raise KIFehler(
            "buchungstext fehlt. Kurz sagen, was gebucht wird (z. B. Bewirtung "
            "Kundengespräch 15.03.) — ohne Text kann der Vorschlag nicht "
            "freigegeben werden."
        )
    tag = _datum(datum)

    eingaben: list[buch_dienst.ZeileEingabe] = []
    vorbehalte: list[str] = []
    for nr, z in enumerate(zeilen, start=1):
        konto = str(z.get("konto") or "").strip()
        seite = str(z.get("soll_haben") or "").strip().upper()
        if seite not in ("S", "H"):
            raise KIFehler(f"Zeile {nr}: soll_haben muss S oder H sein.")
        if not konto:
            raise KIFehler(f"Zeile {nr}: Konto fehlt.")
        try:
            bezeichnung, verifiziert = buch_dienst.konto_pruefen(db, konto)
        except buch_dienst.BuchungsFehler as fehler:
            raise KIFehler(
                f"Zeile {nr}: {fehler} Kein Konto raten — mit konten_suchen "
                "nachschlagen oder den Nutzer fragen."
            ) from fehler
        if not verifiziert:
            vorbehalte.append(
                f"Konto {konto} „{bezeichnung}“: Bezeichnung noch nicht gegen "
                "DATEV geprüft."
            )
        schluessel = z.get("steuerschluessel")
        schluessel = str(schluessel).strip() if schluessel not in (None, "") else None
        eingaben.append(
            buch_dienst.ZeileEingabe(
                konto_nr=konto,
                soll_haben=seite,
                betrag=_betrag(z.get("betrag", "")),
                steuerschluessel=schluessel,
            )
        )

    try:
        # Mit Mandant und Beleg: Dann kommen auch die Kleinunternehmer-Sperre
        # und der Vergleich mit dem Beleg als Warnung — beides, was die
        # Freigabe sonst erst als Abbruch bzw. gar nicht mehr meldet.
        vorschau = buch_dienst.vorschau_zeilen(
            db, zeilen=eingaben, datum=tag, mandant_id=mandant_id, beleg_id=beleg_id
        )
    except buch_dienst.BuchungsFehler as fehler:
        raise KIFehler(str(fehler)) from fehler

    for zeile in vorschau["zeilen"]:
        hint = zeile.get("hint") or {}
        if hint.get("kurz") and not hint.get("verifiziert"):
            vorbehalte.append(
                f"Erklärung zu Konto {zeile['konto_nr']} ist noch nicht fachlich "
                "geprüft."
            )

    zeilen_gespeichert = [
        {
            "konto": e.konto_nr,
            "soll_haben": e.soll_haben,
            "betrag": str(e.betrag),
            "steuerschluessel": e.steuerschluessel,
        }
        for e in eingaben
    ]
    vorschlag_id: UUID | None = None
    if ablegen:
        vorschlag_id = vorschlaege.anlegen(
            db,
            mandant_id=mandant_id,
            datum=tag,
            buchungstext=buchungstext.strip(),
            zeilen=zeilen_gespeichert,
            vorschau={
                "positionen": vorschau["positionen"],
                "zeilen": vorschau["zeilen"],
                "summe_soll": vorschau["summe_soll"],
                "summe_haben": vorschau["summe_haben"],
                "differenz": vorschau["differenz"],
            },
            vorbehalte=vorbehalte,
            warnungen=list(vorschau["warnungen"]),
            ausgeglichen=bool(vorschau["ausgeglichen"]),
            eingabe_text=eingabe_text,
            quelle=quelle,
            beleg_id=beleg_id,
            belegdatum=belegdatum,
            leistungsdatum=leistungsdatum,
            konfidenz=konfidenz,
            begruendung=begruendung,
            fundstellen=fundstellen,
            agent_zugang_id=agent_zugang_id,
        )

    return {
        "gebucht": False,
        "vorschlag_id": str(vorschlag_id) if vorschlag_id else None,
        "hinweis": (
            NICHT_GEBUCHT if ablegen else "Nur vorgerechnet, nicht abgelegt und nicht gebucht."
        ),
        "datum": tag.isoformat(),
        "buchungstext": buchungstext.strip() or None,
        "ausgeglichen": vorschau["ausgeglichen"],
        "summe_soll": vorschau["summe_soll"],
        "summe_haben": vorschau["summe_haben"],
        "differenz": vorschau["differenz"],
        "positionen": vorschau["positionen"],
        "zeilen": vorschau["zeilen"],
        "warnungen": vorschau["warnungen"],
        "vorbehalte": vorbehalte,
    }


# ---------------------------------------------------------------------------
# Vorschlagen zu einem Beleg (Agent-Zugang, Migration 0042)
# ---------------------------------------------------------------------------
class BelegUnbekannt(KIFehler):
    """Den Beleg gibt es in diesem Mandanten nicht."""


class VorschlagKonflikt(KIFehler):
    """Der Beleg steht einem neuen Vorschlag entgegen."""


# Die Kontenklasse, die auf dem Agent-Weg keinen Steuerschluessel tragen darf:
# SKR03-Klasse 1, Finanz- und Privatkonten (die Klasseneinteilung der
# Buchungsmaske, KORREKTUREN.md KONTEN-01). Die Klasse ist die erste Ziffer:
# In `seed/skr03_konten.csv` (DATEV Art.-Nr. 11174) tragen alle 319 Konten mit
# einer 1 vorn die Kontenklasse „Finanz- und Privatkonten“, und kein anderes.
# Dort stehen Kasse und Bank, die Forderungen und Verbindlichkeiten, die
# Steuerkonten selbst und die Privatkonten — im Satz eines Belegs die
# Gegenseite.
#
# Warum der Server das prueft und nicht nur der Bot: Die Buchungslogik weist
# eine Steuer nur auf den fuenfzehn Geldkonten ab (`buchen.schluessel_fuer_satz`).
# 1600 Verbindlichkeiten ist keines. Im Befund Block A ergab `4930 S 119` mit
# `1600 H 119`, beide mit Satz 19, einen ausgeglichenen Satz ohne jede Warnung
# — mit einer erfundenen Umsatzsteuer von 19 € in der Voranmeldung
# (fibuklar-konten.md § 2.2, „Falle Gegenkonto").
#
# Bewusst strenger als noetig: Eine Anzahlung mit Steuer auf einem Konto der
# Klasse 1 (etwa 1518) kann der Bot so nicht vorschlagen. Das bucht ein
# Mensch in der Erfassungsmaske; dort gilt die Pruefung nicht.
GEGENKONTO_KLASSE = "1"


def vorschlag_zum_beleg(
    db: Session,
    mandant_id: UUID,
    *,
    beleg_id: UUID,
    agent_zugang_id: UUID,
    datum: date,
    zeilen: list[dict],
    buchungstext: str,
    konfidenz: int,
    begruendung: str,
    fundstellen: list[dict],
    belegdatum: date | None = None,
    leistungsdatum: date | None = None,
) -> tuple[dict, bool]:
    """Legt den Vorschlag eines Agenten zu einem Beleg ab — einmal.

    Gibt (Vorschlag, neu) zurueck. Liegt zu dem Beleg schon ein offener
    Vorschlag, kommt DER zurueck und es wird nichts angelegt: Ein
    Transport-Job, der nach einem Abbruch von vorn beginnt, soll keinen
    zweiten Vorschlag erzeugen. Der neue Inhalt geht dabei verloren — die
    Antwort sagt das mit `neu = False`. Korrigieren heisst: in fibuklar
    verwerfen, dann neu vorschlagen.

    Abgewiesen wird, was eine Doppelbuchung vorbereiten wuerde: ein Beleg,
    an dem schon eine nicht stornierte Buchung haengt, und einer, den ein
    Mensch aus dem Eingang genommen hat.
    """
    stand = beleg_herkunft.stand(db, mandant_id, beleg_id)
    if stand is None:
        raise BelegUnbekannt("Diesen Beleg gibt es nicht.")

    vorhanden = vorschlaege.offen_zum_beleg(db, mandant_id, beleg_id)
    if vorhanden is not None:
        return vorschlaege.einzeln(db, mandant_id, vorhanden), False

    if stand["gebucht"]:
        raise VorschlagKonflikt(
            "Dieser Beleg ist schon gebucht. Ein zweiter Vorschlag würde eine "
            "Doppelbuchung vorbereiten; eine Teilzahlung bucht ein Mensch in der "
            "Erfassungsmaske."
        )
    if stand["verworfen"]:
        raise VorschlagKonflikt(
            "Dieser Beleg wurde in fibuklar aus dem Eingang genommen. Ein "
            "Vorschlag dazu wird nicht angelegt."
        )

    for nr, z in enumerate(zeilen, start=1):
        konto = str(z.get("konto") or "").strip()
        if z.get("steuerschluessel") and konto.startswith(GEGENKONTO_KLASSE):
            raise KIFehler(
                f"Zeile {nr}: Konto {konto} ist ein Finanz- oder Privatkonto "
                "(Klasse 1) und trägt auf diesem Weg keinen Steuerschlüssel. Die "
                "Steuer gehört an das Aufwands- oder Erlöskonto; die Gegenseite "
                "(Bank, Kasse, Verbindlichkeiten) bleibt ohne Schlüssel."
            )

    try:
        # Sicherungspunkt: Zwei gleichzeitige Laeufe sehen beide oben noch
        # keinen offenen Vorschlag. Der zweite scheitert am Teilindex aus 0042
        # — das ist hier kein Fehler, sondern die Antwort „gibt es schon".
        with db.begin_nested():
            ergebnis = buchung_vorschlagen(
                db,
                mandant_id,
                datum=datum.isoformat(),
                zeilen=zeilen,
                buchungstext=buchungstext,
                quelle="AGENT",
                beleg_id=beleg_id,
                belegdatum=belegdatum,
                leistungsdatum=leistungsdatum,
                konfidenz=konfidenz,
                begruendung=begruendung,
                fundstellen=fundstellen,
                agent_zugang_id=agent_zugang_id,
            )
    except IntegrityError:
        vorhanden = vorschlaege.offen_zum_beleg(db, mandant_id, beleg_id)
        if vorhanden is None:
            raise
        return vorschlaege.einzeln(db, mandant_id, vorhanden), False

    assert ergebnis["vorschlag_id"] is not None
    return vorschlaege.einzeln(db, mandant_id, UUID(ergebnis["vorschlag_id"])), True


def vorschlaege_offen(db: Session, mandant_id: UUID) -> list[dict]:
    """Was noch auf eine Entscheidung wartet — damit das Modell nicht
    denselben Vorgang zweimal vorschlaegt."""
    return [
        {
            "vorschlag_id": v["id"],
            "datum": v["datum"],
            "buchungstext": v["buchungstext"],
            "zeilen": v["zeilen"],
            "ausgeglichen": v["ausgeglichen"],
            "erstellt_am": v["erstellt_am"],
        }
        for v in vorschlaege.liste(db, mandant_id, "OFFEN")
    ]

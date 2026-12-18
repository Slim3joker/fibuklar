"""Doppelte Belege finden — am Inhalt, nicht am Dateinamen.

Warum nicht ueber den Dateinamen: Derselbe Beleg kommt ueber drei Wege herein
und heisst jedes Mal anders — ``paperless-171`` aus der Bruecke, ein Handyfoto
aus dem Scanner-Ordner, ``Invoice-E5F5DE2A-0011.pdf`` aus der Mail. Der Name
sagt nichts ueber den Inhalt. Die Pruefsumme (``beleg.datei_hash``) ist zwar
scharf, erkennt aber nur die byte-gleiche Datei: Eine Rechnung, die einmal als
PDF und einmal als Scan vorliegt, hat zwei verschiedene Pruefsummen und
trotzdem denselben Vorgang.

Woran ein Doppel erkannt wird, in dieser Reihenfolge:

1. **Dokumentnummer.** Rechnungsnummer, Belegnummer oder Receipt-Nummer aus dem
   OCR-Text — der staerkste Beweis, weil der Aussteller sie einmalig vergibt.
   Zwei verschiedene Nummern schliessen ein Doppel aus, auch bei gleichem
   Betrag: Abo-Rechnungen (Anthropic, ElevenLabs) sehen jeden Monat gleich aus
   und tragen jedes Mal eine neue Nummer.
2. **Ohne Nummer:** gleiches Belegdatum, gleicher Betrag und sehr aehnlicher
   Text (>= 0,95). Zwei Sicherungen, damit eine Vorlage nicht als Doppel gilt.
3. **Rechnung und Zahlungsbeleg desselben Vorgangs** tragen oft dieselbe
   Rechnungsnummer, sind aber zwei Dokumente zu EINER Zahlung. Sie werden als
   Paar gemeldet und nicht zum Aussortieren vorgeschlagen — wer die Quittung
   wegwirft, hat die Zahlung nicht mehr belegt.

``finde_doppelte`` entscheidet nichts. Es liefert Gruppen mit einem Vorschlag,
welcher Beleg bleiben soll (der gebuchte oder der Einkommensteuer zugeordnete,
sonst die Rechnung, sonst der aeltere); aussortiert wird ueber
``belege.verwerfen`` — mit Grund, protokolliert, und die Datei bleibt im Archiv
(Migration 0029, § 147 AO).

AUTOMATISCH AUSSORTIEREN (DOPPEL-02)

``automatisch_aussortieren`` handelt ohne Rueckfrage, aber nur im sicheren
Fall: dieselbe Dokumentnummer, kein abweichender Betrag, hoechstens 31 Tage
zwischen den Daten, und entweder dieselbe Bauart oder Rechnung und
Zahlungsbeleg. Gutschriften nie — eine Gutschrift mit der Nummer der Rechnung
ist eine Erstattung, kein Doppel. Verglichen wird mit ALLEN Belegen, auch mit
gebuchten, aussortierten und der Einkommensteuer zugeordneten: Genau dort lag
die Luecke, durch die Hakan am 06.11.2026 18 Zahlungsbelege von Hand
aussortieren musste. Ein Beleg, den jemand zurueckgeholt hat, wird nie wieder
automatisch aussortiert.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

# ---------------------------------------------------------------------------
# Text lesen
# ---------------------------------------------------------------------------

# „Rechnungsnummer M226-14645-4999-0-25082026", „Invoice number E5F5DE2A0004",
# „Invoice No.：2026-09-6002P", „Rechnung #— CB-2026-10-126336",
# „Belegnummer 23704806", „Receipt number 2928-2951-1482".
_NUMMER_MUSTER = (
    re.compile(
        r"(?:rechnungs?|invoice)[\s\-]*(?:nummer|number|no\.?|nr\.?)"
        r"\s*[:#：—–\-]?\s*([A-Z0-9][A-Z0-9\-/.]{3,40})",
        re.IGNORECASE,
    ),
    re.compile(
        r"rechnung\s*#\s*[—–\-]?\s*([A-Z0-9][A-Z0-9\-/.]{3,40})", re.IGNORECASE
    ),
    re.compile(
        r"beleg(?:nummer|[\s\-]?nr\.?)\s*[:#：]?\s*([A-Z0-9][A-Z0-9\-/.]{3,40})",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:receipt|quittung)[\s\-]*(?:number|no\.?|nr\.?)"
        r"\s*[:#：]?\s*([A-Z0-9][A-Z0-9\-/.]{3,40})",
        re.IGNORECASE,
    ),
)

# Die Bauart steht im Kopf des Dokuments. Reihenfolge ist Absicht: Ein
# Zahlungsbeleg nennt die Rechnungsnummer mit, sonst gaelte er als Rechnung.
# Erstattung und Storno stehen vor allem anderen: Sie nennen die Nummer der
# Rechnung, die sie zuruecknehmen, und heissen oft „Refund receipt“. Ohne
# diese Zeile galt die Sandcastles-„Rückerstattung“ am 06.11.2026 als zweite
# Rechnung und wurde als Doppel aussortiert (BELEGWEG-04).
_ART_MUSTER = (
    ("GUTSCHRIFT", ("erstattung", "refund", "storno")),
    ("ZAHLUNGSBELEG", ("zahlungsbeleg", "zahlungsbest", "payment receipt", "receipt")),
    ("QUITTUNG", ("quittung", "kassenbeleg", "kassenzettel")),
    ("GUTSCHRIFT", ("gutschrift", "credit note")),
    ("RECHNUNG", ("rechnung", "invoice", "rechnungsnummer")),
)

_ARTEN_RECHNUNGSSEITE = {"RECHNUNG", "ZAHLUNGSBELEG", "QUITTUNG"}

# Ab hier ist der Text so gleich, dass es derselbe Vorgang sein muss. 0,95 und
# nicht 0,80: Monatsrechnungen desselben Anbieters liegen bei 0,78–0,87, weil
# nur Nummer und Datum wechseln.
_SCHWELLE_GLEICHER_TEXT = 0.95

_MAX_ZEICHEN_FINGERABDRUCK = 800


def normalisiere(wert: str) -> str:
    """Kleinschreibung, ohne Umlaute, nur Buchstaben, Ziffern und Leerzeichen."""
    wert = (wert or "").lower()
    wert = unicodedata.normalize("NFKD", wert).encode("ascii", "ignore").decode()
    wert = re.sub(r"[^a-z0-9 ]", " ", wert)
    return re.sub(r"\s+", " ", wert).strip()


def dokumentnummer(ocr: str) -> str:
    """Die Nummer, die der Aussteller vergeben hat — oder ``""``.

    Normalisiert (Grossbuchstaben, ohne Trenner), damit „M226-14645" und
    „M226 14645" als dieselbe Nummer gelten.
    """
    text_ = ocr or ""
    for muster in _NUMMER_MUSTER:
        for treffer in muster.finditer(text_):
            roh = treffer.group(1).strip(" .,;:-/")
            kern = re.sub(r"[^A-Za-z0-9]", "", roh).upper()
            # Eine „Nummer" ohne Ziffern ist ein Wort (etwa „INVOICE") und
            # traegt nichts zur Identitaet bei.
            if len(kern) >= 6 and sum(c.isdigit() for c in kern) >= 3:
                return kern
    return ""


def dokumentart(ocr: str) -> str:
    """RECHNUNG, ZAHLUNGSBELEG, QUITTUNG, GUTSCHRIFT oder UNBEKANNT.

    Nur der Kopf wird angesehen: Weiter unten nennt fast jeder Beleg die
    Rechnungsnummer, und „Rechnung" im Fliesstext macht sonst jeden
    Zahlungsbeleg zur Rechnung.
    """
    kopf = normalisiere((ocr or "")[:400])
    for art, woerter in _ART_MUSTER:
        if any(w in kopf for w in woerter):
            return art
    return "UNBEKANNT"


def fingerabdruck(ocr: str) -> str:
    """Die ersten Zeichen des Textes, normalisiert — Grundlage des Vergleichs."""
    return normalisiere(ocr)[:_MAX_ZEICHEN_FINGERABDRUCK]


def aehnlichkeit(a: str, b: str) -> float:
    """Wie gleich zwei Fingerabdruecke sind, 0 bis 1 — immer dieselbe Zahl.

    ``SequenceMatcher`` ist bei Texten mit sehr unterschiedlicher Laenge nicht
    symmetrisch: Fuer dasselbe Paar kamen 0,01 und 0,35 heraus, je nachdem
    welche Seite links stand. Deshalb wird auf die kuerzere Laenge beschnitten
    und in beide Richtungen gerechnet; der hoehere Wert gilt.
    """
    if not a or not b:
        return 0.0
    laenge = min(len(a), len(b))
    links, rechts = a[:laenge], b[:laenge]
    return max(
        SequenceMatcher(None, links, rechts).ratio(),
        SequenceMatcher(None, rechts, links).ratio(),
    )


# ---------------------------------------------------------------------------
# Belege einlesen
# ---------------------------------------------------------------------------

_ABFRAGE = """
    SELECT b.id, b.original_datei, b.zeitstempel_gesehen, b.datei_hash,
           e.strukturiert, e.ocr_text, e.status,
           v.grund AS verworfen_grund,
           (EXISTS (SELECT 1 FROM est_posten p
                     WHERE p.beleg_id = b.id AND p.zurueckgenommen_am IS NULL)
            OR EXISTS (SELECT 1 FROM est_nachweis n
                        WHERE n.beleg_id = b.id AND n.zurueckgenommen_am IS NULL))
               AS einkommensteuer,
           (SELECT count(*) FROM buchung bu
             WHERE bu.beleg_id = b.id
               AND NOT EXISTS (SELECT 1 FROM buchung s
                                WHERE s.stornobuchung_von_id = bu.id)) AS verwendungen,
           (SELECT count(*) FROM beleg_herkunft h WHERE h.beleg_id = b.id) AS herkuenfte,
           (v.beleg_id IS NOT NULL) AS verworfen
      FROM beleg b
      LEFT JOIN LATERAL (
            SELECT * FROM beleg_extraktion x
             WHERE x.beleg_id = b.id
             ORDER BY x.lauf_nr DESC
             LIMIT 1
      ) e ON true
      LEFT JOIN beleg_verworfen v ON v.beleg_id = b.id
     WHERE b.mandant_id = :m
     ORDER BY b.zeitstempel_gesehen
"""


def _betrag(strukturiert: dict) -> str:
    """Der Betrag als Dezimaltext (fuer den Vergleich) oder ``""``.

    Bei mehrdeutigen Betraegen zaehlt der einzige Kandidat — dieselbe Regel wie
    in ``beleg_vorschlag._vergleichsschluessel``: Auch eine Dollerrechnung kann
    derselbe Vorgang wie die Quittung daneben sein.
    """
    feld = strukturiert.get("betrag_brutto") or {}
    wert = feld.get("wert")
    if wert is None:
        kandidaten = feld.get("kandidaten") or []
        if len(kandidaten) == 1:
            wert = kandidaten[0].get("wert")
    if wert in (None, ""):
        return ""
    try:
        return str(Decimal(str(wert)).quantize(Decimal("0.01")))
    except (InvalidOperation, ValueError):
        return ""


def _datum(strukturiert: dict) -> str:
    feld = strukturiert.get("belegdatum") or {}
    if feld.get("wert"):
        return str(feld["wert"])
    for kandidat in feld.get("kandidaten") or []:
        if kandidat.get("wert"):
            return str(kandidat["wert"])
    return ""


def _lies(db: Session, mandant_id: UUID) -> list[dict]:
    zeilen = db.execute(text(_ABFRAGE), {"m": mandant_id}).all()
    belege = []
    for z in zeilen:
        roh = z.strukturiert or {}
        if isinstance(roh, str):
            try:
                roh = json.loads(roh)
            except json.JSONDecodeError:
                roh = {}
        ocr = z.ocr_text or ""
        belege.append(
            {
                "id": str(z.id),
                "dateiname": (roh.get("dateiname") or "")[:120],
                "erfasst_am": z.zeitstempel_gesehen.isoformat(),
                "datum": _datum(roh),
                "betrag": _betrag(roh),
                "nummer": dokumentnummer(ocr),
                "dokumentart": dokumentart(ocr),
                "fingerabdruck": fingerabdruck(ocr),
                "gebucht": z.verwendungen > 0,
                "verwendungen": z.verwendungen,
                "herkuenfte": z.herkuenfte,
                "verworfen": bool(z.verworfen),
                "verworfen_grund": z.verworfen_grund,
                # Der Einkommensteuer zugeordnet (Posten oder Nachweis): wie
                # gebucht erledigt — nur eben privat.
                "einkommensteuer": bool(z.einkommensteuer),
            }
        )
    return belege


# ---------------------------------------------------------------------------
# Vergleichen
# ---------------------------------------------------------------------------


def _urteil(a: dict, b: dict) -> tuple[str, str, str] | None:
    """(Art, Sicherheit, Begruendung) oder None, wenn kein Doppel vorliegt."""
    nummer_gleich = bool(a["nummer"]) and a["nummer"] == b["nummer"]
    nummern_verschieden = (
        bool(a["nummer"]) and bool(b["nummer"]) and a["nummer"] != b["nummer"]
    )
    if nummern_verschieden:
        # Zwei vom Aussteller vergebene Nummern sind zwei Dokumente. Das ist
        # der Fall, der Abo-Rechnungen vor dem falschen Vorwurf bewahrt.
        return None

    if nummer_gleich:
        if (
            a["dokumentart"] != b["dokumentart"]
            and {a["dokumentart"], b["dokumentart"]} <= _ARTEN_RECHNUNGSSEITE
        ):
            return (
                "PAAR",
                "hoch",
                f"Rechnung {a['nummer']} und Zahlungsbeleg desselben Vorgangs — "
                "zwei Dokumente zu einer Zahlung.",
            )
        return (
            "DOPPELT",
            "hoch",
            f"Beide Belege tragen die Dokumentnummer {a['nummer']}.",
        )

    gleich_aehnlich = aehnlichkeit(a["fingerabdruck"], b["fingerabdruck"])
    if (
        a["datum"]
        and a["datum"] == b["datum"]
        and a["betrag"]
        and a["betrag"] == b["betrag"]
        and gleich_aehnlich >= _SCHWELLE_GLEICHER_TEXT
    ):
        return (
            "DOPPELT",
            "mittel",
            "Gleiches Datum, gleicher Betrag und zu "
            f"{round(gleich_aehnlich * 100)} % gleicher Text.",
        )
    return None


def _behalten_kandidat(gruppe: list[dict]) -> str:
    """Der Beleg, der bleiben soll: gebucht schlaegt ungebucht, der
    Einkommensteuer zugeordnet schlaegt offen, dann Rechnung vor Zahlungsbeleg
    (die Rechnung traegt die Buchung), dann der aeltere Eintrag, zuletzt die
    Zahl der Herkuenfte.

    Der aeltere vor dem neueren: Bis 06.11.2026 sortierte die Funktion
    absteigend und behielt damit den NEUEREN, entgegen ihrer Beschreibung.
    Jede neue Kopie haette den bisher behaltenen Beleg verdraengt.
    """
    sortiert = sorted(
        gruppe,
        key=lambda b: (
            not b["gebucht"],
            not b.get("einkommensteuer", False),
            b["dokumentart"] != "RECHNUNG",
            b["erfasst_am"],
            -b["herkuenfte"],
        ),
    )
    return sortiert[0]["id"]


def _offen(b: dict) -> bool:
    """Noch abzuarbeiten: weder gebucht noch aussortiert noch privat zugeordnet."""
    return not (b["gebucht"] or b["verworfen"] or b.get("einkommensteuer"))


def finde_doppelte(db: Session, mandant_id: UUID) -> list[dict]:
    """Gruppen inhaltlich gleicher Belege, die schaerfste zuerst.

    Verworfene Belege zaehlen nicht mit: Sie sind schon entschieden. Sie als
    Vergleichspartner zu nehmen wuerde einen Beleg erneut melden, den jemand
    bewusst aus dem Eingang genommen hat.
    """
    belege = [b for b in _lies(db, mandant_id) if not b["verworfen"]]

    # Nur innerhalb gleicher Nummer oder gleichen Betrags vergleichen. Ohne
    # diese Einschraenkung waeren es bei 500 Belegen 125.000 Textvergleiche.
    nach_nummer: dict[str, list[dict]] = defaultdict(list)
    nach_betrag: dict[str, list[dict]] = defaultdict(list)
    for b in belege:
        if b["nummer"]:
            nach_nummer[b["nummer"]].append(b)
        if b["betrag"]:
            nach_betrag[b["betrag"]].append(b)

    kandidaten: dict[tuple[str, str], tuple[str, str, str]] = {}
    for eimer in (nach_nummer, nach_betrag):
        for gruppe in eimer.values():
            if len(gruppe) < 2:
                continue
            for i, a in enumerate(gruppe):
                for b in gruppe[i + 1 :]:
                    schluessel = tuple(sorted((a["id"], b["id"])))
                    if schluessel in kandidaten:
                        continue
                    urteil = _urteil(a, b)
                    if urteil:
                        kandidaten[schluessel] = urteil

    if not kandidaten:
        return []

    # Zusammenhängende Gruppen: A~B und B~C ergibt eine Gruppe aus dreien.
    nachbar: dict[str, set[str]] = defaultdict(set)
    urteil_je_paar = {}
    for (links, rechts), urteil in kandidaten.items():
        nachbar[links].add(rechts)
        nachbar[rechts].add(links)
        urteil_je_paar[frozenset((links, rechts))] = urteil

    gesehen: set[str] = set()
    je_id = {b["id"]: b for b in belege}
    ergebnis: list[dict] = []
    for start in sorted(nachbar):
        if start in gesehen:
            continue
        stapel = [start]
        mitglieder = set()
        while stapel:
            aktuell = stapel.pop()
            if aktuell in mitglieder:
                continue
            mitglieder.add(aktuell)
            stapel.extend(nachbar[aktuell] - mitglieder)
        gesehen |= mitglieder
        if len(mitglieder) < 2:
            continue

        paare = [
            urteil
            for paar, urteil in urteil_je_paar.items()
            if paar <= mitglieder
        ]
        # Eine Gruppe ist nur dann ein Doppel, wenn mindestens ein Paar es sagt;
        # sonst ist sie ein Rechnungs-/Belegpaar.
        art = "DOPPELT" if any(u[0] == "DOPPELT" for u in paare) else "PAAR"
        sicherheit = "hoch" if any(u[1] == "hoch" for u in paare) else "mittel"
        gruppe = [je_id[i] for i in sorted(mitglieder)]
        behalten = _behalten_kandidat(gruppe)
        ergebnis.append(
            {
                "art": art,
                "sicherheit": sicherheit,
                "grund": paare[0][2] if len(paare) == 1 else " | ".join(
                    sorted({u[2] for u in paare})
                ),
                "belege": gruppe,
                "behalten": behalten,
                # Beim Paar wird nichts zum Aussortieren vorgeschlagen: Die
                # Quittung belegt die Zahlung, die Rechnung den Aufwand.
                # Vorgeschlagen wird nur, was noch offen ist — ein gebuchter
                # oder privat zugeordneter Beleg ist schon entschieden.
                "aussortieren": []
                if art == "PAAR"
                else [b["id"] for b in gruppe if b["id"] != behalten and _offen(b)],
            }
        )

    # Doppelte zuerst, dann die sicheren, dann die grossen Gruppen.
    ergebnis.sort(
        key=lambda g: (
            g["art"] != "DOPPELT",
            g["sicherheit"] != "hoch",
            -len(g["belege"]),
        )
    )
    return ergebnis


# ---------------------------------------------------------------------------
# Automatisch aussortieren (DOPPEL-02)
# ---------------------------------------------------------------------------

PRAEFIX_DOPPELT = "Doppelt (automatisch)"
PRAEFIX_ERBE = "Schon einmal aussortiert (automatisch)"

# Rechnung und Doppel liegen am selben Tag, Rechnung und Zahlungsbeleg wenige
# Tage auseinander. Weiter auseinander ist eher eine Nummer, die der Aussteller
# wiederverwendet (oder eine, die das Muster falsch gegriffen hat) — dann lieber
# von Hand.
MAX_TAGE_ABSTAND = 31

_ZAHLUNGSSEITE = {"ZAHLUNGSBELEG", "QUITTUNG"}


def ist_doppel_grund(grund: str | None) -> bool:
    """Wurde der Beleg aussortiert, WEIL er ein Doppel war?

    Dann ist er nicht „entschieden" im Sinn von „privat" oder „kein Beleg":
    Er wurde zugunsten eines anderen Belegs weggelegt, und der andere ist der,
    der zaehlt. Die festen Gruende der Oberflaeche beginnen alle mit
    „Doppelt", ebenso die automatischen und der aus ``wartung/doppelte.py``.
    """
    return (grund or "").strip().lower().startswith("doppelt")


def _tage_abstand(a: str, b: str) -> int | None:
    try:
        return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days)
    except (TypeError, ValueError):
        return None


def beziehung(a: dict, b: dict) -> str | None:
    """``GLEICH``, ``PAAR`` oder ``None`` — nur die sichere Art.

    Strenger als ``_urteil``: Hier wird ohne Rueckfrage aussortiert. Deshalb
    zaehlt nur die Dokumentnummer, und zwei Sicherungen kommen dazu — gleicher
    Betrag, sofern beide gelesen sind, und Daten nah beieinander.
    """
    if not a["nummer"] or a["nummer"] != b["nummer"]:
        return None
    if a["betrag"] and b["betrag"] and a["betrag"] != b["betrag"]:
        return None
    abstand = _tage_abstand(a["datum"], b["datum"])
    if abstand is not None and abstand > MAX_TAGE_ABSTAND:
        return None
    arten = {a["dokumentart"], b["dokumentart"]}
    if len(arten) == 1:
        # Zwei Gutschriften mit einer Nummer: lieber von Hand.
        return None if "GUTSCHRIFT" in arten else "GLEICH"
    if "RECHNUNG" in arten and arten <= {"RECHNUNG", *_ZAHLUNGSSEITE}:
        return "PAAR"
    return None


def _name(b: dict) -> str:
    return (b.get("dateiname") or f"Beleg {b['id'][:8]}")[:80]


def _zustand(b: dict) -> str:
    if b["gebucht"]:
        return "gebucht"
    if b.get("einkommensteuer"):
        return "der Einkommensteuer zugeordnet"
    if b["verworfen"]:
        return "aussortiert"
    return "im Eingang"


def _grund_gegen(b: dict, behalten: dict, art: str) -> str:
    nummer = behalten["nummer"]
    ziel = f"„{_name(behalten)}“ ({_zustand(behalten)})"
    if art == "GLEICH":
        return f"{PRAEFIX_DOPPELT}: gleiche Rechnungsnummer {nummer} wie {ziel}"
    if b["dokumentart"] in _ZAHLUNGSSEITE:
        return f"{PRAEFIX_DOPPELT}: Zahlungsbeleg zur Rechnung {ziel}, Rechnungsnummer {nummer}"
    return f"{PRAEFIX_DOPPELT}: Rechnung zum Zahlungsbeleg {ziel}, Rechnungsnummer {nummer}"


def _zurueckgeholt(db: Session, mandant_id: UUID, ids: list[str]) -> set[str]:
    """Belege, die schon einmal aus „Aussortiert" zurueckgeholt wurden.

    Wer das getan hat, hat entschieden. Die Automatik fasst sie nicht mehr an.
    """
    if not ids:
        return set()
    zeilen = db.execute(
        text(
            "SELECT DISTINCT objekt_id::text FROM audit_log"
            " WHERE mandant_id = :m AND aktion = 'BELEG_ZURUECKGEHOLT'"
            "   AND objekt_typ = 'BELEG' AND objekt_id::text = ANY(:ids)"
        ),
        {"m": mandant_id, "ids": list(ids)},
    ).all()
    return {z[0] for z in zeilen}


def automatisch_aussortieren(
    db: Session,
    mandant_id: UUID,
    beleg_id: UUID | str,
    *,
    ausfuehren: bool = True,
) -> list[dict]:
    """Gleicht einen Beleg mit allen anderen ab und sortiert eindeutige Doppel aus.

    Gedacht fuer den Moment, in dem ein Beleg zum ersten Mal gelesen ist —
    beim Hochladen und bei der Einlieferung aus Paperless. Drei Faelle:

    1. **Es gibt den Vorgang schon** (gebucht, privat zugeordnet oder im
       Eingang): Behalten wird nach ``_behalten_kandidat``, aussortiert wird
       jeder OFFENE andere Beleg der Gruppe — auch der Zahlungsbeleg, der vor
       seiner Rechnung kam.
    2. **Es gibt ihn nur aussortiert**, mit einem Grund wie „Privat": Der neue
       Beleg folgt dieser Entscheidung und bekommt ihren Grund.
    3. **Es gibt ihn nur als aussortiertes Doppel**: nichts tun. Dann ist
       vermutlich DIESER Beleg der, zugunsten dessen das Doppel wegkam.

    ``ausfuehren=False`` rechnet nur (fuer ``wartung/doppelte.py``).
    Zurueck kommt je aussortiertem Beleg Kennung, Dateiname und Grund.
    """
    belege = _lies(db, mandant_id)
    je_id = {b["id"]: b for b in belege}
    neu = je_id.get(str(beleg_id))
    if neu is None or not _offen(neu) or not neu["nummer"]:
        return []
    partner = [b for b in belege if b["id"] != neu["id"] and beziehung(neu, b)]
    if not partner:
        return []
    gesperrt = _zurueckgeholt(db, mandant_id, [neu["id"], *(b["id"] for b in partner)])
    if neu["id"] in gesperrt:
        return []

    entscheidungen: list[tuple[dict, str]] = []
    lebend = [b for b in partner if not b["verworfen"]]
    if lebend:
        gruppe = [neu, *lebend]
        behalten = je_id[_behalten_kandidat(gruppe)]
        for b in gruppe:
            if b["id"] == behalten["id"] or not _offen(b) or b["id"] in gesperrt:
                continue
            art = beziehung(b, behalten)
            if art:
                entscheidungen.append((b, _grund_gegen(b, behalten, art)))
    else:
        entschieden = [b for b in partner if not ist_doppel_grund(b["verworfen_grund"])]
        if entschieden:
            # Die Entscheidung von Hand vor einer geerbten, dann die aeltere.
            entschieden.sort(
                key=lambda b: (
                    (b["verworfen_grund"] or "").startswith(PRAEFIX_ERBE),
                    b["erfasst_am"],
                )
            )
            vorbild = entschieden[0]
            grund = vorbild["verworfen_grund"] or ""
            if not grund.startswith(PRAEFIX_ERBE):
                grund = (
                    f"{PRAEFIX_ERBE}: {grund} — gleiche Rechnungsnummer "
                    f"{neu['nummer']} wie „{_name(vorbild)}“"
                )
            entscheidungen.append((neu, grund))

    if ausfuehren:
        # Hier und nicht oben: belege zieht boto3 und die Archiv-Anbindung
        # nach, die das reine Erkennen nicht braucht.
        from app.services import belege as belege_dienst

        for b, grund in entscheidungen:
            belege_dienst.verwerfen(
                db,
                mandant_id=mandant_id,
                beleg_id=UUID(b["id"]),
                grund=grund,
                benutzer_id=None,
                automatisch=True,
            )
    return [
        {"beleg_id": b["id"], "dateiname": b["dateiname"], "grund": grund}
        for b, grund in entscheidungen
    ]

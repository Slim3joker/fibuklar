"""Was koennte dieser Beleg sein? — ein Vorschlag aus den eigenen Buchungen.

Der Belegeingang liest Betrag, Datum und Steuersatz. Das Konto steht auf
keinem Beleg. Diese Datei schlaegt es trotzdem vor, und zwar aus der einzigen
Quelle, die dafuer belastbar ist: **wie derselbe Aussteller bisher gebucht
wurde.**

WIE DER AUSSTELLER ERKANNT WIRD

An Merkmalen, die ein Aussteller auf jede seiner Rechnungen druckt und die
sonst niemand traegt: seine USt-IdNr., seine IBAN, seine Internetadresse. Sie
werden im gelesenen Text gesucht und in den Texten der frueheren, bereits
gebuchten Belege desselben Mandanten wiedergefunden. Die eigene USt-IdNr. des
Mandanten zaehlt nicht — sie steht bei Reverse Charge auf jeder
Eingangsrechnung und wuerde lauter verschiedene Lieferanten zu einem machen.

WAS VORGESCHLAGEN WIRD — UND WAS NICHT

Das Konto, das in der MEHRHEIT dieser frueheren Buchungen stand, mit Seite,
Gegenkonto und Steuer der juengsten davon. Kein Vorschlag, wenn

  * kein Merkmal gefunden wurde oder kein frueherer Beleg es traegt,
  * die frueheren Buchungen sich nicht mehrheitlich einig sind,
  * eine fruehere Buchung aufgeteilt war (mehrere Konten) — daraus laesst
    sich kein einzelnes Konto ablesen.

Bei einem neuen Lieferanten kommt also nichts. Das ist Absicht: Ein Konto zu
raten, waere die Sorte Hilfe, die CLAUDE.md verbietet („nichts erfinden").
Stornierte Buchungen und Stornos zaehlen nicht mit — was zurueckgenommen
wurde, ist kein Vorbild.

Der Vorschlag ist ein VORSCHLAG. Er traegt immer dazu, worauf er sich stuetzt
(Merkmal, Anzahl, letzte Buchung), und die Maske zeigt das an.

Entschieden am 06.10.2026, KORREKTUREN.md OCR-01.

DIE VERMUTUNG NACH BELEGART (`vermuten`)

Fuer einen Aussteller, von dem noch nichts gebucht ist, gibt es keine
Erfahrung. Dort tritt eine zweite, schwaechere Stufe ein: Der Belegtext wird
nach den Suchbegriffen der Kategorien durchsucht (`kategorie.suchbegriffe`,
z. B. „mobilfunk" -> Telefon -> 4920). Das Konto kommt dabei aus den
Stammdaten, nicht aus dieser Datei — hier steht keine einzige Kontonummer.

Das ist ausdruecklich eine VERMUTUNG und heisst auch so: Sie nennt die
Stichworte, auf die sie sich stuetzt, und dass die Zuordnung ungeprueft ist
(alle Kategorien stehen auf `verifiziert = false`). Sie entfaellt, sobald
zwei Kategorien gleich gut passen. Entschieden am 06.10.2026, KORREKTUREN.md
OCR-02.
"""
from __future__ import annotations

import re
from collections import Counter
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import mandant as mandant_dienst

# USt-IdNr. Bewusst nur Formen, die sich nicht mit gewoehnlichen Woertern
# verwechseln lassen; eine uebersehene Nummer kostet nur einen Vorschlag.
# Aufbau je Mitgliedstaat nach der Uebersicht des BZSt („Aufbau der
# USt-IdNr. in den EU-Mitgliedstaaten") — aus dem Gedaechtnis gesetzt und
# deshalb auf die Laender beschraenkt, deren Form eindeutig ist.
_UST_ID = re.compile(
    r"\b(DE ?\d{9}|ATU ?\d{8}|NL ?\d{9}B\d{2}|LU ?\d{8}|BE ?0\d{9}|EU ?\d{9})\b"
)
# IBAN: Laenderkennung, zwei Pruefziffern, dann Ziffern/Buchstaben, auf
# Rechnungen meist in Vierergruppen gedruckt.
_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?)\b")
_DOMAIN = re.compile(
    r"\b(?:https?://|www\.)([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})", re.IGNORECASE
)

_ART_WORT = {
    "UST_ID": "USt-IdNr.",
    "IBAN": "IBAN",
    "DOMAIN": "Internetadresse",
}


def _kompakt(wert: str) -> str:
    return re.sub(r"\s+", "", wert).upper()


def merkmale_finden(beleg_text: str, eigene: set[str] | None = None) -> list[tuple[str, str]]:
    """Die Ausstellermerkmale eines Belegtextes, staerkstes zuerst.

    Rueckgabe: Liste aus (Art, Wert), Wert ohne Leerzeichen und in
    Grossbuchstaben — so wird auch verglichen.
    """
    eigene = {_kompakt(e) for e in (eigene or set()) if e}
    gefunden: list[tuple[str, str]] = []
    gesehen: set[str] = set()

    def nimm(art: str, roh: str) -> None:
        wert = _kompakt(roh)
        if wert and wert not in eigene and wert not in gesehen:
            gesehen.add(wert)
            gefunden.append((art, wert))

    for t in _UST_ID.finditer(beleg_text):
        nimm("UST_ID", t.group(1))
    for t in _IBAN.finditer(beleg_text):
        # Eine IBAN ist mindestens 15 Zeichen lang; kuerzere Treffer sind
        # Rechnungsnummern, die zufaellig so anfangen.
        if len(_kompakt(t.group(1))) >= 15:
            nimm("IBAN", t.group(1))
    for t in _DOMAIN.finditer(beleg_text):
        nimm("DOMAIN", t.group(1))
    return gefunden


def _text_des_belegs(db: Session, mandant_id: UUID, beleg_id: UUID) -> str | None:
    return db.execute(
        text(
            "SELECT ocr_text FROM beleg_extraktion"
            " WHERE beleg_id = :b AND mandant_id = :m AND ocr_text IS NOT NULL"
            " ORDER BY lauf_nr DESC LIMIT 1"
        ),
        {"b": beleg_id, "m": mandant_id},
    ).scalar()


# Alle Positionen der nicht stornierten Buchungen, deren Beleg das Merkmal
# traegt. Verglichen wird ohne Leerzeichen und ohne Gross-/Kleinschreibung —
# eine IBAN steht mal in Vierergruppen, mal am Stueck.
_FRUEHERE = text(
    """
    SELECT bu.id AS buchung_id, bu.buchungsdatum, bu.buchungstext,
           p.position_nr, p.konto_nr, p.soll_haben, p.steuerschluessel,
           p.steuersatz, k.art AS kontoart, k.geldkonto, k.bezeichnung,
           (SELECT s.art FROM steuerschluessel s
             WHERE s.schluessel = p.steuerschluessel LIMIT 1) AS steuerart
      FROM buchung bu
      JOIN buchung_status st ON st.id = bu.id
      JOIN buchungsposition p ON p.buchung_id = bu.id
      JOIN konto k ON k.nummer = p.konto_nr AND k.mandant_id IS NULL
     WHERE bu.mandant_id = :m
       AND bu.beleg_id IS NOT NULL
       AND bu.beleg_id <> :b
       AND NOT st.storniert
       AND NOT st.ist_stornobuchung
       AND EXISTS (
             SELECT 1 FROM beleg_extraktion x
              WHERE x.beleg_id = bu.beleg_id
                AND x.ocr_text IS NOT NULL
                AND position(:merkmal IN
                      upper(regexp_replace(x.ocr_text, '\\s+', '', 'g'))) > 0
           )
     ORDER BY bu.buchungsdatum DESC, bu.id, p.position_nr
    """
)


def _konto_der_buchung(positionen: list) -> dict | None:
    """Welches Konto war in dieser Buchung „das Konto", welches das Gegenkonto?

    Erzeugte Steuerzeilen (kein Schluessel, aber ein Satz) zaehlen nicht.
    Uebrig bleiben muessen genau zwei Zeilen auf verschiedenen Seiten. Das
    Konto ist dann die Zeile mit Steuerschluessel; ohne Schluessel die, die
    kein Zahlungsmittelkonto ist; sonst die mit Aufwand oder Ertrag. Laesst
    es sich so nicht entscheiden, zaehlt die Buchung nicht.
    """
    eigene = [
        p for p in positionen if not (p.steuerschluessel is None and p.steuersatz is not None)
    ]
    if len(eigene) != 2 or eigene[0].soll_haben == eigene[1].soll_haben:
        return None
    a, b = eigene

    def waehle(bedingung) -> tuple | None:
        treffer = [p for p in (a, b) if bedingung(p)]
        if len(treffer) != 1:
            return None
        konto = treffer[0]
        return konto, (b if konto is a else a)

    paar = (
        waehle(lambda p: p.steuerschluessel is not None and p.steuerart not in (None, "OHNE"))
        or waehle(lambda p: not p.geldkonto)
        or waehle(lambda p: p.kontoart in ("AUFWAND", "ERTRAG"))
    )
    if not paar:
        return None
    konto, gegen = paar

    # Was die Maske daraus machen kann: einen Satz (Vorsteuer/Umsatzsteuer —
    # den Schluessel findet der Server wieder) oder, im Sonderfall, den
    # Schluessel selbst.
    if konto.steuerschluessel is None or konto.steuerart in (None, "OHNE"):
        steuer: dict = {"art": "OHNE"}
    elif konto.steuerart in ("VST", "UST") and konto.steuersatz:
        steuer = {"art": "SATZ", "satz": str(konto.steuersatz)}
    else:
        steuer = {"art": "SCHLUESSEL", "schluessel": konto.steuerschluessel}

    return {
        "konto": konto.konto_nr,
        "konto_bezeichnung": konto.bezeichnung,
        "seite": konto.soll_haben,
        "gegenkonto": gegen.konto_nr,
        "gegenkonto_bezeichnung": gegen.bezeichnung,
        "steuer": steuer,
    }


def vorschlagen(db: Session, mandant_id: UUID, beleg_id: UUID) -> dict:
    """Der Kontovorschlag fuer einen Beleg — oder die Auskunft, warum keiner.

    Rueckgabe immer mit `grund` in Klartext; `vorschlag` ist None, wenn es
    keinen gibt.
    """
    beleg_text = _text_des_belegs(db, mandant_id, beleg_id)
    if not beleg_text:
        return {
            "vorschlag": None,
            "grund": "Aus diesem Beleg wurde kein Text gelesen.",
        }

    stammdaten = mandant_dienst.stammdaten_lesen(db, mandant_id)
    eigene = {stammdaten.ust_id} if stammdaten and stammdaten.ust_id else set()
    merkmale = merkmale_finden(beleg_text, eigene)
    if not merkmale:
        return {
            "vorschlag": None,
            "grund": (
                "Auf dem Beleg steht nichts, woran sich der Aussteller sicher "
                "wiedererkennen ließe (USt-IdNr., IBAN oder Internetadresse)."
            ),
        }

    for art, wert in merkmale:
        zeilen = db.execute(
            _FRUEHERE, {"m": mandant_id, "b": beleg_id, "merkmal": wert}
        ).all()
        if not zeilen:
            continue

        je_buchung: dict = {}
        for z in zeilen:
            je_buchung.setdefault(z.buchung_id, []).append(z)
        # Reihenfolge bleibt: juengste Buchung zuerst.
        gedeutet = [
            (positionen[0], deutung)
            for positionen in je_buchung.values()
            if (deutung := _konto_der_buchung(positionen)) is not None
        ]
        if not gedeutet:
            continue

        stimmen = Counter(d["konto"] for _, d in gedeutet)
        konto, anzahl = stimmen.most_common(1)[0]
        gesamt = len(gedeutet)
        merkmal_text = f"{_ART_WORT[art]} {wert if art != 'DOMAIN' else wert.lower()}"
        if anzahl * 2 <= gesamt:
            return {
                "vorschlag": None,
                "grund": (
                    f"Belege mit {merkmal_text} wurden bisher auf verschiedene "
                    f"Konten gebucht ({', '.join(sorted(stimmen))}) — kein "
                    "eindeutiger Vorschlag."
                ),
            }
        kopf, deutung = next((k, d) for k, d in gedeutet if d["konto"] == konto)
        return {
            "vorschlag": {
                **deutung,
                "treffer": anzahl,
                "von": gesamt,
                "merkmal": merkmal_text,
                "zuletzt_am": kopf.buchungsdatum.isoformat(),
                "zuletzt_text": kopf.buchungstext,
            },
            "grund": (
                f"{anzahl} von {gesamt} früheren Buchung"
                f"{'en' if gesamt != 1 else ''} zu Belegen mit {merkmal_text} "
                f"lief{'en' if anzahl != 1 else ''} auf Konto {konto}."
            ),
        }

    return {
        "vorschlag": None,
        "grund": (
            "Von diesem Aussteller ist noch kein Beleg gebucht — beim nächsten "
            "Mal schlägt FibuKlar vor, was Sie jetzt buchen."
        ),
    }


# ---------------------------------------------------------------------------
# Die Vermutung nach Belegart
# ---------------------------------------------------------------------------

# Woerter, die auf Rechnungen jeder Art stehen und deshalb nichts ueber die
# Art der Ausgabe sagen: „Kunde" (Kundennummer), „Versand" und „Paket" (jeder
# Onlinekauf), „Entgelt" (Entgelt netto), „Essen" (die Stadt), „Buero" und
# „Lager" (Anschriften), „Buch" und „Abo" (Buchung, Abonnement von allem
# Moeglichen). GEWAEHLT nach Augenschein, nicht gemessen.
_NICHTSSAGEND = frozenset(
    {"kunde", "versand", "paket", "entgelt", "essen", "buero", "lager", "buch", "abo"}
)

# Die Auffangkategorie wird nie vermutet — „Sonstiges" ist keine Erkenntnis.
_AUFFANG = "sonstige_ausgabe"

# Ab dieser Laenge zaehlt ein Suchbegriff auch als WortANFANG („hotel" in
# „Hotelrechnung"). Kuerzere nur als ganzes Wort — „bahn" steckt sonst in
# jeder „Bahnhofstrasse", „gas" in „Gasse".
_ANFANG_AB = 5

_UMSCHRIFT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def _woerter(beleg_text: str) -> set[str]:
    """Die Woerter des Belegs in der Schreibweise der Suchbegriffe:
    klein und ohne Umlaute."""
    return set(re.findall(r"[a-z0-9]+", beleg_text.lower().translate(_UMSCHRIFT)))


def _treffer(suchbegriffe: str, woerter: set[str]) -> list[str]:
    gefunden = []
    for begriff in suchbegriffe.lower().translate(_UMSCHRIFT).split():
        if begriff in _NICHTSSAGEND:
            continue
        if begriff in woerter or (
            len(begriff) >= _ANFANG_AB and any(w.startswith(begriff) for w in woerter)
        ):
            gefunden.append(begriff)
    return gefunden


def vermuten(db: Session, mandant_id: UUID, beleg_id: UUID) -> dict | None:
    """Welche Art Ausgabe koennte das sein? — None, wenn der Text es nicht
    hergibt oder zwei Kategorien gleich gut passen.

    Nur Ausgaben: Was im Belegeingang landet, ist in aller Regel eine
    Eingangsrechnung. Eine eigene Ausgangsrechnung traefe hier auf ein
    Aufwandskonto — auch deshalb heisst das Ergebnis Vermutung.
    """
    beleg_text = _text_des_belegs(db, mandant_id, beleg_id)
    if not beleg_text:
        return None
    woerter = _woerter(beleg_text)

    kategorien = db.execute(
        text(
            "SELECT k.schluessel, k.bezeichnung, k.konto_nr, k.suchbegriffe,"
            "       k.verifiziert, ko.bezeichnung AS konto_bezeichnung"
            "  FROM kategorie k"
            "  JOIN konto ko ON ko.nummer = k.konto_nr AND ko.mandant_id IS NULL"
            " WHERE k.richtung = 'AUSGABE'"
            "   AND k.gueltig_ab <= current_date"
            "   AND (k.gueltig_bis IS NULL OR k.gueltig_bis >= current_date)"
            " ORDER BY k.reihenfolge"
        )
    ).all()

    bewertet = [
        (k, treffer)
        for k in kategorien
        if k.schluessel != _AUFFANG and (treffer := _treffer(k.suchbegriffe or "", woerter))
    ]
    if not bewertet:
        return None
    bewertet.sort(key=lambda paar: len(paar[1]), reverse=True)
    if len(bewertet) > 1 and len(bewertet[0][1]) == len(bewertet[1][1]):
        return None
    kategorie, stichworte = bewertet[0]
    return {
        "konto": kategorie.konto_nr,
        "konto_bezeichnung": kategorie.konto_bezeichnung,
        "kategorie": kategorie.bezeichnung,
        "stichworte": stichworte,
        "verifiziert": bool(kategorie.verifiziert),
    }

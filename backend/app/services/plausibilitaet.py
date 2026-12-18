"""Was der Beleg ueber die Steuer sagt, gegen das, was gebucht werden soll.

EUR_MVP0.md S1.3: „passt der aus dem Beleg extrahierte Steuersatz
(E-Rechnung S2.3 / OCR S3.2) nicht zum gewaehlten BU-Schluessel, harte
Warnung statt stiller Uebernahme."

WARUM DAS ERST JETZT GEHT

Der Punkt stand seit dem ersten Sprintplan offen, weil eine der beiden Seiten
fehlte. Die gewaehlten Schluessel lagen immer vor; was ein Beleg sagt, lag
nirgends — bis `beleg_extraktion` (B-07, 09.09.2026) die Lesart neben den
Beleg gelegt hat. Seitdem sind beide Seiten da und vergleichbar.

WARUM WARNUNG UND KEINE SPERRE

Der Beleg ist die Quelle, aber die Lesart ist eine Behauptung ueber ihn. Ein
Satz aus einer Textebene kann aus einer Rabattzeile stammen („19 % Rabatt"),
und eine Maschine, die deshalb das Buchen verweigert, macht aus einem
Hinweis ein Hindernis. Gebucht wird weiterhin, was der Nutzer waehlt — er
sieht nur vorher, dass sein Beleg etwas anderes sagt.

WAS AUSDRUECKLICH NICHT VERGLICHEN WIRD

Schluessel **ohne** Steuersatz (`0` ohne Umsatzsteuer, `1` steuerfrei) bleiben
aussen vor. Sie sagen etwas ueber den Mandanten oder den Vorgang, nicht ueber
den Beleg: Ein Kleinunternehmer bucht die Eingangsrechnung eines Lieferanten
mit Schluessel 0, obwohl darauf voellig zu Recht 19 % stehen. Wer das als
Widerspruch meldet, warnt bei jedem einzelnen Beleg — und eine Warnung, die
immer kommt, wird nicht mehr gelesen.

Ebenso nicht gemeldet wird die Gegenrichtung: ein Satz, den der Beleg nennt
und keine Zeile benutzt. Bei einer Rechnung mit 7 % und 19 %, von der nur der
19-%-Teil gebucht wird, waere das der Normalfall und kein Fehler.
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.steuerlogik import Steuerschluessel


@dataclass(frozen=True)
class Belegsaetze:
    """Die Steuersaetze, die ein Beleg nennt — und woher man das weiss.

    `herkunft` steht so in der Warnung. Ohne sie ist der Hinweis nicht
    nachpruefbar: Der Nutzer muss wissen, ob die Zahl aus dem XML einer
    E-Rechnung stammt (exakt) oder aus der Textebene eines PDF (abgelesen).
    """

    saetze: tuple[Decimal, ...]
    herkunft: str


def _prozent(satz: Decimal) -> str:
    """19.00 -> „19 %", 7.50 -> „7,5 %". Deutsche Schreibweise, keine Nullen."""
    normalisiert = satz.normalize()
    # normalize() macht aus 19.00 die Zahl 1.9E+1 — das ist derselbe Wert,
    # liest sich aber nicht. Der Umweg ueber quantize holt ihn zurueck.
    if normalisiert == normalisiert.to_integral_value():
        normalisiert = normalisiert.quantize(Decimal("1"))
    return f"{normalisiert} %".replace(".", ",")


def _aufzaehlung(saetze: Sequence[Decimal]) -> str:
    teile = [_prozent(s) for s in saetze]
    if len(teile) == 1:
        return teile[0]
    return ", ".join(teile[:-1]) + " und " + teile[-1]


def _aus_erechnung(db: Session, *, mandant_id: UUID, beleg_id: UUID) -> Belegsaetze | None:
    """Die Saetze aus dem XML einer E-Rechnung.

    Zuerst gefragt, weil sie exakt sind: Sie stehen als Zahl im Dokument und
    muessen nicht aus einem Text geraten werden.

    `satz IS NOT NULL` schliesst die Kategorien ohne Satz aus (AE Reverse
    Charge, E befreit, K innergemeinschaftliche Lieferung). Sie tragen im
    Dokument keinen Prozentwert, und eine Null waere hier eine erfundene
    Aussage statt einer fehlenden.
    """
    zeilen = db.execute(
        text(
            "SELECT DISTINCT s.satz"
            "  FROM erech_steuersatz s"
            "  JOIN erech_rechnung r ON r.id = s.rechnung_id"
            " WHERE r.beleg_id = :b AND r.mandant_id = :m AND s.satz IS NOT NULL"
            " ORDER BY s.satz"
        ),
        {"b": beleg_id, "m": mandant_id},
    ).scalars().all()
    if not zeilen:
        return None
    return Belegsaetze(
        saetze=tuple(Decimal(z) for z in zeilen),
        herkunft="aus dem XML der E-Rechnung",
    )


def _aus_lesart(db: Session, *, mandant_id: UUID, beleg_id: UUID) -> Belegsaetze | None:
    """Die Saetze aus der juengsten Lesart des Belegs.

    Nur der hoechste `lauf_nr` zaehlt — eine Nutzerkorrektur ist eine neue
    Zeile mit hoeherer Nummer und muss die maschinelle Erstlesung schlagen.

    Der Status wird bewusst NICHT gefiltert. Ein gescheiterter oder leerer
    Lauf traegt keine Steuersaetze, und damit faellt der Vergleich von selbst
    aus. Wuerde hier auf `status = 'GELESEN'` eingeschraenkt, waere die Folge
    ein stiller Rueckgriff auf einen aelteren Lauf: Der Beleg wuerde mit einer
    Lesart verglichen, die inzwischen ueberholt ist.
    """
    zeile = db.execute(
        text(
            "SELECT x.strukturiert, x.lauf_nr, x.quelle"
            "  FROM beleg_extraktion x"
            " WHERE x.beleg_id = :b AND x.mandant_id = :m"
            " ORDER BY x.lauf_nr DESC LIMIT 1"
        ),
        {"b": beleg_id, "m": mandant_id},
    ).first()
    if zeile is None:
        return None

    strukturiert, lauf_nr, quelle = zeile
    if isinstance(strukturiert, str):
        strukturiert = json.loads(strukturiert)
    roh = (strukturiert or {}).get("steuersaetze") or []

    saetze: list[Decimal] = []
    for wert in roh:
        try:
            saetze.append(Decimal(str(wert)))
        except (InvalidOperation, ValueError):
            # Ein unlesbarer Eintrag wird uebergangen, nicht geraten. Die
            # Lesart ist aelter als dieser Code und darf sich aendern.
            continue
    if not saetze:
        return None

    herkunft = {
        "TEXTEBENE": f"aus der Textebene des Belegs gelesen (Lauf {lauf_nr})",
        "OCR": f"aus der Bilderkennung des Belegs (Lauf {lauf_nr})",
        "XML": f"aus dem XML des Belegs (Lauf {lauf_nr})",
        "NUTZERKORREKTUR": f"von dir am Beleg korrigiert (Lauf {lauf_nr})",
    }.get(quelle, f"aus der Lesart des Belegs (Lauf {lauf_nr}, Quelle {quelle})")

    return Belegsaetze(saetze=tuple(sorted(set(saetze))), herkunft=herkunft)


def saetze_des_belegs(
    db: Session, *, mandant_id: UUID, beleg_id: UUID
) -> Belegsaetze | None:
    """Welche Steuersaetze nennt dieser Beleg? `None` heisst: keine Aussage.

    `None` deckt drei verschiedene Faelle ab, die fuer den Vergleich dasselbe
    bedeuten — der Beleg wurde nie gelesen, das Lesen ist gescheitert, oder
    im Text stand kein Satz. In allen dreien gibt es nichts zu vergleichen,
    und eine Warnung waere eine Behauptung ohne Grundlage.

    Der Mandant steht in beiden Abfragen in der WHERE-Bedingung. Der Beleg
    kommt als Kennung von aussen herein; ohne die Einschraenkung liesse sich
    darueber ablesen, welche Steuersaetze auf einem fremden Beleg stehen.
    """
    return _aus_erechnung(db, mandant_id=mandant_id, beleg_id=beleg_id) or _aus_lesart(
        db, mandant_id=mandant_id, beleg_id=beleg_id
    )


def steuersatz_warnungen(
    db: Session,
    *,
    mandant_id: UUID | None,
    beleg_id: UUID | None,
    schluessel_liste: Sequence[Steuerschluessel | None],
) -> list[str]:
    """Der Vergleich. Eine Warnung je Schluessel, nicht je Zeile.

    Wer eine Rechnung auf vier Aufwandszeilen mit demselben Schluessel
    aufteilt, hat einen Widerspruch, nicht vier. Die betroffenen Zeilen
    stehen in der Warnung, damit klar ist, wo er sitzt.
    """
    if beleg_id is None or mandant_id is None:
        return []

    gewaehlt = [
        (nr, s)
        for nr, s in enumerate(schluessel_liste, start=1)
        if s is not None and s.steuersatz is not None
    ]
    if not gewaehlt:
        return []

    beleg = saetze_des_belegs(db, mandant_id=mandant_id, beleg_id=beleg_id)
    if beleg is None:
        return []

    zeilen_je_schluessel: dict[str, list[int]] = {}
    satz_je_schluessel: dict[str, Decimal] = {}
    for nr, schluessel in gewaehlt:
        if any(schluessel.steuersatz == vom_beleg for vom_beleg in beleg.saetze):
            continue
        zeilen_je_schluessel.setdefault(schluessel.schluessel, []).append(nr)
        satz_je_schluessel[schluessel.schluessel] = schluessel.steuersatz

    warnungen: list[str] = []
    for kennung, zeilen in zeilen_je_schluessel.items():
        wo = (
            f"Zeile {zeilen[0]}"
            if len(zeilen) == 1
            else "Zeilen " + ", ".join(str(z) for z in zeilen)
        )
        warnungen.append(
            f"{wo}: Steuerschlüssel {kennung} rechnet mit "
            f"{_prozent(satz_je_schluessel[kennung])}, der Beleg nennt "
            f"{_aufzaehlung(beleg.saetze)} ({beleg.herkunft}). "
            "Gebucht wird der Schlüssel, nicht der Beleg — bitte vorher prüfen, "
            "welcher Satz gilt."
        )
    return warnungen

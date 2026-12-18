"""Der Umsatzsteuer-Status des Mandanten (S6.4).

Bis hierher wurde er bei der Ersteinrichtung einmal auf `SOLL, false`
geschrieben und war danach unerreichbar. Es gab keine Route, die ihn ändern
konnte. Das war folgenreicher, als es klingt:

* Die Anlage EÜR ordnet die Erlöse seit S6.7 nach der Besteuerungsart zu —
  Zeile 12 bei § 19 UStG, Zeile 15 sonst. Ohne Schalter bekam **jede**
  Kleinunternehmerin still die Regelbesteuerung.
* Die Umsatzsteuer-Voranmeldung wertet den Status ebenfalls aus.
* Die Erfassungsmaske zeigt die EÜR-Zeile danach an.

Drei Auswertungen hingen an einem Wert, den niemand setzen konnte.

**Historisiert, nicht überschrieben.** Ein Wechsel der Besteuerungsart gilt ab
einem Datum; die Zeit davor bleibt, wie sie war. Eine alte Voranmeldung muss
auch nach dem Wechsel noch erklärbar sein — deshalb bekommt der bisherige Satz
ein `gueltig_bis` und der neue beginnt am Folgetag.

Der Sonderfall, an dem die Prüfbedingung der Tabelle zuschlägt: Beginnt der
neue Status am selben Tag wie der alte oder davor, lässt sich der alte nicht
„am Vortag beenden" — `gueltig_bis >= gueltig_ab` wäre verletzt. Dann wird er
ersetzt. Genau das ist der häufigste Fall: Bei der Ersteinrichtung entsteht ein
Satz zum 1. Januar, und die Nutzerin stellt unmittelbar danach fest, dass sie
Kleinunternehmerin ist — ebenfalls zum 1. Januar.

Ein Ersetzen löscht Wissen, deshalb steht der ersetzte Satz im Audit-Log
(§ 147 Abs. 1 Nr. 1 AO, 10 Jahre).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sicherheit as sec

VERFAHREN = ("SOLL", "IST")

# USt-IdNr: Laenderpraefix aus zwei Buchstaben, dann 2–12 alphanumerische
# Zeichen. Bewusst generisch ueber alle EU-Formate — die exakte Laenge je Land
# ist eine Stammdatentabelle, die hier nichts entscheidet. Geprueft wird die
# FORM, nicht die Existenz; letztere kann nur das BZSt bestaetigen.
_UST_ID = re.compile(r"^[A-Z]{2}[0-9A-Z]{2,12}$")
# Steuernummer: Ziffern und die ueblichen Trenner. 10–13 Ziffern je nach
# Bundesland, mit Trennern etwas mehr — die Grenzen sind bewusst weit, weil es
# kein bundeseinheitliches Format gibt und eine zu enge Regel gueltige Nummern
# abwiese.
_STEUERNUMMER = re.compile(r"^[0-9 /.\-]{5,25}$")

# § 19 Abs. 1 S. 4 UStG schliesst den Vorsteuerabzug aus. Diese Kennziffern des
# UStVA-Formulars tragen ihn — sie bleiben bei einem Kleinunternehmer leer,
# auch wenn Vorsteuer gebucht wurde. Die Liste steht hier und nicht in
# `ustva.py`, weil sie eine Eigenschaft der Besteuerungsart ist.
GESPERRTE_VORSTEUER_KENNZIFFERN = ("61", "66", "67")


class MandantFehler(ValueError):
    pass


@dataclass(frozen=True)
class UStStatus:
    kleinunternehmer: bool
    ust_verfahren: str
    gueltig_ab: date
    gueltig_bis: date | None
    grund: str | None


def _zeilen(db: Session, mandant_id: UUID, von: date, bis: date) -> list:
    """Alle Statussätze, die den Zeitraum berühren — chronologisch.

    Eine Stelle für die Frage „welcher Status galt wann". `eur.py` braucht sie
    für das Jahresende samt Wechselerkennung, `ustva.py` für den Meldezeitraum.
    Zwei Abfragen für dieselbe Frage würden auseinanderlaufen.
    """
    return db.execute(
        text(
            """
            SELECT kleinunternehmer, ust_verfahren, gueltig_ab, gueltig_bis, grund
              FROM mandant_ust_status
             WHERE mandant_id = :m
               AND gueltig_ab <= :bis
               AND (gueltig_bis IS NULL OR gueltig_bis >= :von)
             ORDER BY gueltig_ab
            """
        ),
        {"m": mandant_id, "von": von, "bis": bis},
    ).all()


def status(db: Session, mandant_id: UUID, stichtag: date) -> UStStatus | None:
    """Der Status, der an einem bestimmten Tag galt. None, wenn keiner da ist."""
    zeilen = _zeilen(db, mandant_id, stichtag, stichtag)
    if not zeilen:
        return None
    z = zeilen[-1]
    return UStStatus(
        kleinunternehmer=bool(z[0]),
        ust_verfahren=z[1],
        gueltig_ab=z[2],
        gueltig_bis=z[3],
        grund=z[4],
    )


def verlauf(db: Session, mandant_id: UUID) -> list[dict]:
    """Die Historie, neueste zuerst. Für die Anzeige am Mandanten."""
    zeilen = db.execute(
        text(
            """
            SELECT kleinunternehmer, ust_verfahren, gueltig_ab, gueltig_bis, grund
              FROM mandant_ust_status
             WHERE mandant_id = :m
             ORDER BY gueltig_ab DESC, created_at DESC
            """
        ),
        {"m": mandant_id},
    ).all()
    return [
        {
            "kleinunternehmer": bool(z[0]),
            "ust_verfahren": z[1],
            "gueltig_ab": z[2].isoformat(),
            "gueltig_bis": z[3].isoformat() if z[3] else None,
            "grund": z[4],
        }
        for z in zeilen
    ]


def setzen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    kleinunternehmer: bool,
    ust_verfahren: str,
    gueltig_ab: date,
    grund: str,
    ip: str | None = None,
) -> dict:
    """Setzt den Umsatzsteuer-Status ab einem Datum.

    Der Grund ist Pflicht und keine Höflichkeit: Ein Wechsel der
    Besteuerungsart verändert rückwirkend die Zuordnung sämtlicher Erlöse des
    Zeitraums in der Anlage EÜR. Wer das in zwei Jahren nachvollziehen muss,
    braucht mehr als ein Häkchen.
    """
    if ust_verfahren not in VERFAHREN:
        raise MandantFehler(
            f"Unbekanntes Besteuerungsverfahren {ust_verfahren!r}. "
            "Erlaubt sind SOLL (Sollversteuerung) und IST (§ 20 UStG)."
        )
    if len(grund.strip()) < 3:
        raise MandantFehler(
            "Bitte einen Grund angeben. Der Wechsel verändert die Zuordnung der "
            "Erlöse in der Anlage EÜR und muss nachvollziehbar bleiben."
        )
    if gueltig_ab.year < 2000 or gueltig_ab.year > date.today().year + 1:
        raise MandantFehler("Das Datum liegt ausserhalb des plausiblen Bereichs.")

    offen = db.execute(
        text(
            "SELECT id, kleinunternehmer, ust_verfahren, gueltig_ab, grund"
            "  FROM mandant_ust_status"
            " WHERE mandant_id = :m AND gueltig_bis IS NULL"
            " ORDER BY gueltig_ab DESC"
        ),
        {"m": mandant_id},
    ).all()

    ersetzt: list[dict] = []
    for z in offen:
        if z[3] < gueltig_ab:
            # Der bisherige Satz endet am Vortag — die Zeit davor bleibt, wie
            # sie war, und eine alte Voranmeldung bleibt erklärbar.
            db.execute(
                text("UPDATE mandant_ust_status SET gueltig_bis = :bis WHERE id = :i"),
                {"bis": gueltig_ab - timedelta(days=1), "i": z[0]},
            )
        else:
            # Der neue Satz beginnt am selben Tag oder davor: Der alte ist
            # vollständig überholt. CHECK (gueltig_bis >= gueltig_ab) liesse
            # ein Beenden am Vortag ohnehin nicht zu.
            ersetzt.append(
                {
                    "kleinunternehmer": bool(z[1]),
                    "ust_verfahren": z[2],
                    "gueltig_ab": z[3].isoformat(),
                    "grund": z[4],
                }
            )
            db.execute(
                text("DELETE FROM mandant_ust_status WHERE id = :i"), {"i": z[0]}
            )

    neu_id = db.execute(
        text(
            "INSERT INTO mandant_ust_status (mandant_id, ust_verfahren,"
            " kleinunternehmer, gueltig_ab, grund)"
            " VALUES (:m, :v, :k, :ab, :g) RETURNING id"
        ),
        {
            "m": mandant_id,
            "v": ust_verfahren,
            "k": kleinunternehmer,
            "ab": gueltig_ab,
            "g": grund.strip()[:500],
        },
    ).scalar_one()

    # Ein ersetzter Satz ist gelöschtes Wissen. Er gehört ins Protokoll.
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, ip, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, :ip, 'AENDERE_UST_STATUS', 'MANDANT_UST_STATUS',"
            "         :o, CAST(:p AS jsonb))"
        ),
        {
            "m": mandant_id,
            "u": benutzer_id,
            "ip": ip,
            "o": neu_id,
            "p": json.dumps(
                {
                    "neu": {
                        "kleinunternehmer": kleinunternehmer,
                        "ust_verfahren": ust_verfahren,
                        "gueltig_ab": gueltig_ab.isoformat(),
                        "grund": grund.strip()[:500],
                    },
                    "ersetzt": ersetzt,
                },
                ensure_ascii=False,
            ),
        },
    )

    return {
        "gesetzt": True,
        "kleinunternehmer": kleinunternehmer,
        "ust_verfahren": ust_verfahren,
        "gueltig_ab": gueltig_ab.isoformat(),
        "ersetzte_saetze": len(ersetzt),
    }


# ---------------------------------------------------------------------------
# Stammdaten (S0.6)
# ---------------------------------------------------------------------------
# Name und Rechtsform stehen im Klartext, Steuernummer und USt-IdNr application-
# level verschluesselt (SECURITY.md §1, DSGVO Art. 32). Sie werden fuer die
# Anlage EÜR und die Umsatzsteuer-Voranmeldung gebraucht; bis hierher gab es
# keine Route, die sie schreiben konnte — die beiden `_enc`-Spalten aus
# Migration 0001 blieben bei jedem Mandanten leer.


@dataclass(frozen=True)
class Stammdaten:
    name: str
    rechtsform: str | None
    steuernummer: str | None
    ust_id: str | None


def _norm_steuernummer(wert: str | None) -> str | None:
    if wert is None:
        return None
    wert = wert.strip()
    if not wert:
        return None
    if not _STEUERNUMMER.match(wert):
        raise MandantFehler(
            "Die Steuernummer enthält unerwartete Zeichen. Erlaubt sind Ziffern "
            "und die Trenner Leerzeichen, / . und -."
        )
    return wert


def _norm_ust_id(wert: str | None) -> str | None:
    if wert is None:
        return None
    # Leerzeichen raus, Grossschreibung rein: „de 123 456 789" und
    # „DE123456789" sind dieselbe Nummer und sollen gleich abgelegt werden.
    wert = wert.replace(" ", "").upper().strip()
    if not wert:
        return None
    if not _UST_ID.match(wert):
        raise MandantFehler(
            "Die USt-IdNr. hat kein gültiges Format. Erwartet werden ein "
            "Länderkürzel aus zwei Buchstaben und danach die Nummer, z. B. "
            "DE123456789."
        )
    return wert


def stammdaten_lesen(db: Session, mandant_id: UUID) -> Stammdaten | None:
    """Die Stammdaten des Mandanten, Steuernummer und USt-IdNr entschlüsselt.

    Entschlüsselt wird erst hier, für die Anzeige an den Inhaber der Daten —
    in der Datenbank liegen sie als Ciphertext.
    """
    z = db.execute(
        text(
            "SELECT name, rechtsform, steuernummer_enc, ust_id_enc"
            "  FROM mandant WHERE id = :m"
        ),
        {"m": mandant_id},
    ).first()
    if z is None:
        return None
    return Stammdaten(
        name=z[0],
        rechtsform=z[1],
        steuernummer=sec.feld_entschluesseln(z[2]),
        ust_id=sec.feld_entschluesseln(z[3]),
    )


def stammdaten_setzen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    name: str,
    rechtsform: str | None,
    steuernummer: str | None,
    ust_id: str | None,
    ip: str | None = None,
) -> Stammdaten:
    """Ändert Name, Rechtsform, Steuernummer und USt-IdNr des Mandanten.

    Steuernummer und USt-IdNr werden verschlüsselt abgelegt. Das Audit-Log hält
    fest, DASS sie sich geändert haben, aber NICHT ihren Wert: Sie liegen
    verschlüsselt, gerade damit sie nirgends im Klartext stehen — ein
    Klartexteintrag im Protokoll hätte den Schutz wieder aufgehoben.
    """
    name = name.strip()
    if len(name) < 2:
        raise MandantFehler("Bitte einen Namen für den Mandanten angeben.")
    if len(name) > 200:
        raise MandantFehler("Der Name ist zu lang (höchstens 200 Zeichen).")
    rechtsform = (rechtsform or "").strip() or None
    if rechtsform and len(rechtsform) > 100:
        raise MandantFehler("Die Rechtsform ist zu lang (höchstens 100 Zeichen).")
    steuernummer = _norm_steuernummer(steuernummer)
    ust_id = _norm_ust_id(ust_id)

    vorher = db.execute(
        text(
            "SELECT name, rechtsform, steuernummer_enc, ust_id_enc"
            "  FROM mandant WHERE id = :m"
        ),
        {"m": mandant_id},
    ).first()
    if vorher is None:
        raise MandantFehler("Diesen Mandanten gibt es nicht.")

    db.execute(
        text(
            "UPDATE mandant SET name = :n, rechtsform = :r,"
            " steuernummer_enc = :s, ust_id_enc = :u WHERE id = :m"
        ),
        {
            "n": name,
            "r": rechtsform,
            "s": sec.feld_verschluesseln(steuernummer),
            "u": sec.feld_verschluesseln(ust_id),
            "m": mandant_id,
        },
    )

    # Fuer die sensiblen Felder nur der Zustand, nie der Wert.
    def _stand(alt: object, neu: str | None) -> str:
        hatte = alt is not None
        if hatte and neu is not None:
            return "geaendert"
        if hatte and neu is None:
            return "entfernt"
        if not hatte and neu is not None:
            return "gesetzt"
        return "unveraendert"

    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, ip, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, :ip, 'AENDERE_STAMMDATEN', 'MANDANT', :o,"
            "         CAST(:p AS jsonb))"
        ),
        {
            "m": mandant_id,
            "u": benutzer_id,
            "ip": ip,
            "o": mandant_id,
            "p": json.dumps(
                {
                    "name": {"vorher": vorher[0], "nachher": name},
                    "rechtsform": {"vorher": vorher[1], "nachher": rechtsform},
                    "steuernummer": _stand(vorher[2], steuernummer),
                    "ust_id": _stand(vorher[3], ust_id),
                },
                ensure_ascii=False,
            ),
        },
    )

    return Stammdaten(
        name=name, rechtsform=rechtsform, steuernummer=steuernummer, ust_id=ust_id
    )

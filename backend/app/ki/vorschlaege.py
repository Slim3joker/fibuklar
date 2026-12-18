"""KI-Vorschlaege: ablegen, zeigen, freigeben, verwerfen (Tabelle ki_vorschlag).

Der Vorschlag ist eine Absicht, keine Buchung (Migration 0023). Freigeben
heisst: ein Mensch hat ihn gelesen und bucht ihn ueber `buchen.buchen_zeilen`
— dieselbe Stelle wie die Erfassungsmaske und der Bankimport. Es gibt keinen
zweiten Buchungsweg.

Bei der Freigabe wird gegen die Stammdaten des Freigabetags neu gerechnet;
die gespeicherte Vorschau dient nur der Anzeige.

Seit Migration 0042 kann ein Vorschlag seinen Beleg mitbringen (Quelle
`AGENT`, der Beleg-Bot). Die Freigabe nimmt dann Beleg, Beleg- und
Leistungsdatum aus dem Vorschlag — vorher kam der Beleg nur, wenn die
Oberflaeche ihn im Rumpf mitschickte, und sonst entstand eine Buchung ohne
Beleg, die sich nicht mehr verknuepfen laesst.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sicherheit as sec
from app.services import buchen as buch_dienst


class VorschlagFehler(ValueError):
    pass


def anlegen(
    db: Session,
    *,
    mandant_id: UUID,
    datum: date,
    buchungstext: str,
    zeilen: list[dict],
    vorschau: dict,
    vorbehalte: list[str],
    warnungen: list[str],
    ausgeglichen: bool,
    eingabe_text: str | None,
    quelle: str = "MCP",
    beleg_id: UUID | None = None,
    belegdatum: date | None = None,
    leistungsdatum: date | None = None,
    konfidenz: int | None = None,
    begruendung: str | None = None,
    fundstellen: list[dict] | None = None,
    agent_zugang_id: UUID | None = None,
) -> UUID:
    return db.execute(
        text(
            "INSERT INTO ki_vorschlag (mandant_id, quelle, eingabe_text_enc, datum,"
            " buchungstext, zeilen, vorschau, vorbehalte, warnungen, ausgeglichen,"
            " beleg_id, belegdatum, leistungsdatum, konfidenz, begruendung_enc,"
            " fundstellen, agent_zugang_id)"
            " VALUES (:m, :q, :e, :d, :t, CAST(:z AS JSONB), CAST(:v AS JSONB),"
            " CAST(:vb AS JSONB), CAST(:w AS JSONB), :a,"
            " :beleg, :bd, :ld, :konf, :begr, CAST(:fs AS JSONB), :zugang)"
            " RETURNING id"
        ),
        {
            "m": mandant_id,
            "q": quelle,
            # Erst kuerzen, dann verschluesseln — die 2000 Zeichen sind die
            # Grenze fuer den Satz des Nutzers, nicht fuer den Schluesseltext.
            # Sein Inhalt ist unbestimmt und damit im Zweifel personenbezogen
            # (Art. 32 DSGVO, Migration 0026).
            "e": sec.feld_verschluesseln((eingabe_text or "")[:2000] or None),
            "d": datum,
            # 500 wie an der Buchungsschnittstelle (`api/buchen.BuchungEingabe`).
            # Bis zum Agent-Zugang stand hier 200: Ein laengerer Text wurde beim
            # Ablegen still gekappt und so gebucht.
            "t": buchungstext[:500],
            "z": json.dumps(zeilen, ensure_ascii=False),
            "v": json.dumps(vorschau, ensure_ascii=False),
            "vb": json.dumps(vorbehalte, ensure_ascii=False),
            "w": json.dumps(warnungen, ensure_ascii=False),
            "a": ausgeglichen,
            "beleg": beleg_id,
            "bd": belegdatum,
            "ld": leistungsdatum,
            "konf": konfidenz,
            # Wie eingabe_text: freier Text eines Modells, im Zweifel
            # personenbezogen (Migration 0042, SECURITY.md § 1).
            "begr": sec.feld_verschluesseln((begruendung or "")[:2000] or None),
            "fs": json.dumps(fundstellen or [], ensure_ascii=False),
            "zugang": agent_zugang_id,
        },
    ).scalar_one()


# Die Bezeichnung des Agent-Zugangs als Unterabfrage, nicht als JOIN: `_sperren`
# liest mit FOR UPDATE, und das geht nicht auf die nullbare Seite eines
# aeusseren Joins.
_SPALTEN = (
    "id, quelle, eingabe_text_enc, datum, buchungstext, zeilen, vorschau, vorbehalte,"
    " warnungen, ausgeglichen, status, buchung_id, verworfen_grund, entschieden_am,"
    " created_at, beleg_id, belegdatum, leistungsdatum, konfidenz, begruendung_enc,"
    " fundstellen, agent_zugang_id,"
    " (SELECT a.bezeichnung FROM agent_zugang a"
    "   WHERE a.id = ki_vorschlag.agent_zugang_id) AS agent_bezeichnung"
)


def _eintrag(z) -> dict:
    return {
        "id": str(z.id),
        "quelle": z.quelle,
        "eingabe_text": sec.feld_entschluesseln(z.eingabe_text_enc),
        "datum": z.datum.isoformat(),
        "buchungstext": z.buchungstext,
        "zeilen": z.zeilen,
        "vorschau": z.vorschau,
        "vorbehalte": z.vorbehalte,
        "warnungen": z.warnungen,
        "ausgeglichen": z.ausgeglichen,
        "status": z.status,
        "buchung_id": str(z.buchung_id) if z.buchung_id else None,
        "verworfen_grund": z.verworfen_grund,
        "entschieden_am": z.entschieden_am.isoformat() if z.entschieden_am else None,
        "erstellt_am": z.created_at.isoformat(),
        # Ab hier Migration 0042 — bei Vorschlaegen ueber MCP leer.
        "beleg_id": str(z.beleg_id) if z.beleg_id else None,
        "belegdatum": z.belegdatum.isoformat() if z.belegdatum else None,
        "leistungsdatum": z.leistungsdatum.isoformat() if z.leistungsdatum else None,
        "konfidenz": z.konfidenz,
        "begruendung": sec.feld_entschluesseln(z.begruendung_enc),
        "fundstellen": list(z.fundstellen or []),
        "agent_bezeichnung": z.agent_bezeichnung,
    }


def liste(db: Session, mandant_id: UUID, status: str = "OFFEN", grenze: int = 200) -> list[dict]:
    zeilen = db.execute(
        text(
            f"SELECT {_SPALTEN} FROM ki_vorschlag"
            " WHERE mandant_id = :m AND status = :s"
            " ORDER BY created_at DESC LIMIT :g"
        ),
        {"m": mandant_id, "s": status, "g": grenze},
    ).all()
    return [_eintrag(z) for z in zeilen]


def einzeln(db: Session, mandant_id: UUID, vorschlag_id: UUID) -> dict:
    z = db.execute(
        text(f"SELECT {_SPALTEN} FROM ki_vorschlag WHERE id = :id AND mandant_id = :m"),
        {"id": vorschlag_id, "m": mandant_id},
    ).first()
    if not z:
        raise VorschlagFehler("Diesen Vorschlag gibt es nicht.")
    return _eintrag(z)


def _sperren(db: Session, mandant_id: UUID, vorschlag_id: UUID):
    """Holt den Vorschlag mit Zeilensperre — zwei gleichzeitige Freigaben
    duerfen nicht zwei Buchungen erzeugen."""
    z = db.execute(
        text(
            f"SELECT {_SPALTEN} FROM ki_vorschlag"
            " WHERE id = :id AND mandant_id = :m FOR UPDATE"
        ),
        {"id": vorschlag_id, "m": mandant_id},
    ).first()
    if not z:
        raise VorschlagFehler("Diesen Vorschlag gibt es nicht.")
    if z.status != "OFFEN":
        raise VorschlagFehler(
            "Dieser Vorschlag ist schon entschieden "
            f"({'gebucht' if z.status == 'GEBUCHT' else 'verworfen'})."
        )
    return z


def offen_zum_beleg(db: Session, mandant_id: UUID, beleg_id: UUID) -> UUID | None:
    """Der offene Vorschlag zu diesem Beleg, falls es einen gibt — hoechstens
    einer (Teilindex aus 0042)."""
    return db.execute(
        text(
            "SELECT id FROM ki_vorschlag WHERE mandant_id = :m AND beleg_id = :b"
            " AND status = 'OFFEN'"
        ),
        {"m": mandant_id, "b": beleg_id},
    ).scalar()


def _beleg_aktiv_gebucht(db: Session, beleg_id: UUID) -> int | None:
    """Belegnummer einer nicht stornierten Buchung zu diesem Beleg, sonst None."""
    return db.execute(
        text(
            "SELECT bu.beleg_nr FROM buchung bu JOIN buchung_status s ON s.id = bu.id"
            " WHERE bu.beleg_id = :b AND NOT s.storniert"
            " ORDER BY bu.created_at LIMIT 1"
        ),
        {"b": beleg_id},
    ).scalar()


def freigeben(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    vorschlag_id: UUID,
    beleg_id: UUID | None = None,
    ip: str | None = None,
) -> buch_dienst.Buchungsergebnis:
    """Bucht den Vorschlag — durch einen Menschen, ueber den einen Buchungsweg.

    Bringt der Vorschlag seinen Beleg mit (Migration 0042), wird mit diesem
    Beleg und mit Beleg- und Leistungsdatum aus dem Vorschlag gebucht. Ein
    abweichender Beleg im Rumpf wird abgewiesen statt still bevorzugt: Der
    Satz wurde zu genau diesem Beleg vorgeschlagen.

    Haengt am mitgebrachten Beleg inzwischen schon eine nicht stornierte
    Buchung, wird nicht gebucht. Wahrscheinlich hat ein Mensch denselben
    Beleg in der Zwischenzeit von Hand gebucht — eine zweite Buchung liesse
    sich nur per Storno zurueckholen (Befund Block A: kein UNIQUE auf
    `buchung.beleg_id`). Eine Teilzahlung zum selben Beleg bleibt ueber die
    Erfassungsmaske moeglich.
    """
    z = _sperren(db, mandant_id, vorschlag_id)
    if z.beleg_id is not None:
        if beleg_id is not None and beleg_id != z.beleg_id:
            raise VorschlagFehler(
                "Dieser Vorschlag gehört zu einem anderen Beleg. Er wird mit "
                "seinem eigenen Beleg gebucht oder verworfen."
            )
        beleg_id = z.beleg_id
        schon = _beleg_aktiv_gebucht(db, beleg_id)
        if schon is not None:
            raise VorschlagFehler(
                f"Zu diesem Beleg gibt es schon eine Buchung (Nr. {schon}). Ein "
                "zweites Mal buchen ließe sich nur per Storno zurückholen — bitte "
                "den Vorschlag verwerfen oder eine Teilzahlung in der "
                "Erfassungsmaske buchen."
            )
    eingaben = [
        buch_dienst.ZeileEingabe(
            konto_nr=str(e["konto"]),
            soll_haben=str(e["soll_haben"]),
            betrag=Decimal(str(e["betrag"])),
            steuerschluessel=e.get("steuerschluessel") or None,
        )
        for e in z.zeilen
    ]
    try:
        ergebnis = buch_dienst.buchen_zeilen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            zeilen=eingaben,
            datum=z.datum,
            buchungstext=z.buchungstext,
            belegdatum=z.belegdatum,
            leistungsdatum=z.leistungsdatum,
            beleg_id=beleg_id,
            ip=ip,
        )
    except buch_dienst.BuchungsFehler as fehler:
        raise VorschlagFehler(str(fehler)) from fehler
    db.execute(
        text(
            "UPDATE ki_vorschlag SET status = 'GEBUCHT', buchung_id = :b,"
            " entschieden_am = now(), entschieden_von = :von WHERE id = :id"
        ),
        {"b": ergebnis.buchung_id, "von": benutzer_id, "id": vorschlag_id},
    )
    return ergebnis


def verwerfen(
    db: Session, *, mandant_id: UUID, benutzer_id: UUID, vorschlag_id: UUID, grund: str
) -> None:
    if not grund.strip():
        raise VorschlagFehler("Bitte einen Grund angeben — er hilft, das Modell zu verbessern.")
    _sperren(db, mandant_id, vorschlag_id)
    db.execute(
        text(
            "UPDATE ki_vorschlag SET status = 'VERWORFEN', verworfen_grund = :g,"
            " entschieden_am = now(), entschieden_von = :von WHERE id = :id"
        ),
        {"g": grund.strip()[:500], "von": benutzer_id, "id": vorschlag_id},
    )

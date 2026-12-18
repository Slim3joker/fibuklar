"""Belege von einem Agenten annehmen — mit Herkunft und Protokoll (Migration 0041).

Der Weg ist derselbe wie im Belegeingang der Oberflaeche
(`beleg_vorschlag.ablegen_und_lesen`): Datei pruefen, ueber den Hash
entdoppeln, ins Archiv, einmal lesen. Hinzu kommen drei Dinge, die ein Mensch
am Bildschirm nicht braucht, ein Bot aber schon:

1. **Herkunft.** Woher der Beleg kam (Gmail, Scan, Telegram, Umzug aus dem
   Altweg), seine Kennung dort und die Paperless-ID — eine Zeile je Weg in
   `beleg_herkunft`. Dieselbe PDF als Mail-Anhang und als Scan ist EIN Beleg
   mit ZWEI Herkunftszeilen.

2. **Eine Antwort, die wiederholbar ist.** Ein Transport-Job wird
   unterbrochen und schickt dieselbe Datei noch einmal. Das darf nichts
   doppelt anlegen und muss dieselbe `beleg_id` liefern. Der Schluessel ist
   `beleg.datei_hash` — nicht die Mail-ID, die im Altweg fuer dieselbe PDF
   zweimal verschieden war (Befund Block A, 5.3).

3. **Ein Protokolleintrag je Einlieferung.** Ein Upload ueber die Oberflaeche
   schreibt keinen; der Mensch ist ja angemeldet und sieht, was er tut. Beim
   Bot sieht es niemand. `AGENT_BELEG_ANGELEGT` bzw. `AGENT_BELEG_VORHANDEN`,
   ohne Betraege und ohne Namen (SECURITY.md § 4) — auch der Dateiname
   bleibt draussen, er traegt oft beides.

Warum `verworfen` in der Antwort steht: Wer einen aussortierten Beleg erneut
schickt, bekommt die vorhandene ID zurueck — und der Beleg bleibt
aussortiert. Ohne das Feld verschwaende die Dublette still; mit ihm kann der
Bot es melden.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import beleg_vorschlag
from app.services.agent_zugang import AgentZugang

QUELLEN = ("GMAIL", "SCAN", "TELEGRAM", "MIGRATION")


class HerkunftKonflikt(ValueError):
    """Die Angaben zur Herkunft widersprechen dem, was schon abgelegt ist."""


@dataclass(frozen=True)
class Einlieferung:
    beleg_id: UUID
    datei_hash: str
    bereits_vorhanden: bool
    herkunft_neu: bool
    verworfen: bool
    gebucht: bool
    lesart_status: str | None


def _erfassungsart(quelle: str) -> str:
    """`beleg.erfassungsart` zur Quelle.

    Bewusst grob, wie im Bauplan: EMAIL fuer Gmail, sonst UPLOAD. Ob ein
    Paperless-Scan `SCAN` heissen soll, entscheidet Hakan — die Spalte ist
    nach dem Anlegen nicht mehr zu aendern (`beleg` ist unveraenderbar), also
    lieber die vorsichtige Angabe. Die genaue Quelle steht ohnehin in
    `beleg_herkunft.quelle`.
    """
    return "EMAIL" if quelle == "GMAIL" else "UPLOAD"


def stand(db: Session, mandant_id: UUID, beleg_id: UUID) -> dict | None:
    """Was ein Agent ueber einen Beleg wissen darf — oder None, wenn er nicht
    zu diesem Mandanten gehoert.

    `gebucht` heisst hier: Eine NICHT stornierte Buchung haengt daran
    (View `buchung_status`). Eine Stornobuchung traegt keinen Beleg
    (`storno.py`), ein stornierter Beleg ist also wieder offen.
    """
    z = db.execute(
        text(
            """
            SELECT b.id, b.datei_hash, b.typ, b.zeitstempel_gesehen,
                   EXISTS (SELECT 1 FROM beleg_verworfen v WHERE v.beleg_id = b.id)
                       AS verworfen,
                   EXISTS (SELECT 1 FROM buchung bu
                             JOIN buchung_status s ON s.id = bu.id
                            WHERE bu.beleg_id = b.id AND NOT s.storniert)
                       AS gebucht,
                   (SELECT x.status FROM beleg_extraktion x
                     WHERE x.beleg_id = b.id ORDER BY x.lauf_nr DESC LIMIT 1)
                       AS lesart_status
              FROM beleg b
             WHERE b.id = :b AND b.mandant_id = :m
            """
        ),
        {"b": beleg_id, "m": mandant_id},
    ).first()
    if z is None:
        return None
    herkunft = db.execute(
        text(
            "SELECT quelle, quelle_ref, paperless_id, empfangen_am, created_at"
            "  FROM beleg_herkunft WHERE beleg_id = :b AND mandant_id = :m"
            " ORDER BY created_at, id"
        ),
        {"b": beleg_id, "m": mandant_id},
    ).all()
    return {
        "beleg_id": str(z.id),
        "datei_hash": z.datei_hash,
        "typ": z.typ,
        "erfasst_am": z.zeitstempel_gesehen.isoformat(),
        "verworfen": z.verworfen,
        "gebucht": z.gebucht,
        "lesart_status": z.lesart_status,
        "herkunft": [
            {
                "quelle": h.quelle,
                "quelle_ref": h.quelle_ref,
                "paperless_id": h.paperless_id,
                "empfangen_am": h.empfangen_am.isoformat() if h.empfangen_am else None,
                "erfasst_am": h.created_at.isoformat(),
            }
            for h in herkunft
        ],
    }


def einliefern(
    db: Session,
    *,
    zugang: AgentZugang,
    inhalt: bytes,
    dateiname: str,
    quelle: str,
    quelle_ref: str,
    paperless_id: int | None = None,
    empfangen_am: datetime | None = None,
) -> Einlieferung:
    """Nimmt einen Beleg von einem Agenten an. Wiederholbar.

    Schreibt nichts fest — das tut die Transaktionsklammer der Anfrage
    (`db.hole_db`). Faellt etwas, faellt alles: Beleg, Lesart, Herkunft und
    Protokoll gehoeren zusammen.
    """
    if quelle not in QUELLEN:
        raise HerkunftKonflikt(f"Unbekannte Quelle {quelle!r}.")
    mandant_id = zugang.mandant_id
    datei_hash = hashlib.sha256(inhalt).hexdigest()

    # Eine Paperless-ID gehoert zu genau einem Beleg. Kommt sie mit einer
    # ANDEREN Datei wieder, wurde das Dokument in Paperless veraendert
    # (gedreht, bearbeitet — dort entsteht eine neue Fassung, Befund A 4.3)
    # oder es kam die Archiv-PDF statt des Originals. Beides waere als neuer
    # Beleg eine stille Dublette. Ohne diese Pruefung legte `einliefern` den
    # zweiten Beleg an, und die Herkunftszeile fiele am Teilindex
    # `ux_beleg_herkunft_paperless` stillschweigend weg.
    if paperless_id is not None:
        bisher = db.execute(
            text(
                "SELECT b.id, b.datei_hash FROM beleg_herkunft h"
                "  JOIN beleg b ON b.id = h.beleg_id"
                " WHERE h.mandant_id = :m AND h.paperless_id = :p"
            ),
            {"m": mandant_id, "p": paperless_id},
        ).first()
        if bisher is not None and bisher.datei_hash != datei_hash:
            raise HerkunftKonflikt(
                f"Das Paperless-Dokument {paperless_id} ist schon mit einer anderen "
                f"Datei als Beleg {bisher.id} abgelegt. Vermutlich wurde es in "
                "Paperless bearbeitet oder es kam die Archivfassung statt des "
                "Originals (?original=true). Nichts angelegt — bitte von Hand klären."
            )

    info = beleg_vorschlag.ablegen_und_lesen(
        db,
        mandant_id=mandant_id,
        benutzer_id=zugang.angelegt_von,
        inhalt=inhalt,
        dateiname=dateiname,
        erfassungsart=_erfassungsart(quelle),
    )

    # Ohne Konfliktziel: Beide Eindeutigkeiten — (beleg_id, quelle,
    # quelle_ref) und die Paperless-ID je Mandant — sind „schon bekannt",
    # nicht „Fehler". Der zweite Fall mit anderer Datei ist oben abgewiesen.
    herkunft_neu = (
        db.execute(
            text(
                "INSERT INTO beleg_herkunft (mandant_id, beleg_id, quelle, quelle_ref,"
                " paperless_id, empfangen_am, agent_zugang_id)"
                " VALUES (:m, :b, :q, :r, :p, :e, :z)"
                " ON CONFLICT DO NOTHING RETURNING id"
            ),
            {
                "m": mandant_id,
                "b": info.id,
                "q": quelle,
                "r": quelle_ref,
                "p": paperless_id,
                "e": empfangen_am,
                "z": zugang.id,
            },
        ).scalar()
        is not None
    )

    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, NULL, :a, 'BELEG', :b, CAST(:p AS JSONB))"
        ),
        {
            "m": mandant_id,
            "a": "AGENT_BELEG_VORHANDEN" if info.bereits_vorhanden else "AGENT_BELEG_ANGELEGT",
            "b": info.id,
            "p": json.dumps(
                {
                    "agent_zugang_id": str(zugang.id),
                    "quelle": quelle,
                    "quelle_ref": quelle_ref,
                    "paperless_id": paperless_id,
                    "datei_hash": datei_hash,
                    "herkunft_neu": herkunft_neu,
                },
                ensure_ascii=False,
            ),
        },
    )

    s = stand(db, mandant_id, info.id)
    assert s is not None  # eben angelegt oder gefunden, im selben Mandanten
    return Einlieferung(
        beleg_id=info.id,
        datei_hash=datei_hash,
        bereits_vorhanden=info.bereits_vorhanden,
        herkunft_neu=herkunft_neu,
        verworfen=s["verworfen"],
        gebucht=s["gebucht"],
        lesart_status=s["lesart_status"],
    )


def suchen(
    db: Session,
    mandant_id: UUID,
    *,
    datei_hash: str | None = None,
    quelle: str | None = None,
    quelle_ref: str | None = None,
    paperless_id: int | None = None,
) -> list[dict]:
    """Belege dieses Mandanten zu GENAU einem Merkmal.

    Eine Liste, weil eine Mail-Kennung zu mehreren Belegen gehoeren kann:
    Rechnung und Quittung derselben Zahlung kommen oft in einer Mail
    (Befund in `beleg_vorschlag`, „Der Doppelvorgang").
    """
    if datei_hash is not None:
        ids = db.execute(
            text("SELECT id FROM beleg WHERE mandant_id = :m AND datei_hash = :h"),
            {"m": mandant_id, "h": datei_hash.lower()},
        ).scalars().all()
    elif quelle is not None and quelle_ref is not None:
        ids = db.execute(
            text(
                "SELECT DISTINCT beleg_id FROM beleg_herkunft"
                " WHERE mandant_id = :m AND quelle = :q AND quelle_ref = :r"
            ),
            {"m": mandant_id, "q": quelle, "r": quelle_ref},
        ).scalars().all()
    elif paperless_id is not None:
        ids = db.execute(
            text(
                "SELECT beleg_id FROM beleg_herkunft"
                " WHERE mandant_id = :m AND paperless_id = :p"
            ),
            {"m": mandant_id, "p": paperless_id},
        ).scalars().all()
    else:
        raise ValueError("Kein Suchmerkmal angegeben.")
    treffer = [stand(db, mandant_id, i) for i in ids]
    return sorted(
        (t for t in treffer if t is not None), key=lambda t: t["erfasst_am"]
    )

"""Agent-Zugang: ein Token je Bot, gebunden an einen Mandanten (Migration 0041).

Der Anlass: Belege sollen ohne Handarbeit hereinkommen (Gmail und Scan ueber
Paperless, Plan Block C/D). Die Anmeldung von fibuklar ist fuer Menschen
gebaut — Passwort, Pflicht-2FA, Sitzungscookie mit CSRF. Ein Transport-Job
hat nichts davon. Er bekommt ein Token.

WAS EIN TOKEN DARF

Die Rechte sind eine abschliessende Liste (`RECHTE`, gespiegelt im CHECK der
Tabelle): Belege einliefern, Buchungsvorschlaege ablegen und — seit 0044,
AGENT-02 — lesen, buchen und stornieren. Die drei neuen Rechte bekommt ein
Zugang nur, wenn sie beim Ausstellen ausdruecklich genannt werden; der
Beleg-Transport (Paperless-Bruecke) hat sie nicht. Freigeben, verwerfen,
loeschen und Abschluss gibt es als Recht weiterhin nicht, und der Router
`api/agent.py` hat dafuer keine Route.

Ein Storno ueber die Oberflaeche verlangt nach 15 Minuten das Passwort
(Befund Block A). Ein Zugang mit STORNIEREN braucht das nicht — er IST die
Bestaetigung, ausgestellt an der Maschine, auf der fibuklar laeuft. Deshalb
gehoert sein Token nie auf einen fremden Rechner, und jede Buchung und jedes
Storno des Agenten steht mit seiner Kennung im audit_log.

WAS GESPEICHERT WIRD

Nur der SHA-256 des Tokens (`sicherheit.agenttoken_erzeugen`), wie beim
Sitzungstoken. Der Rohtoken erscheint genau einmal: als Rueckgabe von
`anlegen`, die der Wartungsbefehl `app/wartung/agent_zugang.py` auf stdout
gibt — und die auf dem Server direkt in eine Datei umgeleitet wird.

MANDANTENBINDUNG

Der Mandant kommt vom ausstellenden Benutzer und steht danach fest (Trigger
aus 0041). Jede Abfrage des Agent-Routers nimmt `zugang.mandant_id`; die
Anfrage selbst hat kein Mandantenfeld. Eine Row-Level-Security gibt es in
fibuklar nicht — die Trennung sichern dieser Code und seine Tests
(`tests/test_api_agent.py`).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sicherheit as sec
from app.core.db import engine

RECHTE = (
    "BELEG_ANLEGEN",
    "VORSCHLAG_SCHREIBEN",
    # Seit 0044 (AGENT-02): nur auf ausdrueckliche Nennung beim Ausstellen.
    "LESEN",
    "BUCHEN",
    "STORNIEREN",
)

# Laufzeit in Tagen. 90 als Vorgabe (Bauplan Block C); mehr als ein Jahr
# nicht: Ein Token, das nie ablaeuft, wird auch nie erneuert, und dann weiss
# in zwei Jahren niemand mehr, wo ueberall es steht.
TAGE_VORGABE = 90
TAGE_HOECHSTENS = 365


class AgentZugangFehler(ValueError):
    """Eine Meldung fuer den Menschen am Wartungsbefehl."""


@dataclass(frozen=True)
class AgentZugang:
    id: UUID
    mandant_id: UUID
    angelegt_von: UUID
    bezeichnung: str
    rechte: tuple[str, ...]
    laeuft_ab_am: datetime


def _rechte_pruefen(rechte: list[str] | tuple[str, ...]) -> list[str]:
    bereinigt: list[str] = []
    for r in rechte:
        r = r.strip().upper()
        if not r:
            continue
        if r not in RECHTE:
            raise AgentZugangFehler(
                f"Unbekanntes Recht {r!r}. Erlaubt sind: {', '.join(RECHTE)}."
            )
        if r not in bereinigt:
            bereinigt.append(r)
    if not bereinigt:
        raise AgentZugangFehler(
            f"Mindestens ein Recht angeben: {', '.join(RECHTE)}."
        )
    return bereinigt


def anlegen(
    db: Session,
    *,
    benutzer_email: str,
    bezeichnung: str,
    rechte: list[str] | tuple[str, ...],
    tage: int = TAGE_VORGABE,
) -> tuple[UUID, str]:
    """Stellt einen Zugang aus. Gibt (id, rohtoken) zurueck.

    Der Rohtoken steht danach nirgends mehr — wer ihn verliert, widerruft
    den Zugang und legt einen neuen an.
    """
    bezeichnung = (bezeichnung or "").strip()
    if not bezeichnung:
        raise AgentZugangFehler(
            "Bitte eine Bezeichnung angeben, etwa „Beleg-Bot“ — sie steht in der "
            "Liste und an jedem Vorschlag des Bots."
        )
    if not isinstance(tage, int) or not 1 <= tage <= TAGE_HOECHSTENS:
        raise AgentZugangFehler(
            f"Die Laufzeit muss zwischen 1 und {TAGE_HOECHSTENS} Tagen liegen."
        )
    rechte_liste = _rechte_pruefen(rechte)

    benutzer = db.execute(
        text(
            "SELECT id, mandant_id, aktiv FROM benutzer"
            " WHERE lower(email) = lower(:e)"
        ),
        {"e": (benutzer_email or "").strip()},
    ).first()
    return _ausstellen(db, benutzer, bezeichnung, rechte_liste, tage)


def anlegen_fuer_benutzer(
    db: Session,
    *,
    benutzer_id: UUID,
    bezeichnung: str,
    rechte: list[str] | tuple[str, ...],
    tage: int = TAGE_VORGABE,
) -> tuple[UUID, str, datetime]:
    """Wie `anlegen`, aber fuer den angemeldeten Benutzer der Oberflaeche
    (AGENT-ZUGANG-UI-01). Die Bestaetigung mit Passwort und Code verlangt der
    Endpunkt, nicht dieser Dienst. Gibt (id, rohtoken, laeuft_ab_am)."""
    bezeichnung = (bezeichnung or "").strip()
    if not bezeichnung:
        raise AgentZugangFehler(
            "Bitte eine Bezeichnung angeben, etwa „Beleg-Bot“ — sie steht in der "
            "Liste und an jedem Vorschlag des Bots."
        )
    if not isinstance(tage, int) or not 1 <= tage <= TAGE_HOECHSTENS:
        raise AgentZugangFehler(
            f"Die Laufzeit muss zwischen 1 und {TAGE_HOECHSTENS} Tagen liegen."
        )
    rechte_liste = _rechte_pruefen(rechte)
    benutzer = db.execute(
        text("SELECT id, mandant_id, aktiv FROM benutzer WHERE id = :id"),
        {"id": benutzer_id},
    ).first()
    zugang_id, roh = _ausstellen(db, benutzer, bezeichnung, rechte_liste, tage)
    ablauf = db.execute(
        text("SELECT laeuft_ab_am FROM agent_zugang WHERE id = :id"), {"id": zugang_id}
    ).scalar_one()
    return zugang_id, roh, ablauf


def _ausstellen(
    db: Session, benutzer, bezeichnung: str, rechte_liste: list[str], tage: int
) -> tuple[UUID, str]:
    if benutzer is None or not benutzer.aktiv:
        raise AgentZugangFehler("Diesen Benutzer gibt es nicht oder er ist gesperrt.")
    if benutzer.mandant_id is None:
        raise AgentZugangFehler(
            "Dieser Benutzer hat noch keinen Mandanten. Ein Agent-Zugang gehoert "
            "zu genau einem Mandanten — erst den Mandanten anlegen."
        )

    roh, token_hash = sec.agenttoken_erzeugen()
    zeile = db.execute(
        text(
            "INSERT INTO agent_zugang (mandant_id, angelegt_von, bezeichnung,"
            " token_hash, rechte, laeuft_ab_am)"
            " VALUES (:m, :b, :bez, :h, CAST(:r AS text[]),"
            " now() + make_interval(days => :t))"
            " RETURNING id, laeuft_ab_am"
        ),
        {
            "m": benutzer.mandant_id,
            "b": benutzer.id,
            "bez": bezeichnung[:200],
            "h": token_hash,
            "r": rechte_liste,
            "t": tage,
        },
    ).one()
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, 'AGENT_ZUGANG_ANGELEGT', 'AGENT_ZUGANG', :o,"
            " CAST(:p AS JSONB))"
        ),
        {
            "m": benutzer.mandant_id,
            "u": benutzer.id,
            "o": zeile.id,
            # Weder Token noch Hash ins Protokoll: Der Hash ist der Schluessel,
            # unter dem die Anwendung den Zugang findet.
            "p": json.dumps(
                {"rechte": rechte_liste, "laeuft_ab_am": zeile.laeuft_ab_am.isoformat()}
            ),
        },
    )
    return zeile.id, roh


def aufloesen(db: Session, rohtoken: str | None) -> AgentZugang | None:
    """Der Zugang zu einem Token — oder None, wenn es keinen gueltigen gibt.

    Gueltig heisst: bekannt, nicht widerrufen, nicht abgelaufen, und der
    ausstellende Benutzer ist nicht gesperrt. Ein gesperrter Mensch soll
    nicht ueber seinen Bot weiterarbeiten.

    `zuletzt_benutzt_am` wird in einer EIGENEN kurzen Transaktion
    fortgeschrieben, nicht in der der Anfrage: Sonst hielte jede Anfrage die
    Zeile des Zugangs bis zu ihrem Ende gesperrt — samt Texterkennung, die
    Sekunden dauern kann —, und zwei Anfragen desselben Bots liefen nur noch
    nacheinander. Dieselbe Abwaegung wie bei `auth.sitzung_aufloesen` fuer
    das Beenden abgelaufener Sitzungen.
    """
    if not rohtoken or not rohtoken.startswith(sec.AGENTTOKEN_PRAEFIX):
        return None
    if len(rohtoken) > 200:
        return None
    zeile = db.execute(
        text(
            "SELECT z.id, z.mandant_id, z.angelegt_von, z.bezeichnung, z.rechte,"
            "       z.laeuft_ab_am"
            "  FROM agent_zugang z JOIN benutzer b ON b.id = z.angelegt_von"
            " WHERE z.token_hash = :h AND z.widerrufen_am IS NULL"
            "   AND z.laeuft_ab_am > now() AND b.aktiv"
        ),
        {"h": sec.token_hashen(rohtoken)},
    ).first()
    if zeile is None:
        return None

    with engine().begin() as verbindung:
        verbindung.execute(
            text(
                "UPDATE agent_zugang SET zuletzt_benutzt_am = now()"
                " WHERE id = :id AND widerrufen_am IS NULL"
            ),
            {"id": zeile.id},
        )
    return AgentZugang(
        id=zeile.id,
        mandant_id=zeile.mandant_id,
        angelegt_von=zeile.angelegt_von,
        bezeichnung=zeile.bezeichnung,
        rechte=tuple(zeile.rechte),
        laeuft_ab_am=zeile.laeuft_ab_am,
    )


def widerrufen(
    db: Session,
    zugang_id: UUID,
    grund: str,
    *,
    mandant_id: UUID | None = None,
    user_id: UUID | None = None,
) -> None:
    """Widerruft einen Zugang. Endgueltig — der Trigger aus 0041 laesst keinen
    Weg zurueck. Fuer denselben Bot danach einen neuen Zugang anlegen.

    Mit `mandant_id` (die Oberflaeche, AGENT-ZUGANG-UI-01) nur Zugaenge dieses
    Mandanten; ein fremder gilt als „gibt es nicht“, damit sich fremde
    Kennungen nicht ertasten lassen. Ohne `mandant_id` ist es der
    Wartungsbefehl an der Maschine."""
    grund = (grund or "").strip()
    if not grund:
        raise AgentZugangFehler(
            "Bitte einen Grund angeben, etwa „Token verloren“ oder „Bot "
            "abgeschaltet“ — ohne ihn ist der Widerruf spaeter nicht erklaerbar."
        )
    zeile = db.execute(
        text(
            "UPDATE agent_zugang SET widerrufen_am = now(), widerrufen_grund = :g"
            " WHERE id = :id AND widerrufen_am IS NULL"
            "   AND (CAST(:m AS uuid) IS NULL OR mandant_id = CAST(:m AS uuid))"
            " RETURNING mandant_id"
        ),
        {"id": zugang_id, "g": grund[:500], "m": mandant_id},
    ).first()
    if zeile is None:
        vorhanden = db.execute(
            text(
                "SELECT 1 FROM agent_zugang WHERE id = :id"
                "   AND (CAST(:m AS uuid) IS NULL OR mandant_id = CAST(:m AS uuid))"
            ),
            {"id": zugang_id, "m": mandant_id},
        ).first()
        raise AgentZugangFehler(
            "Dieser Zugang ist schon widerrufen."
            if vorhanden
            else "Diesen Zugang gibt es nicht."
        )
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, 'AGENT_ZUGANG_WIDERRUFEN', 'AGENT_ZUGANG', :o,"
            " CAST(:p AS JSONB))"
        ),
        {
            "m": zeile.mandant_id,
            "u": user_id,
            "o": zugang_id,
            "p": json.dumps({"grund": grund[:500]}, ensure_ascii=False),
        },
    )


def liste(db: Session, mandant_id: UUID | None = None) -> list[dict]:
    """Alle Zugaenge mit ihrem Stand — ohne Token und ohne Hash. Mit
    `mandant_id` nur die dieses Mandanten (Oberflaeche)."""
    zeilen = db.execute(
        text(
            "SELECT z.id, z.mandant_id, m.name AS mandant, z.bezeichnung, z.rechte,"
            "       z.erstellt_am, z.laeuft_ab_am, z.zuletzt_benutzt_am,"
            "       z.widerrufen_am, z.widerrufen_grund,"
            "       CASE WHEN z.widerrufen_am IS NOT NULL THEN 'WIDERRUFEN'"
            "            WHEN z.laeuft_ab_am <= now() THEN 'ABGELAUFEN'"
            "            ELSE 'AKTIV' END AS stand"
            "  FROM agent_zugang z JOIN mandant m ON m.id = z.mandant_id"
            " WHERE CAST(:m AS uuid) IS NULL OR z.mandant_id = CAST(:m AS uuid)"
            " ORDER BY z.erstellt_am"
        ),
        {"m": mandant_id},
    ).all()
    return [
        {
            "id": str(z.id),
            "mandant_id": str(z.mandant_id),
            "mandant": z.mandant,
            "bezeichnung": z.bezeichnung,
            "rechte": list(z.rechte),
            "erstellt_am": z.erstellt_am.isoformat(),
            "laeuft_ab_am": z.laeuft_ab_am.isoformat(),
            "zuletzt_benutzt_am": (
                z.zuletzt_benutzt_am.isoformat() if z.zuletzt_benutzt_am else None
            ),
            "widerrufen_am": z.widerrufen_am.isoformat() if z.widerrufen_am else None,
            "widerrufen_grund": z.widerrufen_grund,
            "stand": z.stand,
        }
        for z in zeilen
    ]

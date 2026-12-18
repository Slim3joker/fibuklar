"""Agent-Zugaenge in der Oberflaeche verwalten (AGENT-ZUGANG-UI-01).

Bis 16.12.2026 gab es dafuer nur den Wartungsbefehl
`app/wartung/agent_zugang.py` an der Maschine. Der Inhaber wollte Zugaenge
selbst in der App anlegen und sperren.

Was hier gilt:
- Alles bezieht sich auf den Mandanten des angemeldeten Benutzers. Ein
  fremder Zugang ist fuer diese Routen nicht vorhanden.
- Anlegen verlangt Passwort UND aktuellen 2FA-Code, jedes Mal. Ein Zugang
  bucht nach dem Ausstellen ohne den Menschen weiter.
- Der Schluessel steht genau einmal in der Antwort auf das Anlegen. In der
  Datenbank steht nur sein Hash.
- Der Pfad beginnt mit `/api/agent`, deshalb sperrt ihn die oeffentliche
  Demo mit (`app/core/demo.py`).
"""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.auth import _csrf_verlangen, aktueller_benutzer
from app.core import http as h
from app.core.db import hole_db
from app.services import agent_zugang as dienst
from app.services import auth as auth_dienst

router = APIRouter(prefix="/api/agent-zugaenge", tags=["agent-zugaenge"])

# Was jedes Recht erlaubt, in einem Satz fuer die Oberflaeche. Die Liste
# selbst kommt aus dem Dienst; fehlt hier ein Text, steht nur der Name da.
RECHTE_TEXTE: dict[str, str] = {
    "BELEG_ANLEGEN": "Belege in den Belegeingang einliefern, z. B. aus Paperless.",
    "VORSCHLAG_SCHREIBEN": "Buchungsvorschläge zu Belegen ablegen. Du gibst sie frei.",
    "LESEN": "Konten, Buchungen, Belege und offene Bankumsätze lesen.",
    "BUCHEN": "Selbst buchen, ohne deine Freigabe. Jede Buchung steht mit "
    "der Kennung des Zugangs im Protokoll.",
    "STORNIEREN": "Buchungen stornieren, ohne Passwortabfrage. Nur geben, "
    "wenn du es wirklich brauchst.",
}


def _mandant(benutzer: auth_dienst.Benutzer) -> UUID:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return benutzer.mandant_id


class ZugangAnlegen(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    bezeichnung: str = Field(min_length=1, max_length=200)
    rechte: list[str] = Field(min_length=1, max_length=len(dienst.RECHTE))
    tage: int = Field(default=30, ge=1, le=dienst.TAGE_HOECHSTENS)
    passwort: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=6, max_length=10)


class ZugangSperren(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    grund: str = Field(min_length=3, max_length=500)


@router.get("")
def liste(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die Zugaenge dieses Mandanten und die waehlbaren Rechte."""
    mandant_id = _mandant(benutzer)
    zugaenge = dienst.liste(db, mandant_id=mandant_id)
    for z in zugaenge:
        z.pop("mandant_id", None)
        z.pop("mandant", None)
    return {
        "zugaenge": list(reversed(zugaenge)),
        "rechte": [{"recht": r, "text": RECHTE_TEXTE.get(r, "")} for r in dienst.RECHTE],
        "tage_vorschlag": 30,
        "tage_hoechstens": dienst.TAGE_HOECHSTENS,
        "zweiter_faktor_aktiv": benutzer.totp_bestaetigt,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def anlegen(
    eingabe: ZugangAnlegen,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    _csrf_verlangen(anfrage)
    _mandant(benutzer)
    if not benutzer.totp_bestaetigt:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Ohne eingerichtete Zwei-Faktor-Anmeldung lässt sich kein "
            "Agent-Zugang anlegen.",
        )
    if not auth_dienst.passwort_und_code_bestaetigen(
        db, h.sitzungstoken_lesen(anfrage), benutzer.id, eingabe.passwort, eingabe.code
    ):
        # Der Fehlversuch ist schon gezaehlt (eigene Transaktion). Ein
        # verbrauchter Code oder ein neues reauth_am sollen nicht bleiben.
        db.rollback()
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Passwort oder Code stimmt nicht. Nach mehreren Fehlversuchen "
            "wird das Konto für eine Weile gesperrt.",
        )
    try:
        zugang_id, roh, ablauf = dienst.anlegen_fuer_benutzer(
            db,
            benutzer_id=benutzer.id,
            bezeichnung=eingabe.bezeichnung,
            rechte=eingabe.rechte,
            tage=eingabe.tage,
        )
    except dienst.AgentZugangFehler as fehler:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(fehler)) from None
    db.commit()
    return {
        "id": str(zugang_id),
        "token": roh,
        "laeuft_ab_am": ablauf.isoformat(),
        "hinweis": "Den Schlüssel jetzt kopieren. Er wird nicht noch einmal angezeigt.",
    }


@router.post("/{zugang_id}/sperren")
def sperren(
    zugang_id: UUID,
    eingabe: ZugangSperren,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        dienst.widerrufen(
            db, zugang_id, eingabe.grund, mandant_id=mandant_id, user_id=benutzer.id
        )
    except dienst.AgentZugangFehler as fehler:
        db.rollback()
        code = (
            status.HTTP_404_NOT_FOUND
            if "gibt es nicht" in str(fehler)
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(code, str(fehler)) from None
    db.commit()
    return {"id": str(zugang_id), "stand": "WIDERRUFEN"}

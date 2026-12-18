"""HTTP-Schnittstelle der KI-Vorschlaege: zeigen, freigeben, verwerfen.

Vorschlaege entstehen nicht hier, sondern ueber den MCP-Server
(mcp_server.py) oder einen Agent-Zugang (api/agent.py, Quelle AGENT). Hier
entscheidet der Mensch.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import _csrf_verlangen, aktueller_benutzer
from app.core import http as h
from app.core.db import hole_db
from app.ki import vorschlaege
from app.services import auth as auth_dienst

router = APIRouter(prefix="/api/ki", tags=["KI-Vorschläge"])


def _kennung(wert: str) -> UUID:
    try:
        return UUID(wert)
    except ValueError as fehler:
        raise HTTPException(422, "Ungültige Kennung.") from fehler


@router.get("/vorschlaege")
def vorschlaege_liste(
    status: str = "OFFEN",
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    if not benutzer.mandant_id:
        return []
    if status not in ("OFFEN", "GEBUCHT", "VERWORFEN"):
        raise HTTPException(422, "Status muss OFFEN, GEBUCHT oder VERWORFEN sein.")
    return vorschlaege.liste(db, benutzer.mandant_id, status)


class FreigabeEingabe(BaseModel):
    beleg_id: str | None = None


@router.post("/vorschlaege/{vorschlag_id}/freigeben")
def vorschlag_freigeben(
    vorschlag_id: str,
    anfrage: Request,
    eingabe: FreigabeEingabe | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Bucht den Vorschlag. Danach ist die Buchung unveraenderbar — deshalb
    kommen die Warnungen hier noch einmal zurueck."""
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    beleg = _kennung(eingabe.beleg_id) if eingabe and eingabe.beleg_id else None
    try:
        ergebnis = vorschlaege.freigeben(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            vorschlag_id=_kennung(vorschlag_id),
            beleg_id=beleg,
            ip=h.absender_ip(anfrage),
        )
    except vorschlaege.VorschlagFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {"buchung_id": str(ergebnis.buchung_id), "warnungen": ergebnis.warnungen}


class VerwerfenEingabe(BaseModel):
    grund: str = Field(min_length=1, max_length=500)


@router.post("/vorschlaege/{vorschlag_id}/verwerfen", status_code=204)
def vorschlag_verwerfen(
    vorschlag_id: str,
    eingabe: VerwerfenEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> None:
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        vorschlaege.verwerfen(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            vorschlag_id=_kennung(vorschlag_id),
            grund=eingabe.grund,
        )
    except vorschlaege.VorschlagFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler

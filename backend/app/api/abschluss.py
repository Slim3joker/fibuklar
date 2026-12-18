"""API der Abschlussbuchungen ohne Zahlungsfluss (S6.13)."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import _csrf_verlangen, aktueller_benutzer
from app.core import http as h
from app.core.db import hole_db
from app.services import abschluss as abschluss_dienst
from app.services import auth as auth_dienst
from app.services.buchen import BuchungsFehler

router = APIRouter(prefix="/api", tags=["abschluss"])


def _mandant(benutzer: auth_dienst.Benutzer) -> UUID:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return benutzer.mandant_id


class PauschaleBuchen(BaseModel):
    art: str = Field(min_length=1, max_length=60)
    jahr: int = Field(ge=2000, le=2100)
    # Nur fuer tagesbezogene Pauschalen (Homeoffice). Bei der
    # Arbeitszimmer-Jahrespauschale bleibt es leer.
    tage: int | None = Field(default=None, ge=0, le=366)


@router.get("/abschluss")
def uebersicht(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die verfügbaren Pauschalen für das Jahr und was davon schon gebucht ist."""
    mandant_id = _mandant(benutzer)
    return {
        "jahr": jahr,
        "pauschalen": abschluss_dienst.pauschalen(db, jahr),
        "gebucht": abschluss_dienst.stand(db, mandant_id, jahr)["gebucht"],
    }


@router.post("/abschluss/buchen", status_code=201)
def buchen(
    anfrage: Request,
    daten: PauschaleBuchen,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Bucht eine Abschlusspauschale samt Pflicht-Eigenbeleg."""
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = abschluss_dienst.buchen_pauschale(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer.id,
            art=daten.art,
            jahr=daten.jahr,
            tage=daten.tage,
            ip=h.absender_ip(anfrage),
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis

"""API der unentgeltlichen Wertabgaben (S6.11)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import _csrf_verlangen, aktueller_benutzer
from app.core import http as h
from app.core.db import hole_db
from app.services import auth as auth_dienst
from app.services import wertabgabe as wertabgabe_dienst
from app.services.buchen import BuchungsFehler

router = APIRouter(prefix="/api", tags=["wertabgabe"])


def _mandant(benutzer: auth_dienst.Benutzer) -> UUID:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return benutzer.mandant_id


class WertabgabeBuchen(BaseModel):
    art: str = Field(min_length=1, max_length=60)
    datum: date
    # Der eingegebene Betrag. Als Decimal, nie float — ein Rundungsfehler waere
    # hier ein GoBD-Verstoss.
    betrag: Decimal = Field(gt=0)
    # Wie der Betrag zu lesen ist. BRUTTO ist die Vorgabe, weil es die Zahl
    # ist, die ein Mensch im Kopf hat. NETTO braucht, wer einen amtlichen
    # Pauschbetrag oder einen Einkaufspreis ansetzt — die stehen netto in der
    # Quelle. Gerechnet und gespeichert wird in beiden Faellen der Nettowert
    # (§ 10 Abs. 4 UStG).
    eingabeart: Literal["BRUTTO", "NETTO"] = "BRUTTO"
    # Wie der Wert ermittelt wurde. Freiwillig, aber die Antwort warnt, wenn es
    # fehlt: Ohne festgehaltene Grundlage ist die Schaetzung nicht zu
    # verteidigen (§ 162 AO).
    beschreibung: str | None = Field(default=None, max_length=1000)


@router.get("/wertabgabe")
def uebersicht(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die verfügbaren Entnahmearten und was im Jahr schon gebucht ist.

    Die Arten werden zum Jahresende aufgelöst: Sie gelten jahrgangsbezogen, und
    für die Auswahl in der Maske ist der letzte Tag des Jahres der Stichtag, der
    am ehesten die für dieses Jahr gültige Fassung trifft. Gebucht wird dann mit
    dem tatsächlichen Entnahmedatum.
    """
    mandant_id = _mandant(benutzer)
    stand = wertabgabe_dienst.stand(db, mandant_id, jahr)
    return {
        "jahr": jahr,
        "arten": wertabgabe_dienst.arten(db, date(jahr, 12, 31)),
        "gebucht": stand["gebucht"],
        "je_eur_zeile": stand["je_eur_zeile"],
    }


@router.post("/wertabgabe/buchen", status_code=201)
def buchen(
    anfrage: Request,
    daten: WertabgabeBuchen,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Bucht eine unentgeltliche Wertabgabe samt Pflicht-Eigenbeleg."""
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = wertabgabe_dienst.buchen_wertabgabe(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer.id,
            art=daten.art,
            datum=daten.datum,
            betrag=daten.betrag,
            eingabeart=daten.eingabeart,
            beschreibung=(daten.beschreibung or "").strip() or None,
            ip=h.absender_ip(anfrage),
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis

"""API des Währungsrechners: Fremdwährung in Euro zu amtlichen Kursen."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.auth import aktueller_benutzer
from app.core.db import hole_db
from app.services import auth as auth_dienst
from app.services import wechselkurse as wk

router = APIRouter(prefix="/api", tags=["waehrung"])


@router.get("/waehrung/umrechnen")
def umrechnen(
    waehrung: str,
    datum: date,
    betrag: str = "",
    _: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Rechnet einen Betrag in Fremdwährung in Euro um — mit dem EZB-Referenzkurs
    des Tages und dem Umsatzsteuer-Umrechnungskurs des BMF für den Monat
    (§ 16 Abs. 6 UStG). Ohne Betrag kommen nur die Kurse.

    Gespeichert wird nur der Kurs, nie der Betrag.
    """
    roh = betrag.strip().replace(" ", "")
    if "," in roh:
        roh = roh.replace(".", "").replace(",", ".")
    try:
        wert = Decimal(roh) if roh else None
    except InvalidOperation:
        raise HTTPException(422, f"„{betrag}“ ist kein gültiger Betrag.") from None
    try:
        return wk.umrechnen(db, waehrung=waehrung, tag=datum, betrag=wert)
    except wk.KursFehler as e:
        raise HTTPException(422, str(e)) from None


@router.get("/waehrung/liste")
def waehrungen(
    _: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[str]:
    """Die Währungen, für die ein amtlicher Kurs vorliegt."""
    return wk.waehrungen(db)

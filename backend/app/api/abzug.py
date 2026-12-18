"""API fuer Bewirtung und Geschenke (S6.14).

Zwei Masken, ein Muster: erst `vorschau` (rechnet, bucht nicht), dann
`buchen`. Beide laufen durch denselben Dienst, damit die Vorschau genau das
zeigt, was gebucht wuerde.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.auth import _csrf_verlangen, aktueller_benutzer
from app.core import http as h
from app.core.db import hole_db
from app.services import abzug as abzug_dienst
from app.services import auth as auth_dienst
from app.services.buchen import BuchungsFehler

router = APIRouter(prefix="/api", tags=["abzug"])


def _mandant(benutzer: auth_dienst.Benutzer) -> UUID:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return benutzer.mandant_id


def _betrag(wert: str) -> Decimal:
    """„1.234,56" oder „1234.56" — wie in api/buchen.py."""
    roh = wert.strip().replace(" ", "").replace("€", "")
    if "," in roh:
        roh = roh.replace(".", "").replace(",", ".")
    try:
        return Decimal(roh)
    except InvalidOperation as fehler:
        raise ValueError(f"„{wert}“ ist kein Betrag.") from fehler


class _Grund(BaseModel):
    datum: date
    betrag: str = Field(min_length=1, max_length=30)
    zahlungsweg: str = Field(pattern=r"^\d{4,10}$")
    steuerschluessel: str | None = Field(default="9", max_length=10)
    beleg_id: UUID | None = None
    buchungstext: str | None = Field(default=None, max_length=500)

    @field_validator("betrag")
    @classmethod
    def _betrag_gueltig(cls, v: str) -> str:
        _betrag(v)
        return v


class BewirtungVorschau(_Grund):
    anlass_art: str = Field(pattern=r"^(GESCHAEFTLICH|MITARBEITER)$")


class BewirtungBuchen(BewirtungVorschau):
    ort: str | None = Field(default=None, max_length=200)
    teilnehmer: str | None = Field(default=None, max_length=2000)
    anlass: str | None = Field(default=None, max_length=1000)


class GeschenkVorschau(_Grund):
    empfaenger: str = Field(min_length=1, max_length=200)


class GeschenkBuchen(GeschenkVorschau):
    gegenstand: str | None = Field(default=None, max_length=200)


@router.get("/abzug/regeln")
def regeln(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die im Jahr geltenden Abzugsregeln — mit Vorbehalt je Regel."""
    _mandant(benutzer)
    return {"jahr": jahr, "regeln": abzug_dienst.regeln(db, jahr)}


# ---------------------------------------------------------------------------
# Bewirtung
# ---------------------------------------------------------------------------
@router.get("/bewirtung")
def bewirtungen(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    mandant_id = _mandant(benutzer)
    return {"jahr": jahr, "bewirtungen": abzug_dienst.bewirtungen(db, mandant_id, jahr)}


@router.post("/bewirtung/vorschau")
def bewirtung_vorschau(
    daten: BewirtungVorschau,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    mandant_id = _mandant(benutzer)
    try:
        return abzug_dienst.bewirtung_vorschlag(
            db,
            mandant_id=mandant_id,
            brutto=_betrag(daten.betrag),
            datum=daten.datum,
            anlass_art=daten.anlass_art,
            zahlungsweg=daten.zahlungsweg,
            steuerschluessel=daten.steuerschluessel or None,
        )
    except BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.post("/bewirtung", status_code=201)
def bewirtung_buchen(
    anfrage: Request,
    daten: BewirtungBuchen,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = abzug_dienst.bewirtung_buchen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer.id,
            brutto=_betrag(daten.betrag),
            datum=daten.datum,
            anlass_art=daten.anlass_art,
            zahlungsweg=daten.zahlungsweg,
            nachweis=abzug_dienst.Nachweis(
                ort=daten.ort, teilnehmer=daten.teilnehmer, anlass=daten.anlass
            ),
            buchungstext=daten.buchungstext,
            steuerschluessel=daten.steuerschluessel or None,
            beleg_id=daten.beleg_id,
            ip=h.absender_ip(anfrage),
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis


# ---------------------------------------------------------------------------
# Geschenke
# ---------------------------------------------------------------------------
@router.get("/geschenke")
def geschenke(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    mandant_id = _mandant(benutzer)
    uebersicht = abzug_dienst.geschenke_uebersicht(db, mandant_id, jahr)
    uebersicht["geschenke"] = abzug_dienst.geschenke(db, mandant_id, jahr)
    return uebersicht


@router.post("/geschenke/vorschau")
def geschenk_vorschau(
    daten: GeschenkVorschau,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    mandant_id = _mandant(benutzer)
    try:
        return abzug_dienst.geschenk_vorschlag(
            db,
            mandant_id=mandant_id,
            empfaenger=daten.empfaenger,
            brutto=_betrag(daten.betrag),
            datum=daten.datum,
            zahlungsweg=daten.zahlungsweg,
            steuerschluessel=daten.steuerschluessel or None,
        )
    except BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.post("/geschenke", status_code=201)
def geschenk_buchen(
    anfrage: Request,
    daten: GeschenkBuchen,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = abzug_dienst.geschenk_buchen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer.id,
            empfaenger=daten.empfaenger,
            brutto=_betrag(daten.betrag),
            datum=daten.datum,
            zahlungsweg=daten.zahlungsweg,
            gegenstand=daten.gegenstand,
            buchungstext=daten.buchungstext,
            steuerschluessel=daten.steuerschluessel or None,
            beleg_id=daten.beleg_id,
            ip=h.absender_ip(anfrage),
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis

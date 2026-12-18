"""API der Anlagenbuchhaltung."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import (
    _csrf_verlangen,
    aktueller_benutzer,
    storno_bestaetigung_verlangen,
)
from app.core import http as h
from app.core.db import hole_db
from app.services import anlage as anl
from app.services import belege as belege_dienst
from app.services import berichte
from app.services import dashboard as dash
from app.services import einblick as einblick_dienst
from app.services import eur as eur_dienst
from app.services import auth as auth_dienst
from app.services.buchen import BuchungsFehler

router = APIRouter(prefix="/api", tags=["anlagen"])


def _betrag(wert: str) -> Decimal:
    try:
        return Decimal(wert.replace(",", ".").replace(" ", ""))
    except (InvalidOperation, AttributeError):
        raise HTTPException(422, f"„{wert}“ ist kein gültiger Betrag.") from None


def _mandant(benutzer: auth_dienst.Benutzer) -> UUID:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return benutzer.mandant_id


class Anschaffung(BaseModel):
    bezeichnung: str = Field(min_length=1, max_length=300)
    anschaffungsdatum: date
    ak_netto: str
    methode: str
    nutzungsdauer_jahre: int | None = None
    anlagekonto: str | None = None
    aufwandskonto: str | None = None
    beleg_id: UUID | None = None
    notiz: str | None = None


@router.get("/anlage/methode")
def methode(
    netto: str,
    datum: date,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Schlägt Abschreibungsmethode und Wertgrenzen zum Anschaffungstag vor."""
    _mandant(benutzer)
    try:
        v = anl.methode_vorschlagen(
            db, netto=_betrag(netto), anschaffungsdatum=datum
        )
    except BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {
        "methode": v.methode,
        "bezeichnung": v.bezeichnung,
        "erlaeuterung": v.erlaeuterung,
        "rechtsgrundlage": v.rechtsgrundlage,
        "verzeichnispflicht": v.verzeichnispflicht,
        "aufwandskonto": v.aufwandskonto,
        "anlagekonto": v.anlagekonto,
        "nutzungsdauer_noetig": v.nutzungsdauer_noetig,
        "alternativen": v.alternativen,
        "hinweise": v.hinweise,
        "verifiziert": v.verifiziert,
    }


@router.get("/anlage/nutzungsdauer")
def nutzungsdauer(
    suche: str = "",
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Vorschlagswerte für die Nutzungsdauer."""
    _mandant(benutzer)
    return anl.nutzungsdauer_vorschlagen(db, suche)


@router.post("/anlage", status_code=201)
def anlegen(
    anfrage: Request,
    daten: Anschaffung,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Nimmt ein Anlagegut ins Verzeichnis auf."""
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        gut_id = anl.anlegen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer.id,
            bezeichnung=daten.bezeichnung,
            anschaffungsdatum=daten.anschaffungsdatum,
            ak_netto=_betrag(daten.ak_netto),
            methode=daten.methode,
            nutzungsdauer_jahre=daten.nutzungsdauer_jahre,
            anlagekonto=daten.anlagekonto,
            aufwandskonto=daten.aufwandskonto,
            beleg_id=daten.beleg_id,
            notiz=daten.notiz,
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return {"anlagegut_id": str(gut_id)}


@router.get("/anlagen")
def verzeichnis(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Das Anlagenverzeichnis nach § 4 Abs. 3 Satz 5 EStG."""
    return anl.verzeichnis(db, _mandant(benutzer))


@router.get("/anlage/{anlagegut_id}/plan")
def plan(
    anlagegut_id: UUID,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Der Abschreibungsplan mit dem Stand des bereits Gebuchten."""
    try:
        p = anl.plan(db, mandant_id=_mandant(benutzer), anlagegut_id=anlagegut_id)
    except BuchungsFehler as fehler:
        raise HTTPException(404, str(fehler)) from fehler
    g = p["anlagegut"]
    return {
        "anlagegut": {
            "id": str(g["id"]),
            "inventarnummer": g["inventarnummer"],
            "bezeichnung": g["bezeichnung"],
            "anschaffungsdatum": g["anschaffungsdatum"].isoformat(),
            "ak_netto": str(g["ak_netto"]),
            "nutzungsdauer_jahre": g["nutzungsdauer_jahre"],
            "methode": g["methode"],
            "methode_bezeichnung": g["methode_bezeichnung"],
            "rechtsgrundlage": g["rechtsgrundlage"],
            "anlagekonto": g["anlagekonto"],
            "aufwandskonto": g["aufwandskonto"],
            "abgang_datum": g["abgang_datum"].isoformat() if g["abgang_datum"] else None,
            "abgang_grund": g["abgang_grund"],
            "notiz": g["notiz"],
        },
        "plan": [
            {
                "jahr": a.jahr,
                "monate": a.monate,
                "betrag": str(a.betrag),
                "restbuchwert": str(a.restbuchwert),
                "gebucht": a.gebucht,
                "buchung_id": str(a.buchung_id) if a.buchung_id else None,
            }
            for a in p["plan"]
        ],
        "kumulierte_afa": str(p["kumulierte_afa"]),
        "abgang_restbuchwert": str(p["abgang_restbuchwert"]),
        "restbuchwert": str(p["restbuchwert"]),
        "abweichung": p["abweichung"],
        "verifiziert": p["verifiziert"],
        "hinweise": p["hinweise"],
    }


@router.get("/afa/offen")
def offen(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Was in diesem Jahr abzuschreiben, aber noch nicht gebucht ist."""
    return anl.offene_afa(db, _mandant(benutzer), jahr)


@router.post("/afa/lauf")
def lauf(
    anfrage: Request,
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Bucht die Abschreibung eines Jahres.

    Zweimal aufgerufen passiert beim zweiten Mal nichts, auch bei zwei
    gleichzeitigen Anfragen — die Absicherung liegt im Dienst
    (`anlage.afa_buchen`), nicht in der Oberfläche.
    """
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = anl.afa_buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer.id, jahr=jahr
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis


class Abgang(BaseModel):
    datum: date
    grund: str = Field(pattern=r"^(VERKAUF|ENTNAHME|VERSCHROTTUNG)$")


class AbgangRuecknahme(BaseModel):
    grund: str = Field(min_length=3, max_length=500)
    passwort: str | None = Field(default=None, max_length=200)


@router.post("/anlage/{anlagegut_id}/abgang")
def abgang(
    anfrage: Request,
    anlagegut_id: UUID,
    daten: Abgang,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Das Anlagegut scheidet aus (Anlage EÜR Zeile 38).

    Bucht die zeitanteilige AfA des Abgangsjahres und den Restbuchwert als
    Betriebsausgabe, jeweils mit Eigenbeleg. Den Erloes bzw. Entnahmewert
    bucht der Nutzer gesondert — die Antwort sagt, wie.
    """
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = anl.abgang_erfassen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer.id,
            anlagegut_id=anlagegut_id,
            datum=daten.datum,
            grund=daten.grund,
            ip=h.absender_ip(anfrage),
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    except belege_dienst.ArchivFehler as fehler:
        db.rollback()
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis


@router.post("/anlage/{anlagegut_id}/abgang/zuruecknehmen")
def abgang_zuruecknehmen(
    anfrage: Request,
    anlagegut_id: UUID,
    daten: AbgangRuecknahme,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Nimmt einen Abgang per Storno zurueck.

    Wie jedes Storno nur mit frischer Passwortbestaetigung.
    """
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    storno_bestaetigung_verlangen(anfrage, db, daten.passwort)
    try:
        ergebnis = anl.abgang_zuruecknehmen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer.id,
            anlagegut_id=anlagegut_id,
            grund=daten.grund,
            ip=h.absender_ip(anfrage),
        )
        db.commit()
    except BuchungsFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis


@router.get("/dashboard")
def dashboard(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Kennzahlen und offene Punkte für die Startseite."""
    return dash.uebersicht(db, mandant_id=_mandant(benutzer))


@router.get("/eur")
def anlage_eur(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Anlage EÜR für ein Veranlagungsjahr — zum Abschreiben, ohne Übermittlung."""
    try:
        a = eur_dienst.berechnen(db, mandant_id=_mandant(benutzer), jahr=jahr)
    except ValueError as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {
        "veranlagungszeitraum": a.veranlagungszeitraum,
        # Nach welcher Besteuerungsart zugeordnet wurde. Wer die Zahlen
        # prueft, muss die Annahme sehen und nicht erraten.
        "besteuerungsart": a.besteuerungsart,
        "zeilen": [
            {
                "zeile": z.zeile,
                "bezeichnung": z.bezeichnung,
                "block": z.block,
                "betrag": str(z.betrag),
                "erlaeuterung": z.erlaeuterung,
                "fundstelle": z.fundstelle,
                "verifiziert": z.verifiziert,
                "ist_summe": z.ist_summe,
                # Spalte „nicht abziehbar" (Zeilen 62 bis 67), nicht in der Summe.
                "nicht_abziehbar": (
                    str(z.nicht_abziehbar) if z.nicht_abziehbar is not None else None
                ),
            }
            for z in a.zeilen
        ],
        "gewinn": str(a.gewinn),
        "nicht_zugeordnet": a.nicht_zugeordnet,
        "kontrolle": a.kontrolle,
        "hinweise": a.hinweise,
        # Zeilennummern gegen den amtlichen Vordruck geprueft?
        "verifiziert": a.verifiziert,
        # Konten → Zeilen gegen DATEV geprueft? (Der Vordruck nennt keine Konten.)
        "zuordnung_verifiziert": a.zuordnung_verifiziert,
    }


@router.get("/einblick")
def einblick(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die Anlage EÜR als Bild: Summen wie im Formular, aufgeteilt nach
    Einnahmeart, Kostenart, Umsatzsteuer und Monat (EINBLICK-01)."""
    try:
        e = einblick_dienst.berechnen(db, mandant_id=_mandant(benutzer), jahr=jahr)
    except ValueError as fehler:
        raise HTTPException(422, str(fehler)) from fehler

    def stroeme(liste):
        return [{"bezeichnung": s.bezeichnung, "betrag": str(s.betrag)} for s in liste]

    return {
        "jahr": e.jahr,
        "einnahmen": str(e.einnahmen),
        "ausgaben": str(e.ausgaben),
        "ergebnis": str(e.ergebnis),
        "quellen": stroeme(e.quellen),
        "kostenarten": stroeme(e.kostenarten),
        "umsatzsteuer": {"ein": str(e.umsatzsteuer_ein), "aus": str(e.umsatzsteuer_aus)},
        "monate": [
            {
                "monat": m.monat,
                "einnahmen": str(m.einnahmen),
                "ausgaben": str(m.ausgaben),
                "ergebnis_kumuliert": str(m.ergebnis_kumuliert),
            }
            for m in e.monate
        ],
        "zeichnen": {
            "quellen": stroeme(e.quellen_zeichnen),
            "kostenarten": stroeme(e.kostenarten_zeichnen),
        },
        "anteil_bleibt": str(e.anteil_bleibt) if e.anteil_bleibt is not None else None,
        "nicht_abziehbar": str(e.nicht_abziehbar),
        "hinweise": e.hinweise,
        "stand": {
            "vorlaeufig": e.vorlaeufig,
            "letzte_buchung": e.letzte_buchung.isoformat() if e.letzte_buchung else None,
        },
    }


# ---------------------------------------------------------------------------
# Berichte
# ---------------------------------------------------------------------------
@router.get("/anlagen/pdf")
def verzeichnis_pdf(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> Response:
    """Das Anlagenverzeichnis als PDF — Anlage AVEÜR (S5.5.5).

    Nach § 4 Abs. 3 Satz 5 EStG ist das Verzeichnis laufend zu fuehren und der
    Erklaerung beizufuegen. Eines, das nur auf dem Bildschirm steht, erfuellt
    das nicht.
    """
    return h.pdf_antwort(
        berichte.anlagenverzeichnis(db, _mandant(benutzer)), "anlagenverzeichnis.pdf"
    )


@router.get("/eur/pdf")
def anlage_eur_pdf(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> Response:
    """Die Anlage EÜR als PDF.

    Der Bericht aus der User Story von Sprint 7: zum Abschreiben in ELSTER,
    Zeile fuer Zeile. Uebermittelt wird nichts.
    """
    try:
        inhalt = berichte.anlage_eur(db, _mandant(benutzer), jahr)
    except ValueError as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return h.pdf_antwort(inhalt, f"anlage-euer-{jahr}.pdf")

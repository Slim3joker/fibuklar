"""API der Einkommensteuer-Aufstellung (Gewinn → zu versteuerndes Einkommen)."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import _csrf_verlangen, aktueller_benutzer
from app.core.db import hole_db
from app.services import auth as auth_dienst
from app.services import einkommensteuer as est_dienst
from app.services import est_posten

router = APIRouter(prefix="/api", tags=["einkommensteuer"])


def _mandant(benutzer: auth_dienst.Benutzer) -> UUID:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return benutzer.mandant_id


def _betrag(schluessel: str, wert: str) -> Decimal:
    """Nimmt „1.234,56" wie „1234.56". Ein leeres Feld ist null."""
    roh = wert.strip().replace(" ", "").replace("€", "")
    if not roh:
        return Decimal("0.00")
    if "," in roh:
        roh = roh.replace(".", "").replace(",", ".")
    try:
        return Decimal(roh)
    except InvalidOperation:
        raise HTTPException(
            422, f"„{wert}“ ist kein gültiger Betrag ({schluessel})."
        ) from None


class Ermitteln(BaseModel):
    jahr: int = Field(ge=2000, le=2100)
    # GEWERBE, SELBSTAENDIG oder LAND_FORST — wohin der Gewinn der Anlage EÜR
    # gehört. Der Mandant trägt keine Einkunftsart, also wird gefragt.
    gewinn_einkunftsart: str = Field(min_length=1, max_length=40)
    # EINZEL (Grundtarif) oder ZUSAMMEN (Splitting-Verfahren, § 32a Abs. 5 EStG).
    veranlagung: str = Field(default="EINZEL", max_length=20)
    # Schlüssel der Zeile → Betrag als Text. Wird nicht gespeichert.
    eingaben: dict[str, str] = Field(default_factory=dict, max_length=40)
    # Je Person Arbeitslohn, Werbungskosten und Gewerkschaftsbeiträge als Text
    # (Schlüssel einnahmen, werbungskosten, gewerkschaft). Mit dieser Angabe
    # werden die Einkünfte aus nichtselbständiger Arbeit gerechnet (§ 9a EStG).
    arbeitslohn: list[dict[str, str]] | None = Field(default=None, max_length=2)


@router.post("/einkommensteuer/ermitteln")
def ermitteln(
    anfrage: Request,
    daten: Ermitteln,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Vom Gewinn zum zu versteuernden Einkommen (§ 2 EStG, R 2 Abs. 1 EStR).

    POST, obwohl nichts geschrieben wird: Die Eingaben sind private
    Verhältnisse und sollen nicht als Adresszeile in Protokollen stehen.
    """
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    eingaben = {s: _betrag(s, w) for s, w in daten.eingaben.items()}
    arbeitslohn = (
        None
        if daten.arbeitslohn is None
        else [
            {feld: _betrag(f"Arbeitslohn, {feld}", wert) for feld, wert in person.items()}
            for person in daten.arbeitslohn
        ]
    )
    try:
        e = est_dienst.ermitteln(
            db,
            mandant_id=mandant_id,
            jahr=daten.jahr,
            gewinn_einkunftsart=daten.gewinn_einkunftsart,
            eingaben=eingaben,
            veranlagung=daten.veranlagung,
            arbeitslohn=arbeitslohn,
        )
    except est_dienst.EinkommensteuerFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {
        "veranlagungszeitraum": e.veranlagungszeitraum,
        "gewinn_einkunftsart": e.gewinn_einkunftsart,
        "veranlagung": e.veranlagung,
        "gewinn": str(e.gewinn),
        "zeilen": [
            {
                "nr": z.nr,
                "art": z.art,
                "vorzeichen": z.vorzeichen,
                "schluessel": z.schluessel,
                "bezeichnung": z.bezeichnung,
                "fundstelle": z.fundstelle,
                "block": z.block,
                "erlaeuterung": z.erlaeuterung,
                "betrag": str(z.betrag),
                "eingabe": z.eingabe,
                "aus_buchhaltung": z.aus_buchhaltung,
                "gerechnet": z.gerechnet,
            }
            for z in e.zeilen
        ],
        "summe_der_einkuenfte": str(e.summe_der_einkuenfte),
        "gesamtbetrag_der_einkuenfte": str(e.gesamtbetrag_der_einkuenfte),
        "einkommen": str(e.einkommen),
        "zu_versteuerndes_einkommen": str(e.zu_versteuerndes_einkommen),
        "hinweise": e.hinweise,
        "quelle": e.quelle,
        # Je Person der Weg vom Arbeitslohn zu den Einkünften (§ 9a EStG);
        # null, wenn kein Arbeitslohn mitgeschickt wurde.
        "arbeitslohn": (
            None
            if e.arbeitslohn is None
            else [
                {
                    "einnahmen": str(a.einnahmen),
                    "werbungskosten": str(a.werbungskosten),
                    "gewerkschaft": str(a.gewerkschaft),
                    "abzug": str(a.abzug),
                    "grundlage": a.grundlage,
                    "einkuenfte": str(a.einkuenfte),
                    "rechenweg": a.rechenweg,
                }
                for a in e.arbeitslohn
            ]
        ),
        "an_pauschbetrag": (
            {
                "betrag": e.an_pauschbetrag.betrag,
                "gewerkschaft_daneben": e.an_pauschbetrag.gewerkschaft_daneben,
                "rechtsgrundlage": e.an_pauschbetrag.rechtsgrundlage,
                "fundstelle": e.an_pauschbetrag.fundstelle,
                "verifiziert": e.an_pauschbetrag.verifiziert,
            }
            if e.an_pauschbetrag
            else None
        ),
        # Die private Belegsammlung des Jahres: gezahlte Beträge je Ziel,
        # ungekürzt. Sie stehen neben der Aufstellung, nicht in ihr.
        "sammlung": est_posten.summen(db, mandant_id, daten.jahr),
        "posten": est_posten.liste(db, mandant_id, daten.jahr),
        # Tarifliche Einkommensteuer (§ 32a Abs. 1 EStG, bei Zusammenveranlagung
        # Abs. 5); null, wenn für das Jahr kein Tarif hinterlegt ist.
        "steuer": (
            {
                "betrag": str(e.steuer.betrag),
                "zve_abgerundet": str(e.steuer.zve_abgerundet),
                "zone": e.steuer.zone,
                "splitting": e.steuer.splitting,
                "grundfreibetrag": str(e.steuer.grundfreibetrag),
                "durchschnittssatz": (
                    str(e.steuer.durchschnittssatz)
                    if e.steuer.durchschnittssatz is not None
                    else None
                ),
                "rechenweg": e.steuer.rechenweg,
                "rechtsgrundlage": e.tarif.rechtsgrundlage,
                "fundstelle": e.tarif.fundstelle,
                "verifiziert": e.tarif.verifiziert,
            }
            if e.steuer and e.tarif
            else None
        ),
        # Solidaritätszuschlag auf diese Einkommensteuer (§§ 3, 4 SolzG);
        # null, wenn Tarif oder Zuschlagswerte für das Jahr fehlen.
        "solz": (
            {
                "betrag": str(e.zuschlag.betrag),
                "bemessungsgrundlage": str(e.zuschlag.bemessungsgrundlage),
                "freigrenze": str(e.zuschlag.freigrenze),
                "rechenweg": e.zuschlag.rechenweg,
                "rechtsgrundlage": e.solz.rechtsgrundlage,
                "fundstelle": e.solz.fundstelle,
                "verifiziert": e.solz.verifiziert,
            }
            if e.zuschlag and e.solz
            else None
        ),
    }


# ---------------------------------------------------------------------------
# Die private Belegsammlung: Werbungskosten, Sonderausgaben, Belastungen
# ---------------------------------------------------------------------------
class PostenEingabe(BaseModel):
    # Das Jahr, in dem gezahlt wurde (§ 11 Abs. 2 Satz 1 EStG).
    jahr: int = Field(ge=2000, le=2100)
    ziel: str = Field(min_length=1, max_length=60)
    bezeichnung: str = Field(min_length=1, max_length=300)
    betrag: str = Field(min_length=1, max_length=30)
    # Der Beleg aus dem Belegeingang; ohne ihn ist es ein Posten ohne Nachweis.
    beleg_id: UUID | None = None


@router.get("/einkommensteuer/ziele")
def ziele(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
) -> list[dict]:
    """Wohin ein privater Beleg in der Einkommensteuer gehören kann."""
    _mandant(benutzer)
    return est_posten.ziele()


@router.get("/einkommensteuer/posten")
def posten(
    jahr: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die Sammlung eines Jahres: Summen je Ziel und die einzelnen Posten."""
    mandant_id = _mandant(benutzer)
    return {
        "jahr": jahr,
        "sammlung": est_posten.summen(db, mandant_id, jahr),
        "posten": est_posten.liste(db, mandant_id, jahr),
        "nachweise_ohne_posten": est_posten.nachweise_ohne_posten(db, mandant_id, jahr),
    }


@router.post("/einkommensteuer/posten", status_code=201)
def posten_zuordnen(
    anfrage: Request,
    daten: PostenEingabe,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Ordnet einen privaten Beleg der Einkommensteuer zu, statt ihn zu buchen."""
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = est_posten.zuordnen(
            db,
            mandant_id=mandant_id,
            jahr=daten.jahr,
            ziel=daten.ziel,
            bezeichnung=daten.bezeichnung,
            betrag=_betrag("betrag", daten.betrag),
            beleg_id=daten.beleg_id,
            benutzer_id=benutzer.id,
        )
        db.commit()
    except est_posten.PostenFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis


@router.post("/einkommensteuer/posten/{posten_id}/zuruecknehmen")
def posten_zuruecknehmen(
    posten_id: UUID,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Nimmt die Zuordnung zurück. Der Beleg steht danach wieder im Eingang."""
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        est_posten.zuruecknehmen(
            db, mandant_id=mandant_id, posten_id=posten_id, benutzer_id=benutzer.id
        )
        db.commit()
    except est_posten.PostenFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return {"status": "zurueckgenommen"}


class NachweisEingabe(BaseModel):
    jahr: int = Field(ge=2000, le=2100)
    ziel: str = Field(min_length=1, max_length=60)
    bezeichnung: str = Field(min_length=1, max_length=300)
    beleg_id: UUID
    # Die Ausgabe, an der der Nachweis hängt — leer, wenn sie noch fehlt.
    posten_id: UUID | None = None


@router.post("/einkommensteuer/nachweis", status_code=201)
def nachweis_anlegen(
    anfrage: Request,
    daten: NachweisEingabe,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Legt einen Beleg ohne Betrag als Nachweis ab (§ 64 Abs. 1 EStDV)."""
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        ergebnis = est_posten.nachweis_anlegen(
            db,
            mandant_id=mandant_id,
            jahr=daten.jahr,
            ziel=daten.ziel,
            bezeichnung=daten.bezeichnung,
            beleg_id=daten.beleg_id,
            posten_id=daten.posten_id,
            benutzer_id=benutzer.id,
        )
        db.commit()
    except est_posten.PostenFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return ergebnis


@router.post("/einkommensteuer/nachweis/{nachweis_id}/zuruecknehmen")
def nachweis_zuruecknehmen(
    nachweis_id: UUID,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Nimmt den Nachweis zurück. Der Beleg steht danach wieder im Eingang."""
    _csrf_verlangen(anfrage)
    mandant_id = _mandant(benutzer)
    try:
        est_posten.nachweis_zuruecknehmen(
            db, mandant_id=mandant_id, nachweis_id=nachweis_id, benutzer_id=benutzer.id
        )
        db.commit()
    except est_posten.PostenFehler as fehler:
        db.rollback()
        raise HTTPException(422, str(fehler)) from fehler
    return {"status": "zurueckgenommen"}

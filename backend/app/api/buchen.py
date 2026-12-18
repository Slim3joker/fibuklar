"""HTTP-Schnittstelle für Mandant und Buchungen."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from uuid import UUID as _UUID

from app.api.auth import (
    _csrf_verlangen,
    aktueller_benutzer,
    storno_bestaetigung_verlangen,
)
from app.core import http as h
from app.core.db import hole_db
from app.services import auth as auth_dienst
from app.services import bank as bank_dienst
from app.services import bank_regel as regel_dienst
from app.services import beleg_vorschlag
from app.services import belege as belege_dienst
from app.services import doppelte as doppelte_dienst
from app.services import buchen as dienst
from app.services import erech_verarbeitung as erech_dienst
from app.services import erechnung as erechnung_parser
from app.services import kette as kette_dienst
from app.services import storno as storno_dienst
from app.services import auswertung as bwa_dienst
from app.services import berichte
from app.services import kategorien as kat_dienst
from app.services import mandant as mandant_dienst
from app.services import ustva as ustva_dienst

router = APIRouter(prefix="/api", tags=["Buchführung"])


def _betrag(wert: str) -> Decimal:
    """Nimmt sowohl 1234.56 als auch 1.234,56 entgegen.

    Deutsche Nutzer tippen Komma. Das an der Schnittstelle abzufangen ist
    freundlicher, als es der Oberflaeche zu ueberlassen — die API wird auch
    von anderen Stellen aufgerufen.
    """
    text = wert.strip().replace(" ", "").replace("€", "")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation as fehler:
        raise HTTPException(422, f"'{wert}' ist kein gültiger Betrag.") from fehler


class MandantEingabe(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    rechtsform: str | None = Field(default=None, max_length=100)
    jahr: int = Field(ge=2000, le=2100)


def _plausibles_datum(wert: date) -> date:
    # Ein Tippfehler im Jahr faellt sonst erst bei der Auswertung auf, und
    # dann ist die Buchung unveraenderbar.
    if wert.year < 2000 or wert.year > date.today().year + 1:
        raise ValueError("Das Datum liegt ausserhalb des plausiblen Bereichs.")
    return wert


class ZeilenEingabe(BaseModel):
    """Eine Buchungszeile, so wie sie in der Maske steht.

    `betrag` ist der Bruttobetrag der Zeile. Der Steuerschluessel darf fehlen —
    das Gegenkonto einer Rechnung traegt keinen.

    Statt des Schluessels darf `steuersatz` stehen: der Satz vom Beleg, etwa
    "19". Den Schluessel bestimmt dann der Dienst aus dem Konto
    (`schluessel_fuer_satz`).
    """

    konto: str = Field(pattern=r"^\d{4,10}$")
    soll_haben: Literal["S", "H"]
    betrag: str = Field(min_length=1, max_length=30)
    steuerschluessel: str | None = Field(default=None, max_length=20)
    steuersatz: str | None = Field(default=None, pattern=r"^\d{1,2}([.,]\d{1,2})?$")

    @model_validator(mode="after")
    def _satz_oder_schluessel(self) -> "ZeilenEingabe":
        if self.steuersatz and self.steuerschluessel:
            raise ValueError(
                "Je Zeile entweder Steuersatz oder Steuerschluessel, nicht beides."
            )
        return self


class BuchungsKopf(BaseModel):
    """Gemeinsamer Teil von Vorschau und Buchung.

    Zwei Eingabeformen, absichtlich beide:

    * `zeilen` — die allgemeine Form aus EUR_MVP0.md S1.2. Nur damit lassen
      sich eine Rechnung mit 19 % und 7 % oder der Bewirtungsbeleg aus
      SPEC § 7 als **ein** Vorgang buchen.
    * die Kurzform `soll_konto`/`haben_konto`/`betrag`/`steuerschluessel` —
      der einfache Buchungssatz. Sie bleibt, weil der AfA-Lauf und der
      E-Rechnungs-Vorschlag genau diesen Fall erzeugen.

    Genau eine der beiden Formen muss angegeben sein. Beide zugleich waere
    zweideutig, keine von beiden leer.
    """

    datum: date
    belegdatum: date | None = None
    leistungsdatum: date | None = None

    zeilen: list[ZeilenEingabe] | None = Field(default=None, min_length=1, max_length=100)

    soll_konto: str | None = Field(default=None, pattern=r"^\d{4,10}$")
    haben_konto: str | None = Field(default=None, pattern=r"^\d{4,10}$")
    betrag: str | None = Field(default=None, min_length=1, max_length=30)
    steuerschluessel: str | None = Field(default=None, min_length=1, max_length=20)

    @field_validator("datum", "belegdatum", "leistungsdatum")
    @classmethod
    def _nicht_zu_weit_weg(cls, wert: date | None) -> date | None:
        return None if wert is None else _plausibles_datum(wert)

    @model_validator(mode="after")
    def _genau_eine_form(self) -> "BuchungsKopf":
        kurzform = [self.soll_konto, self.haben_konto, self.betrag, self.steuerschluessel]
        if self.zeilen is not None:
            if any(f is not None for f in kurzform):
                raise ValueError(
                    "Entweder Zeilen oder die Kurzform aus Soll- und Habenkonto — "
                    "nicht beides."
                )
            return self
        if any(f is None for f in kurzform):
            raise ValueError(
                "Bitte Buchungszeilen angeben oder die Kurzform vollstaendig "
                "ausfuellen (Sollkonto, Habenkonto, Betrag, Steuerschluessel)."
            )
        return self

    def als_zeilen(self) -> list[dienst.ZeileEingabe]:
        """Beide Eingabeformen auf dieselbe Liste bringen.

        Die Kurzform wird bewusst NICHT hier zerlegt, sondern im Dienst: Welche
        Seite den Steuerschluessel traegt, haengt an der Steuerart, und die
        kennt erst der Dienst.
        """
        if self.zeilen is None:
            return []
        return [
            dienst.ZeileEingabe(
                konto_nr=z.konto,
                soll_haben=z.soll_haben,
                betrag=_betrag(z.betrag),
                steuerschluessel=z.steuerschluessel or None,
                steuersatz=(
                    Decimal(z.steuersatz.replace(",", ".")) if z.steuersatz else None
                ),
            )
            for z in self.zeilen
        ]


class BuchungEingabe(BuchungsKopf):
    buchungstext: str = Field(min_length=1, max_length=500)
    beleg_id: str | None = Field(default=None, max_length=36)
    erech_id: str | None = Field(default=None, max_length=36)
    # Aus welchem Bankumsatz die Buchung entstanden ist. Der Umsatz gilt danach
    # als erledigt und verschwindet aus der Liste der offenen — der Bezug
    # bleibt.
    bank_umsatz_id: str | None = Field(default=None, max_length=36)


class VorschauEingabe(BuchungsKopf):
    # Der schon abgelegte Beleg. Die Vorschau speichert nichts und braucht ihn
    # nur, um zu vergleichen, was auf ihm steht (EUR_MVP0.md S1.3). Fehlt er,
    # faellt der Vergleich weg — das ist kein Fehler, die Maske kennt ihn erst,
    # wenn eine Datei hochgeladen wurde.
    beleg_id: str | None = Field(default=None, max_length=36)


# ---------------------------------------------------------------------------
# Mandant
# ---------------------------------------------------------------------------
@router.post("/mandant", status_code=status.HTTP_201_CREATED)
def mandant_anlegen(
    eingabe: MandantEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict[str, str]:
    _csrf_verlangen(anfrage)
    try:
        mandant_id = dienst.mandant_anlegen(
            db, benutzer.id, eingabe.name, eingabe.rechtsform, eingabe.jahr
        )
    except dienst.BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {"mandant_id": str(mandant_id)}


class UStStatusEingabe(BaseModel):
    """Ein Wechsel der Besteuerungsart.

    Der Grund ist Pflicht: Der Wechsel verändert die Zuordnung sämtlicher
    Erlöse des Zeitraums in der Anlage EÜR — Zeile 12 statt Zeile 15. Wer das
    in zwei Jahren nachvollziehen muss, braucht mehr als ein Häkchen.
    """

    kleinunternehmer: bool
    ust_verfahren: Literal["SOLL", "IST"] = "SOLL"
    gueltig_ab: date
    grund: str = Field(min_length=3, max_length=500)

    @field_validator("gueltig_ab")
    @classmethod
    def _plausibel(cls, wert: date) -> date:
        return _plausibles_datum(wert)


@router.get("/mandant/ust-status")
def ust_status(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Der heute geltende Umsatzsteuer-Status und die Historie.

    Die Historie gehört dazu: Ein alter Zeitraum wird nach dem Status
    ausgewertet, der damals galt — wer eine alte Voranmeldung erklären muss,
    braucht den Verlauf und nicht nur den Stand von heute.
    """
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    heute = date.today()
    jetzt = mandant_dienst.status(db, benutzer.mandant_id, heute)
    return {
        "aktuell": (
            None
            if jetzt is None
            else {
                "kleinunternehmer": jetzt.kleinunternehmer,
                "ust_verfahren": jetzt.ust_verfahren,
                "gueltig_ab": jetzt.gueltig_ab.isoformat(),
                "gueltig_bis": jetzt.gueltig_bis.isoformat() if jetzt.gueltig_bis else None,
                "grund": jetzt.grund,
            }
        ),
        "verlauf": mandant_dienst.verlauf(db, benutzer.mandant_id),
    }


@router.post("/mandant/ust-status", status_code=status.HTTP_201_CREATED)
def ust_status_setzen(
    eingabe: UStStatusEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Setzt den Umsatzsteuer-Status ab einem Datum.

    Historisiert: Der bisherige Satz wird beendet, nicht überschrieben. Eine
    alte Voranmeldung muss auch nach dem Wechsel noch erklärbar sein.
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        return mandant_dienst.setzen(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            kleinunternehmer=eingabe.kleinunternehmer,
            ust_verfahren=eingabe.ust_verfahren,
            gueltig_ab=eingabe.gueltig_ab,
            grund=eingabe.grund,
            ip=h.absender_ip(anfrage),
        )
    except mandant_dienst.MandantFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


class MandantStammdatenEingabe(BaseModel):
    """Änderbare Stammdaten des Mandanten (S0.6).

    Steuernummer und USt-IdNr sind optional — nicht jeder Betrieb hat schon
    beides —, werden aber verschlüsselt abgelegt, sobald sie da sind. Die
    genaue Formatprüfung macht der Dienst; hier stehen nur weite Längengrenzen,
    damit ein verrutschtes Feld nicht als überlanger Payload durchläuft.
    """

    name: str = Field(min_length=2, max_length=200)
    rechtsform: str | None = Field(default=None, max_length=100)
    steuernummer: str | None = Field(default=None, max_length=25)
    ust_id: str | None = Field(default=None, max_length=20)


@router.get("/mandant")
def mandant_stammdaten(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Name, Rechtsform, Steuernummer und USt-IdNr des Mandanten.

    Steuernummer und USt-IdNr werden für die Anzeige an den Inhaber
    entschlüsselt — in der Datenbank liegen sie als Ciphertext.
    """
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    daten = mandant_dienst.stammdaten_lesen(db, benutzer.mandant_id)
    if daten is None:
        raise HTTPException(404, "Mandant nicht gefunden.")
    return {
        "name": daten.name,
        "rechtsform": daten.rechtsform,
        "steuernummer": daten.steuernummer,
        "ust_id": daten.ust_id,
    }


@router.put("/mandant")
def mandant_stammdaten_setzen(
    eingabe: MandantStammdatenEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Ändert die Stammdaten. Steuernummer und USt-IdNr werden verschlüsselt
    abgelegt; das Audit-Log hält die Änderung fest, nicht den Wert."""
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        daten = mandant_dienst.stammdaten_setzen(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            name=eingabe.name,
            rechtsform=eingabe.rechtsform,
            steuernummer=eingabe.steuernummer,
            ust_id=eingabe.ust_id,
            ip=h.absender_ip(anfrage),
        )
    except mandant_dienst.MandantFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {
        "name": daten.name,
        "rechtsform": daten.rechtsform,
        "steuernummer": daten.steuernummer,
        "ust_id": daten.ust_id,
    }


# ---------------------------------------------------------------------------
# Stammdaten fuer die Oberflaeche
# ---------------------------------------------------------------------------
@router.get("/steuerschluessel")
def steuerschluessel_liste(
    _: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    from sqlalchemy import text

    zeilen = db.execute(
        text(
            "SELECT schluessel, bezeichnung, art, steuersatz, verifiziert"
            "  FROM steuerschluessel WHERE gueltig_bis IS NULL ORDER BY schluessel"
        )
    ).all()
    return [
        {
            "schluessel": z[0],
            "bezeichnung": z[1],
            "art": z[2],
            "steuersatz": str(z[3]) if z[3] is not None else None,
            "verifiziert": z[4],
        }
        for z in zeilen
    ]


@router.get("/kategorien")
def kategorien(
    jahr: int | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die Erfassung in Alltagssprache: „Bürobedarf" statt 4930.

    Liefert zu jeder Kategorie das dahinterliegende Konto **und** die Zeile der
    Anlage EÜR, in der der Betrag später landet. Das ist die Frage, die sonst
    niemand beantwortet — und der Grund, warum diese Ebene mehr ist als eine
    Umbenennung.
    """
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return kat_dienst.uebersicht(
        db, mandant_id=benutzer.mandant_id, jahr=jahr or date.today().year
    )


@router.get("/konten")
def konten_suchen(
    suche: str = "",
    alle: bool = False,
    _: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Kontensuche für die Eingabemaske. Sucht in Nummer und Bezeichnung.

    Mit ``alle`` kommt der ganze Kontenrahmen ohne Begrenzung. Die Maske lädt
    ihn einmal und filtert selbst: Mit den 40 Treffern der Suche sah, wer nichts
    eintippte, nur die ersten 40 Konten ab 0005 — die Aufwandskonten der
    Klasse 4 tauchten nie auf.
    """
    from sqlalchemy import text

    begriff = "" if alle else suche.strip()
    zeilen = db.execute(
        text(
            "SELECT nummer, bezeichnung, art, verifiziert, geldkonto FROM konto"
            " WHERE mandant_id IS NULL"
            "   AND (:leer OR nummer LIKE :praefix OR bezeichnung ILIKE :teil)"
            " ORDER BY nummer" + ("" if alle else " LIMIT 40")
        ),
        {"leer": begriff == "", "praefix": f"{begriff}%", "teil": f"%{begriff}%"},
    ).all()
    return [
        {
            "nummer": z[0],
            "bezeichnung": z[1],
            "art": z[2],
            # Kontenklasse = erste Ziffer der Kontonummer (SKR03).
            "klasse": z[0][:1],
            "verifiziert": z[3],
            # Die Maske braucht es, um die Steuer nie ans Zahlungsmittelkonto
            # zu haengen und dort keinen Satz vorzuschlagen.
            "geldkonto": z[4],
        }
        for z in zeilen
    ]


# ---------------------------------------------------------------------------
# Buchen
# ---------------------------------------------------------------------------
@router.post("/buchung/vorschau")
def buchung_vorschau(
    eingabe: VorschauEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Zeigt den Buchungssatz samt Erklärung, ohne ihn zu speichern.

    Bei unveränderbaren Buchungen ist das kein Luxus: Wer erst nach dem
    Speichern sieht, was er gebucht hat, muss stornieren.
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        beleg_id = _UUID(eingabe.beleg_id) if eingabe.beleg_id else None
        if eingabe.zeilen is not None:
            return dienst.vorschau_zeilen(
                db,
                zeilen=eingabe.als_zeilen(),
                datum=eingabe.datum,
                mandant_id=benutzer.mandant_id,
                beleg_id=beleg_id,
            )
        return dienst.vorschau(
            db,
            soll_konto=eingabe.soll_konto,
            haben_konto=eingabe.haben_konto,
            brutto=_betrag(eingabe.betrag),
            steuerschluessel=eingabe.steuerschluessel,
            datum=eingabe.datum,
            mandant_id=benutzer.mandant_id,
            beleg_id=beleg_id,
        )
    except dienst.BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.post("/buchung", status_code=status.HTTP_201_CREATED)
def buchung_anlegen(
    eingabe: BuchungEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict[str, object]:
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    gemeinsam = {
        "mandant_id": benutzer.mandant_id,
        "benutzer_id": benutzer.id,
        "datum": eingabe.datum,
        "belegdatum": eingabe.belegdatum,
        "leistungsdatum": eingabe.leistungsdatum,
        "buchungstext": eingabe.buchungstext,
        "beleg_id": _UUID(eingabe.beleg_id) if eingabe.beleg_id else None,
        "ip": h.absender_ip(anfrage),
    }
    try:
        if eingabe.zeilen is not None:
            ergebnis = dienst.buchen_zeilen(db, zeilen=eingabe.als_zeilen(), **gemeinsam)
        else:
            ergebnis = dienst.buchen(
                db,
                soll_konto=eingabe.soll_konto,
                haben_konto=eingabe.haben_konto,
                brutto=_betrag(eingabe.betrag),
                steuerschluessel=eingabe.steuerschluessel,
                **gemeinsam,
            )
    except dienst.BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler

    # Kam die Buchung aus einer E-Rechnung, verschwindet diese aus der Liste
    # der offenen Rechnungen — der Bezug bleibt aber erhalten.
    if eingabe.erech_id:
        try:
            erech_dienst.als_gebucht_vermerken(
                db,
                mandant_id=benutzer.mandant_id,
                erech_id=_UUID(eingabe.erech_id),
                buchung_id=ergebnis.buchung_id,
            )
        except erechnung_parser.ERechnungFehler as fehler:
            raise HTTPException(409, str(fehler)) from fehler
    if eingabe.bank_umsatz_id:
        try:
            bank_dienst.als_gebucht_vermerken(
                db,
                mandant_id=benutzer.mandant_id,
                umsatz_id=_UUID(eingabe.bank_umsatz_id),
                buchung_id=ergebnis.buchung_id,
            )
        except bank_dienst.BankFehler as fehler:
            raise HTTPException(409, str(fehler)) from fehler
    # Die Warnungen gehen mit zurueck, auch wenn gebucht wurde. Eine Buchung
    # ist unveraenderbar — ein Hinweis, den nur die Vorschau kennt, erreicht
    # genau die Nutzer nicht, die ihn brauchen.
    return {"buchung_id": str(ergebnis.buchung_id), "warnungen": ergebnis.warnungen}


@router.get("/journal")
def journal(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    if not benutzer.mandant_id:
        return []
    return dienst.journal(db, benutzer.mandant_id)


@router.get("/buchung/kette")
def kette_zustand(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die billige Auskunft fuer die Journalzeile — zaehlt nur, rechnet nicht.

    Der vollstaendige Nachweis kostet je Buchung eine Serialisierung und
    steckt deshalb hinter /buchung/kette/pruefen.
    """
    if not benutzer.mandant_id:
        return {"verkettet": 0, "ohne_kette": 0, "erste_beleg_nr": None, "begonnen": False}
    return kette_dienst.kette_zustand(db, benutzer.mandant_id)


@router.get("/buchung/kette/pruefen")
def kette_pruefen(
    jahr: int | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die Kette nachrechnen (docs/SECURITY.md, Kapitel Unveraenderbarkeit).

    Ohne `jahr` werden alle Ketten des Mandanten geprueft und einzeln
    gemeldet — eine Kette je (Mandant, Wirtschaftsjahr).

    Die Antwort fuehrt IMMER `verankerung.extern = false` und den Satz dazu,
    auch wenn alles in Ordnung ist: Ohne extern verwahrten Ketten-Kopf beweist
    die Kette nur interne Konsistenz. Der Hinweis steht damit in genau dem
    Papier, das eine Pruefung vorgelegt bekommt, und nicht bloss im Frontend.
    """
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return kette_dienst.kette_pruefen(db, benutzer.mandant_id, jahr)


# ---------------------------------------------------------------------------
# Storno und Auswertungen
# ---------------------------------------------------------------------------
class StornoEingabe(BaseModel):
    buchung_id: str = Field(min_length=36, max_length=36)
    grund: str = Field(min_length=3, max_length=500)
    passwort: str | None = Field(default=None, max_length=200)


@router.post("/buchung/storno", status_code=status.HTTP_201_CREATED)
def buchung_stornieren(
    eingabe: StornoEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict[str, str]:
    """Storniert eine Buchung durch Gegenbuchung.

    Verlangt eine frische Bestätigung: SECURITY.md §2 zählt das Stornieren zu
    den sensiblen Aktionen. Wer sich vor mehr als 15 Minuten angemeldet hat,
    muss sein Passwort erneut eingeben — sonst genügt ein unbeaufsichtigter
    Rechner, um Buchungen zu entwerten.
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")

    storno_bestaetigung_verlangen(anfrage, db, eingabe.passwort)

    from uuid import UUID as _UUID

    try:
        storno_id = storno_dienst.stornieren(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            buchung_id=_UUID(eingabe.buchung_id),
            grund=eingabe.grund,
            ip=h.absender_ip(anfrage),
        )
    except ValueError as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {"storno_id": str(storno_id)}


@router.get("/saldenliste")
def saldenliste(
    jahr: int | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    if not benutzer.mandant_id:
        return {"jahr": jahr, "zeilen": [], "nicht_ausgeglichen": [],
                "summe_soll": "0.00", "summe_haben": "0.00", "differenz": "0.00"}
    return storno_dienst.saldenliste(db, benutzer.mandant_id, jahr)


@router.get("/saldenliste/pdf")
def saldenliste_pdf(
    jahr: int | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> Response:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    return h.pdf_antwort(
        berichte.saldenliste(db, benutzer.mandant_id, jahr),
        f"saldenliste-{jahr or 'alle'}.pdf",
    )


@router.get("/kontenblatt/{konto_nr}")
def kontenblatt(
    konto_nr: str,
    jahr: int | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        return storno_dienst.kontenblatt(db, benutzer.mandant_id, konto_nr, jahr)
    except ValueError as fehler:
        raise HTTPException(404, str(fehler)) from fehler


@router.get("/kontenblatt/{konto_nr}/pdf")
def kontenblatt_pdf(
    konto_nr: str,
    jahr: int | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> Response:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        inhalt = berichte.kontenblatt(db, benutzer.mandant_id, konto_nr, jahr)
    except ValueError as fehler:
        raise HTTPException(404, str(fehler)) from fehler
    return h.pdf_antwort(inhalt, f"kontenblatt-{konto_nr}-{jahr or 'alle'}.pdf")


@router.get("/bwa/pdf")
def bwa_pdf(
    jahr: int,
    monat: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> Response:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    if not 1 <= monat <= 12:
        raise HTTPException(422, "Der Monat muss zwischen 1 und 12 liegen.")
    try:
        inhalt = berichte.bwa(db, benutzer.mandant_id, jahr, monat)
    except ValueError as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return h.pdf_antwort(inhalt, f"bwa-{jahr}-{monat:02d}.pdf")


# ---------------------------------------------------------------------------
# Belege
# ---------------------------------------------------------------------------
@router.post("/beleg", status_code=status.HTTP_201_CREATED)
async def beleg_hochladen(
    anfrage: Request,
    datei: UploadFile = File(...),
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Nimmt einen Beleg entgegen und legt ihn im Archiv ab.

    Der Dateityp wird an den ersten Bytes bestimmt, nicht am gemeldeten
    Content-Type — der ist frei wählbar und damit wertlos (SECURITY.md §8).
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")

    inhalt = await datei.read()
    try:
        # Im Arbeitsfaden, nicht in der Ereignisschleife: Hashen, Archiv und
        # Datenbank sind blockierende Arbeit. Waehrend eines Massen-Uploads
        # bliebe die Anwendung sonst fuer alle anderen Anfragen stehen.
        info = await run_in_threadpool(
            belege_dienst.hochladen,
            db,
            mandant_id=benutzer.mandant_id,
            inhalt=inhalt,
            dateiname=datei.filename or "beleg",
        )
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler

    return {
        "beleg_id": str(info.id),
        "typ": info.typ,
        "groesse": info.groesse,
        "hash_kurz": info.datei_hash[:12],
        "bereits_vorhanden": info.bereits_vorhanden,
    }


@router.get("/beleg/{beleg_id}")
def beleg_abrufen(
    beleg_id: str,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> Response:
    """Liefert die Belegdatei aus und prüft dabei die Prüfsumme."""
    from uuid import UUID as _UUID

    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        inhalt, mime, _ = belege_dienst.abrufen(db, benutzer.mandant_id, _UUID(beleg_id))
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(404, str(fehler)) from fehler
    except ValueError as fehler:
        raise HTTPException(422, "Ungültige Beleg-Kennung.") from fehler
    return Response(
        content=inhalt,
        media_type=mime,
        headers={
            "Content-Disposition": "inline",
            # Belege sind personenbezogene Finanzdaten: kein Zwischenspeichern
            # durch Proxys, kein Verbleib im Browsercache.
            "Cache-Control": "no-store, private",
        },
    )


@router.get("/belege")
def belegliste(
    verworfene: bool = False,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Alle Belege mit ihrer geltenden Lesart und den aehnlichen daneben.

    Die Felder der frueheren, schlichteren Liste (id, typ, hash_kurz,
    erfasst_am, verwendungen) bleiben enthalten.

    `verworfene=true` nimmt die aussortierten Belege mit (erkennbar an
    `verworfen_grund`). Ohne den Schalter liessen sie sich nach dem
    Aussortieren nirgends mehr finden — und damit auch nicht zurueckholen.
    """
    if not benutzer.mandant_id:
        return []
    return beleg_vorschlag.liste(
        db, benutzer.mandant_id, mit_verworfenen=verworfene
    )


@router.get("/belege/doppelte")
def beleg_doppelte(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Inhaltlich gleiche Belege im Eingang — als Vorschlag, nicht als Urteil.

    Der Pfad steht unter ``/belege`` (Mehrzahl) und nicht unter
    ``/beleg/doppelte``: ``GET /beleg/{beleg_id}`` ist vorher registriert und
    wuerde „doppelte" als Kennung lesen.

    Die Antwort nennt je Gruppe, welcher Beleg bleiben soll und welche
    aussortiert werden koennten. Aussortiert wird ueber
    ``POST /beleg/{id}/verwerfen`` — mit Grund und protokolliert; geloescht
    wird nichts (§ 147 AO).
    """
    if not benutzer.mandant_id:
        return {"gruppen": [], "aussortierbar": 0}
    gruppen = doppelte_dienst.finde_doppelte(db, benutzer.mandant_id)
    return {
        "gruppen": gruppen,
        "aussortierbar": sum(len(g["aussortieren"]) for g in gruppen),
    }


@router.post("/beleg/erkennen", status_code=status.HTTP_201_CREATED)
async def beleg_erkennen(
    anfrage: Request,
    datei: UploadFile = File(...),
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Legt einen Beleg ab UND liest ihn.

    `POST /api/beleg` bleibt daneben unveraendert: /erfassen und /buchen
    haengen dort einen Beleg an und sollen nicht die Lesezeit bezahlen.
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    inhalt = await datei.read()
    try:
        # Siehe /beleg: Lesen mit pypdf, Archiv und Datenbank blockieren —
        # deshalb im Arbeitsfaden.
        return await run_in_threadpool(
            beleg_vorschlag.erkennen,
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            inhalt=inhalt,
            dateiname=datei.filename or "beleg",
        )
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.post("/beleg/{beleg_id}/lesen")
def beleg_nachlesen(
    beleg_id: str,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Liest einen Beleg, der vor dem Belegeingang archiviert wurde."""
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        kennung = _UUID(beleg_id)
    except ValueError as fehler:
        raise HTTPException(422, "Ungültige Beleg-Kennung.") from fehler
    try:
        return beleg_vorschlag.nachlesen(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            beleg_id=kennung,
        )
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(404, str(fehler)) from fehler


@router.post("/beleg/{beleg_id}/vorschlag")
def beleg_buchungsvorschlag(
    beleg_id: str,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Was sich aus diesem Beleg in die Buchungsmaske vortragen laesst.

    POST und nicht GET: Ein noch ungelesener Beleg wird dabei gelesen, und
    das schreibt eine Zeile in `beleg_extraktion`.
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        kennung = _UUID(beleg_id)
    except ValueError as fehler:
        raise HTTPException(422, "Ungültige Beleg-Kennung.") from fehler
    try:
        return beleg_vorschlag.buchungsvorschlag(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            beleg_id=kennung,
        )
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(404, str(fehler)) from fehler


class BelegWegEingabe(BaseModel):
    # Der Grund ist Pflicht. Ein Beleg, der ohne Begruendung aus dem
    # Arbeitsvorrat verschwindet, ist in drei Monaten nicht mehr erklaerbar.
    grund: str = Field(min_length=1, max_length=500)


@router.post("/beleg/{beleg_id}/verwerfen")
def beleg_verwerfen(
    beleg_id: str,
    daten: BelegWegEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Nimmt den Beleg aus dem Belegeingang, ohne ihn anzutasten."""
    _csrf_verlangen(anfrage)
    kennung = _beleg_kennung(beleg_id, benutzer)
    try:
        belege_dienst.verwerfen(
            db,
            mandant_id=benutzer.mandant_id,
            beleg_id=kennung,
            grund=daten.grund,
            benutzer_id=benutzer.id,
        )
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {"status": "verworfen"}


@router.post("/beleg/{beleg_id}/zurueckholen")
def beleg_zurueckholen(
    beleg_id: str,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Holt einen verworfenen Beleg in den Eingang zurueck."""
    _csrf_verlangen(anfrage)
    kennung = _beleg_kennung(beleg_id, benutzer)
    try:
        belege_dienst.verwerfen_zuruecknehmen(
            db,
            mandant_id=benutzer.mandant_id,
            beleg_id=kennung,
            benutzer_id=benutzer.id,
        )
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    return {"status": "im_eingang"}


@router.delete("/beleg/{beleg_id}")
def beleg_loeschen(
    beleg_id: str,
    anfrage: Request,
    grund: str,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Loescht einen Fehlupload endgueltig — nur, wenn er nichts belegt.

    Der Grund steht in der Adresse und nicht im Rumpf: DELETE mit Rumpf ist
    zwar erlaubt, aber nicht ueberall zuverlaessig unterstuetzt, und der
    Grund ist eine kurze Angabe.

    Ob der Beleg geloescht werden darf, entscheidet der Trigger aus Migration
    0029 — nicht diese Funktion. Zeigt eine Aufzeichnung auf ihn, kommt seine
    Ablehnung als 409 zurueck, im Wortlaut, in dem sie geschrieben ist.
    """
    _csrf_verlangen(anfrage)
    kennung = _beleg_kennung(beleg_id, benutzer)
    if not (grund or "").strip():
        raise HTTPException(422, "Bitte einen Grund angeben.")
    try:
        belege_dienst.endgueltig_loeschen(
            db,
            mandant_id=benutzer.mandant_id,
            beleg_id=kennung,
            grund=grund,
            benutzer_id=benutzer.id,
        )
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        # 409 und nicht 422: Die Eingabe ist in Ordnung, der Zustand steht
        # entgegen — der Beleg gehoert zu einer Aufzeichnung.
        raise HTTPException(409, str(fehler)) from fehler
    return {"status": "geloescht"}


def _beleg_kennung(beleg_id: str, benutzer: auth_dienst.Benutzer) -> _UUID:
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        return _UUID(beleg_id)
    except ValueError as fehler:
        raise HTTPException(422, "Ungültige Beleg-Kennung.") from fehler


# ---------------------------------------------------------------------------
# Umsatzsteuer-Voranmeldung
# ---------------------------------------------------------------------------
@router.get("/bwa")
def bwa(
    jahr: int,
    monat: int,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Betriebswirtschaftliche Auswertung für einen Monat.

    Vier Vergleichsspalten: der Monat selbst, das Jahr bis einschließlich
    dieses Monats (kumuliert), der Vormonat und derselbe Monat im Vorjahr.
    Vormonat und Vorjahr bleiben leer, solange es den jeweiligen Zeitraum
    noch nicht gibt — eine Null wäre dort eine Falschaussage. Im Januar ist
    der Vormonat der Dezember des Vorjahres.
    """
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    if not 1 <= monat <= 12:
        raise HTTPException(422, "Der Monat muss zwischen 1 und 12 liegen.")
    try:
        a = bwa_dienst.bwa(db, mandant_id=benutzer.mandant_id, jahr=jahr, monat=monat)
    except ValueError as fehler:
        raise HTTPException(422, str(fehler)) from fehler

    return {
        "zeitraum": a.zeitraum,
        "zeilen": [
            {
                "schluessel": z.schluessel,
                "bezeichnung": z.bezeichnung,
                "ist_summe": z.ist_summe,
                "art": z.art,
                "periode": str(z.periode),
                "kumuliert": str(z.kumuliert),
                "vormonat": None if z.vormonat is None else str(z.vormonat),
                "vorjahr": None if z.vorjahr is None else str(z.vorjahr),
                "quote": None if z.quote is None else str(z.quote),
                "erlaeuterung": z.erlaeuterung,
                "verifiziert": z.verifiziert,
            }
            for z in a.zeilen
        ],
        "nicht_zugeordnet": a.nicht_zugeordnet,
        "hinweise": a.hinweise,
        "gliederung_verifiziert": a.gliederung_verifiziert,
    }


@router.get("/ustva")
def ustva(
    jahr: int,
    monat: int | None = None,
    quartal: int | None = None,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Vorschau der Umsatzsteuer-Voranmeldung für einen Zeitraum.

    Erzeugt eine Aufstellung zum Abschreiben, keine Übermittlung. Der
    Direktversand über ELSTER kommt nach dem Sprint-Plan erst in MVP1.
    """
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        return ustva_dienst.berechnen(db, benutzer.mandant_id, jahr, monat, quartal)
    except ustva_dienst.UStVAFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


# ---------------------------------------------------------------------------
# Bankimport (B1, B3, B5)
#
# Kein hinterlegtes Bankformat: Die Spaltenzuordnung wird aus den
# Ueberschriften der Datei vorgeschlagen und vom Menschen bestaetigt. Sie
# entscheidet, ob ein Betrag Einnahme oder Ausgabe ist — so etwas wird nicht
# geraten.
# ---------------------------------------------------------------------------
@router.post("/bank/analyse")
async def bank_analyse(
    anfrage: Request,
    datei: UploadFile = File(...),
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    _: Session = Depends(hole_db),
) -> dict:
    """Liest die Datei, ohne etwas zu speichern.

    Antwortet auf die Frage, die vor jedem Import steht: Was steht da drin, und
    habe ich die Spalten richtig verstanden?
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    inhalt = await datei.read()
    try:
        return bank_dienst.analysieren(inhalt)
    except bank_dienst.BankFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.post("/bank/import", status_code=status.HTTP_201_CREATED)
async def bank_import(
    anfrage: Request,
    datei: UploadFile = File(...),
    zuordnung: str = Form(...),
    sachkonto_nr: str = Form("1200"),
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Liest die Umsätze in die Staging-Tabelle — noch keine Buchungen."""
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        gelesen = json.loads(zuordnung)
    except json.JSONDecodeError as fehler:
        raise HTTPException(422, "Die Spaltenzuordnung ist nicht lesbar.") from fehler
    if not isinstance(gelesen, dict):
        raise HTTPException(422, "Die Spaltenzuordnung muss ein Objekt sein.")

    inhalt = await datei.read()
    try:
        return bank_dienst.importieren(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            inhalt=inhalt,
            dateiname=datei.filename or "umsaetze.csv",
            zuordnung={k: (v or None) for k, v in gelesen.items()},
            sachkonto_nr=sachkonto_nr,
        )
    except bank_dienst.BankFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.get("/bank/umsaetze")
def bank_umsaetze(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Die offenen Umsätze, der Stand und die letzten Einlesevorgänge."""
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    offene = bank_dienst.offene(db, benutzer.mandant_id)
    regeln = regel_dienst.vorschlaege(db, benutzer.mandant_id, offene)
    return {
        "offene": [
            {
                **o,
                "vorschlag": bank_dienst.vorschlag(o),
                # Nur ein Vorschlag — gebucht wird erst nach Bestaetigung.
                "regel": r,
                "muster_vorschlag": regel_dienst.muster_vorschlagen(o["gegenpartei"]),
            }
            for o, r in zip(offene, regeln)
        ],
        "stand": bank_dienst.stand(db, benutzer.mandant_id),
        "importe": bank_dienst.importe(db, benutzer.mandant_id),
        "regeln": regel_dienst.liste(db, benutzer.mandant_id),
    }


class RegelEingabe(BaseModel):
    muster: str = Field(min_length=3, max_length=200)
    richtung: str = Field(pattern="^(AUSGABE|EINNAHME)$")
    aktion: str = Field(pattern="^(KATEGORIE|ABLEGEN)$")
    kategorie_schluessel: str | None = Field(default=None, max_length=100)
    steuerschluessel: str | None = Field(default=None, max_length=10)
    grund: str | None = Field(default=None, max_length=500)


@router.post("/bank/regel", status_code=status.HTTP_201_CREATED)
def bank_regel_anlegen(
    eingabe: RegelEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Merkt sich eine Zuordnung als Vorschlag fuer kuenftige Umsaetze."""
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        return regel_dienst.anlegen(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            **eingabe.model_dump(),
        )
    except regel_dienst.RegelFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.post("/bank/regel/{regel_id}/deaktivieren")
def bank_regel_deaktivieren(
    regel_id: str,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        regel_dienst.deaktivieren(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            regel_id=_UUID(regel_id),
        )
    except regel_dienst.RegelFehler as fehler:
        raise HTTPException(409, str(fehler)) from fehler
    except ValueError as fehler:
        raise HTTPException(422, "Ungültige Kennung.") from fehler
    return {"deaktiviert": True}


class IgnorierenEingabe(BaseModel):
    grund: str = Field(min_length=3, max_length=500)


@router.post("/bank/umsatz/{umsatz_id}/ignorieren")
def bank_umsatz_ignorieren(
    umsatz_id: str,
    eingabe: IgnorierenEingabe,
    anfrage: Request,
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Legt einen Umsatz weg, ohne ihn zu buchen — mit Grund.

    Der häufigste Fall ist die private Zahlung vom Geschäftskonto (§ 12 Nr. 1
    EStG). Ohne diesen Weg bliebe sie für immer als offener Posten stehen, und
    irgendwann sieht niemand mehr auf die Liste.
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")
    try:
        return bank_dienst.ignorieren(
            db,
            mandant_id=benutzer.mandant_id,
            benutzer_id=benutzer.id,
            umsatz_id=_UUID(umsatz_id),
            grund=eingabe.grund,
        )
    except bank_dienst.BankFehler as fehler:
        raise HTTPException(409, str(fehler)) from fehler
    except ValueError as fehler:
        raise HTTPException(422, "Ungültige Kennung.") from fehler


# ---------------------------------------------------------------------------
# E-Rechnung (§ 14 Abs. 1 S. 2 UStG — Empfangspflicht seit 01.01.2025)
# ---------------------------------------------------------------------------
@router.post("/erechnung", status_code=status.HTTP_201_CREATED)
async def erechnung_einlesen(
    anfrage: Request,
    datei: UploadFile = File(...),
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict:
    """Nimmt eine E-Rechnung entgegen und liefert einen Buchungsvorschlag.

    Bucht NICHT. Eine Rechnung ist maschinenlesbar, aber deshalb nicht
    automatisch richtig kontiert — und Buchungen sind unveränderbar. Der
    Vorschlag geht an den Menschen, der ihn ergänzt und bestätigt.
    """
    _csrf_verlangen(anfrage)
    if not benutzer.mandant_id:
        raise HTTPException(409, "Für dieses Konto ist noch kein Mandant angelegt.")

    inhalt = await datei.read()
    try:
        v = erech_dienst.verarbeiten(
            db,
            mandant_id=benutzer.mandant_id,
            inhalt=inhalt,
            dateiname=datei.filename or "rechnung.xml",
        )
    except erechnung_parser.ERechnungFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler
    except dienst.BuchungsFehler as fehler:
        raise HTTPException(409, str(fehler)) from fehler

    return {
        "erech_id": str(v.erech_id),
        "beleg_id": str(v.beleg_id),
        "ist_erechnung": v.ist_erechnung,
        "begruendung": v.begruendung,
        "rechnungsnummer": v.rechnungsnummer,
        "rechnungsdatum": v.rechnungsdatum,
        "buchungsdatum": v.buchungsdatum,
        "verkaeufer": v.verkaeufer,
        "betrag_brutto": v.betrag_brutto,
        # Je Steuersatz der Rechnung eine Zeile (S2.4). Das Konto fehlt in
        # jeder davon mit Absicht — es steht in keinem E-Rechnungsformat.
        "zeilen": [
            {
                "soll_haben": z.soll_haben,
                "betrag": z.betrag,
                "bemessung": z.bemessung,
                "steuerbetrag": z.steuerbetrag,
                "satz": z.satz,
                "kategorie": z.kategorie,
                "steuerschluessel": z.steuerschluessel,
                "steuerschluessel_bezeichnung": z.steuerschluessel_bezeichnung,
                "bezeichnung": z.bezeichnung,
            }
            for z in v.zeilen
        ],
        "gegenkonto": v.gegenkonto,
        "gegenkonto_seite": v.gegenkonto_seite,
        "gegenkonto_betrag": v.gegenkonto_betrag,
        "buchungstext": v.buchungstext,
        "warnungen": v.warnungen,
        "fehlende_felder": v.fehlende_felder,
    }


@router.get("/erechnungen")
def erechnungen_offen(
    benutzer: auth_dienst.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Eingelesene, aber noch nicht gebuchte E-Rechnungen."""
    if not benutzer.mandant_id:
        return []
    return erech_dienst.offene_rechnungen(db, benutzer.mandant_id)

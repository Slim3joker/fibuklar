"""HTTP-Schnittstelle fuer Agenten: Belege einliefern, Vorschlaege ablegen,
und — mit den Rechten aus 0044 (AGENT-02) — lesen, buchen, stornieren.

Fuer Programme, nicht fuer Menschen — der Transport-Job aus Paperless (Plan
Block D), Bots, die einen Buchungsvorschlag machen, und ein Buchhaltungs-
Agent, der im Auftrag des Inhabers bucht. Beschrieben in docs/AGENT_API.md.

ANMELDUNG NUR PER BEARER-TOKEN

`Authorization: Bearer fka_…` und sonst nichts. Ein Sitzungscookie wird hier
nicht gelesen, auch nicht ersatzweise: Waere es so, koennte jede Webseite im
Browser eines angemeldeten Nutzers die Agent-Routen aufrufen, und das
Cookie braeuchte wieder CSRF-Schutz. Ohne Cookie gibt es keinen
browsergetragenen Angriffsweg, deshalb hat dieser Router keine CSRF-Pruefung.
Umgekehrt nehmen die uebrigen Routen kein Bearer-Token an (`api/auth.
aktueller_benutzer` liest nur das Cookie).

Jede Ablehnung der Anmeldung sieht gleich aus — 401, `WWW-Authenticate:
Bearer`, derselbe Text —, ob das Token fehlt, unbekannt, abgelaufen oder
widerrufen ist. Fehlt nur ein Recht, kommt 403.

DER MANDANT KOMMT AUS DEM TOKEN

Keine Anfrage hat ein Mandantenfeld. Jede Abfrage nimmt `zugang.mandant_id`.
Ein fremder Beleg ist hier „nicht vorhanden" (404), nicht „verboten" (403) —
sonst liesse sich abfragen, welche Beleg-IDs es anderswo gibt.

WAS ES HIER NICHT GIBT

Loeschen, Verwerfen, Freigeben, Abschluss. Nicht als Recht und nicht als
Route — `tests/test_api_agent.py` prueft das an der Routentabelle.

Buchen und Stornieren gibt es seit AGENT-02, aber nur fuer einen Zugang, dem
diese Rechte beim Ausstellen ausdruecklich gegeben wurden. Gebucht wird ueber
denselben Dienst wie in der Maske (`buchen.buchen_zeilen`), storniert ueber
denselben wie dort (`storno.stornieren`) — kein zweiter Weg in die
unveraenderbare Tabelle. Was der Agent tut, steht zusaetzlich mit seiner
Kennung im audit_log.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi import Path as PfadParameter
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.buchen import _betrag, _plausibles_datum
from app.core import http as h
from app.core.db import hole_db
from app.ki import vorschlaege, werkzeuge
from app.services import agent_zugang as zugang_dienst
from app.services import bank as bank_dienst
from app.services import beleg_herkunft as herkunft_dienst
from app.services import beleg_vorschlag
from app.services import belege as belege_dienst
from app.services import buchen as buch_dienst
from app.services import storno as storno_dienst

router = APIRouter(prefix="/api/agent", tags=["Agent"])

Quelle = Literal["GMAIL", "SCAN", "TELEGRAM", "MIGRATION"]

# Eine Datei darf 20 MB haben (`belege.MAX_BYTES`); die Grenze der Anfrage
# liegt 1 MB darueber, fuer den Rahmen des Formulars. Darueber wird gar nicht
# erst gelesen.
ANFRAGE_GRENZE = belege_dienst.MAX_BYTES + 1024 * 1024

ABGEWIESEN = (
    "Agent-Zugang fehlt, ist unbekannt, abgelaufen oder widerrufen. Erwartet "
    "wird die Kopfzeile Authorization: Bearer <Token>."
)

_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="AgentToken",
    description="Token eines Agent-Zugangs (fka_…), ausgestellt mit "
    "app/wartung/agent_zugang.py. Nie ein Sitzungscookie.",
)


def _abgewiesen() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=ABGEWIESEN,
        headers={"WWW-Authenticate": "Bearer"},
    )


def agent_zugang_pruefen(
    anmeldung: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Session = Depends(hole_db),
) -> zugang_dienst.AgentZugang:
    """Liest ausschliesslich `Authorization: Bearer`. Nie ein Cookie."""
    if anmeldung is None or anmeldung.scheme.lower() != "bearer":
        raise _abgewiesen()
    zugang = zugang_dienst.aufloesen(db, anmeldung.credentials)
    if zugang is None:
        raise _abgewiesen()
    return zugang


def _recht(recht: str):
    """Abhaengigkeit: gueltiger Zugang MIT diesem Recht."""

    def pruefen(
        zugang: zugang_dienst.AgentZugang = Depends(agent_zugang_pruefen),
    ) -> zugang_dienst.AgentZugang:
        if recht not in zugang.rechte:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Diesem Agent-Zugang fehlt das Recht {recht}.",
            )
        return zugang

    return pruefen


darf_belege = _recht("BELEG_ANLEGEN")
darf_vorschlagen = _recht("VORSCHLAG_SCHREIBEN")
darf_lesen = _recht("LESEN")
darf_buchen = _recht("BUCHEN")
darf_stornieren = _recht("STORNIEREN")


# ---------------------------------------------------------------------------
# Antwortmodelle — der Vertrag in der OpenAPI
# ---------------------------------------------------------------------------
class AgentBelegAntwort(BaseModel):
    beleg_id: str
    datei_hash: str
    bereits_vorhanden: bool = Field(
        description="true: Diese Datei lag schon im Mandanten (Antwort 200)."
    )
    herkunft_neu: bool = Field(
        description="true: Dieser Weg (quelle, quelle_ref) wurde neu vermerkt."
    )
    verworfen: bool = Field(
        description="true: Der Beleg ist in fibuklar aussortiert und bleibt es."
    )
    gebucht: bool = Field(description="true: Eine nicht stornierte Buchung haengt daran.")
    lesart_status: str | None = Field(
        description="Status der juengsten Lesart (GELESEN, NICHTS_GEFUNDEN, "
        "FEHLGESCHLAGEN — Migration 0021) oder null, wenn nie gelesen."
    )


class AgentHerkunft(BaseModel):
    quelle: str
    quelle_ref: str
    paperless_id: int | None
    empfangen_am: str | None
    erfasst_am: str


class AgentBelegStand(BaseModel):
    beleg_id: str
    datei_hash: str
    typ: str
    erfasst_am: str
    verworfen: bool
    gebucht: bool
    lesart_status: str | None
    herkunft: list[AgentHerkunft]


class AgentKontoVorschlag(BaseModel):
    """Was fibuklar selbst aus dem Beleg liest und vorschlagen wuerde."""

    beleg: dict[str, Any]
    konto: dict[str, Any] | None
    konto_grund: str | None
    vermutung: dict[str, Any] | None
    offener_vorschlag_id: str | None = Field(
        description="Ein schon offener Vorschlag zu diesem Beleg, falls es einen gibt."
    )


class AgentVorschlagAntwort(BaseModel):
    vorschlag_id: str
    bereits_vorhanden: bool = Field(
        description="true: Zu diesem Beleg lag schon ein offener Vorschlag; der "
        "neue Inhalt wurde NICHT gespeichert (Antwort 200)."
    )
    gebucht: Literal[False] = False
    ausgeglichen: bool
    warnungen: list[str]
    vorbehalte: list[str]


# ---------------------------------------------------------------------------
# Eingaben
# ---------------------------------------------------------------------------
class _BelegFelder(BaseModel):
    """Die Textfelder des Formulars. `datei` kommt getrennt."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    quelle: Quelle
    quelle_ref: str = Field(min_length=1, max_length=300)
    paperless_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    # Mit Zeitzone. Ohne waere „09:00" je nach Server eine andere Stunde.
    empfangen_am: AwareDatetime | None = None
    datei_hash: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")


_FORMULARFELDER = tuple(_BelegFelder.model_fields)

# Weil das Formular von Hand gelesen wird (siehe `beleg_einliefern`), steht
# es hier ausdruecklich fuer die OpenAPI.
_FORMULAR_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["datei", "quelle", "quelle_ref"],
                    "properties": {
                        "datei": {
                            "type": "string",
                            "format": "binary",
                            "description": "PDF, JPEG oder PNG, hoechstens 20 MB. "
                            "Bei Paperless die Originaldatei (?original=true).",
                        },
                        "quelle": {"type": "string", "enum": list(Quelle.__args__)},
                        "quelle_ref": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 300,
                            "description": "Kennung bei der Quelle, z. B. Message-ID.",
                        },
                        "paperless_id": {"type": "integer", "minimum": 1},
                        "empfangen_am": {
                            "type": "string",
                            "format": "date-time",
                            "description": "Mit Zeitzone, z. B. 2026-10-17T09:12:00+02:00.",
                        },
                        "datei_hash": {
                            "type": "string",
                            "pattern": "^[0-9a-fA-F]{64}$",
                            "description": "SHA-256 der Datei. Weicht er ab: 422.",
                        },
                    },
                }
            }
        },
    }
}


def _eingabefehler(maengel: list[dict]) -> RequestValidationError:
    """Fehler in der Form, die `main.eingabefehler` erwartet: Ort mit
    vorangestelltem "body", wie FastAPI ihn selbst bildet. Der Handler dort
    gibt nur die Feldnamen zurueck, nie die eingegebenen Werte."""
    return RequestValidationError(
        [{"type": e.get("type", "value_error"), "loc": ("body", *e.get("loc", ()))}
         for e in maengel]
    )


# ---------------------------------------------------------------------------
# Belege
# ---------------------------------------------------------------------------
@router.post(
    "/belege",
    response_model=AgentBelegAntwort,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": AgentBelegAntwort, "description": "Datei lag schon vor."},
        401: {"description": "Kein gueltiges Token."},
        403: {"description": "Recht BELEG_ANLEGEN fehlt."},
        409: {"description": "Paperless-ID gehoert schon zu einer anderen Datei."},
        413: {"description": "Anfrage groesser als 21 MB."},
        422: {"description": "Eingabe ungueltig, Dateityp nicht erlaubt, Hash falsch."},
        503: {"description": "Belegarchiv nicht erreichbar."},
    },
    openapi_extra=_FORMULAR_OPENAPI,
)
async def beleg_einliefern(
    anfrage: Request,
    antwort: Response,
    zugang: zugang_dienst.AgentZugang = Depends(darf_belege),
    db: Session = Depends(hole_db),
) -> AgentBelegAntwort:
    """Liefert einen Beleg ein. Wiederholbar: dieselbe Datei → dieselbe `beleg_id`.

    201, wenn der Beleg neu ist; 200, wenn die Datei in diesem Mandanten schon
    lag (`bereits_vorhanden`). Erkannt wird das am SHA-256 der Datei
    (`beleg.datei_hash`), nicht an der Mail-ID.

    Das Formular wird erst NACH der Anmeldung und der Groessenpruefung
    gelesen. Mit `File(...)`/`Form(...)` in der Signatur liest FastAPI den
    ganzen Rumpf, bevor die Anmeldung geprueft ist — ein unbekannter Absender
    koennte so 100 MB auf die Platte schreiben lassen, bevor er sein 401
    bekommt.
    """
    laenge = anfrage.headers.get("content-length", "")
    if laenge.isdigit() and int(laenge) > ANFRAGE_GRENZE:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Die Anfrage ist zu groß. Ein Beleg darf höchstens "
            f"{belege_dienst.MAX_BYTES // 1024 // 1024} MB haben.",
        )

    formular = await anfrage.form(max_files=1, max_fields=len(_FORMULARFELDER) + 4)
    try:
        # Ein Formularwert ist Text oder Datei. Geprueft wird „nicht Text"
        # statt der Klasse: Starlette legt Dateien als eigene UploadFile an,
        # nicht als die von FastAPI, und Starlette ist keine eigene
        # Abhaengigkeit dieses Projekts (tests/test_abhaengigkeiten.py).
        datei = formular.get("datei")
        ist_datei = datei is not None and not isinstance(datei, str)
        maengel: list[dict] = [] if ist_datei else [{"type": "missing", "loc": ("datei",)}]
        # Alle Textfelder, nicht nur die bekannten: `extra="forbid"` soll auch
        # hier greifen. Ein vertipptes `paperlessid` fiele sonst still weg,
        # und die Dublettenpruefung ueber die Paperless-ID mit ihm.
        rohfelder: dict[str, str] = {}
        for k, v in formular.multi_items():
            if k == "datei":
                continue
            if not isinstance(v, str):
                maengel.append({"type": "extra_forbidden", "loc": (k,)})
            elif v != "":
                rohfelder[k] = v
        felder: _BelegFelder | None = None
        try:
            felder = _BelegFelder.model_validate(rohfelder)
        except ValidationError as ungueltig:
            maengel += [dict(e) for e in ungueltig.errors()]
        if maengel or felder is None or not ist_datei:
            raise _eingabefehler(maengel)
        assert datei is not None and not isinstance(datei, str)

        inhalt = await datei.read()
        dateiname = datei.filename or "beleg"
    finally:
        # Starlette legt grosse Dateien in eine Zwischendatei. Liest FastAPI
        # das Formular selbst, raeumt es sie weg; hier wird es von Hand gelesen.
        await formular.close()

    if felder.datei_hash and felder.datei_hash.lower() != hashlib.sha256(inhalt).hexdigest():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="datei_hash passt nicht zur Datei. Vermutlich kam eine andere "
            "Fassung an als die, deren Prüfsumme geschickt wurde (bei Paperless: "
            "?original=true). Nichts angelegt.",
        )

    try:
        ergebnis = await run_in_threadpool(
            herkunft_dienst.einliefern,
            db,
            zugang=zugang,
            inhalt=inhalt,
            dateiname=dateiname,
            quelle=felder.quelle,
            quelle_ref=felder.quelle_ref,
            paperless_id=felder.paperless_id,
            empfangen_am=felder.empfangen_am,
        )
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except herkunft_dienst.HerkunftKonflikt as fehler:
        raise HTTPException(409, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        # Dieselbe Antwort wie beim Upload ueber die Oberflaeche
        # (`api/buchen.beleg_hochladen`): falscher Typ, leer, zu gross → 422.
        raise HTTPException(422, str(fehler)) from fehler

    antwort.status_code = (
        status.HTTP_200_OK if ergebnis.bereits_vorhanden else status.HTTP_201_CREATED
    )
    return AgentBelegAntwort(
        beleg_id=str(ergebnis.beleg_id),
        datei_hash=ergebnis.datei_hash,
        bereits_vorhanden=ergebnis.bereits_vorhanden,
        herkunft_neu=ergebnis.herkunft_neu,
        verworfen=ergebnis.verworfen,
        gebucht=ergebnis.gebucht,
        lesart_status=ergebnis.lesart_status,
    )


@router.get(
    "/belege",
    response_model=list[AgentBelegStand],
    responses={404: {"description": "Kein Beleg zu dieser Angabe."}},
)
def belege_suchen(
    datei_hash: str | None = Query(default=None, pattern=r"^[0-9a-fA-F]{64}$"),
    quelle: Quelle | None = None,
    quelle_ref: str | None = Query(default=None, min_length=1, max_length=300),
    paperless_id: int | None = Query(default=None, ge=1, le=2_147_483_647),
    zugang: zugang_dienst.AgentZugang = Depends(darf_belege),
    db: Session = Depends(hole_db),
) -> list[AgentBelegStand]:
    """Gibt es diesen Beleg schon? Genau ein Merkmal: `datei_hash`, oder
    `quelle` mit `quelle_ref`, oder `paperless_id`. Eine Liste, weil eine
    Mail mehrere Belege tragen kann."""
    merkmale = [
        datei_hash is not None,
        quelle is not None or quelle_ref is not None,
        paperless_id is not None,
    ]
    if sum(merkmale) != 1 or (merkmale[1] and (quelle is None or quelle_ref is None)):
        raise HTTPException(
            422,
            "Genau ein Suchmerkmal angeben: datei_hash, oder quelle zusammen mit "
            "quelle_ref, oder paperless_id.",
        )
    treffer = herkunft_dienst.suchen(
        db,
        zugang.mandant_id,
        datei_hash=datei_hash,
        quelle=quelle,
        quelle_ref=quelle_ref,
        paperless_id=paperless_id,
    )
    if not treffer:
        raise HTTPException(404, "Kein Beleg zu dieser Angabe.")
    return [AgentBelegStand(**t) for t in treffer]


# ---------------------------------------------------------------------------
# Vorschlaege
# ---------------------------------------------------------------------------
def _beleg_fuer_agent(eintrag: dict) -> dict:
    """Der Eintrag aus dem Belegeingang, verkleinert auf das, was ein Bot zum
    Vorschlagen braucht.

    Nicht dabei: die Zuordnungen zur Einkommensteuer (private Posten mit
    Betrag und Bezeichnung, etwa Krankheitskosten) und der Freitext, mit dem
    ein Mensch den Beleg aussortiert hat. Beides braucht kein Bot, und was er
    nicht bekommt, kann er nicht weitertragen (Art. 5 Abs. 1 lit. c DSGVO).
    """
    return {
        "id": eintrag["id"],
        "typ": eintrag["typ"],
        "erfassungsart": eintrag["erfassungsart"],
        "erfasst_am": eintrag["erfasst_am"],
        "dateiname": eintrag["dateiname"],
        "gebucht": eintrag["gebucht"],
        "verworfen": eintrag["verworfen_grund"] is not None,
        "der_einkommensteuer_zugeordnet": bool(eintrag["einkommensteuer"]),
        "lesart": eintrag["lesart"],
        "aehnliche": [
            {"id": a["id"], "gebucht": a["gebucht"]} for a in eintrag["aehnliche"]
        ],
    }


@router.get(
    "/belege/{beleg_id}/vorschlag",
    response_model=AgentKontoVorschlag,
    responses={404: {"description": "Beleg gibt es in diesem Mandanten nicht."}},
)
def kontovorschlag_lesen(
    beleg_id: UUID,
    zugang: zugang_dienst.AgentZugang = Depends(darf_vorschlagen),
    db: Session = Depends(hole_db),
) -> AgentKontoVorschlag:
    """Lesart und Kontovorschlag von fibuklar selbst (wie die Buchungsmaske).

    Bucht nichts und legt keinen Vorschlag ab. Ist der Beleg noch nie
    gelesen, wird er dabei EINMAL gelesen (eine Zeile in `beleg_extraktion`);
    ein zweiter Aufruf liest nicht erneut. Die Oberflaeche nimmt dafuer POST
    (`/api/beleg/{id}/vorschlag`); hier GET, weil der Aufruf trotzdem
    idempotent ist und POST auf diesem Pfad das Ablegen eines Vorschlags ist.
    """
    if herkunft_dienst.stand(db, zugang.mandant_id, beleg_id) is None:
        raise HTTPException(404, "Diesen Beleg gibt es nicht.")
    try:
        v = beleg_vorschlag.buchungsvorschlag(
            db,
            mandant_id=zugang.mandant_id,
            benutzer_id=zugang.angelegt_von,
            beleg_id=beleg_id,
        )
    except belege_dienst.ArchivFehler as fehler:
        raise HTTPException(503, str(fehler)) from fehler
    except belege_dienst.BelegFehler as fehler:
        raise HTTPException(404, str(fehler)) from fehler
    offen = vorschlaege.offen_zum_beleg(db, zugang.mandant_id, beleg_id)
    return AgentKontoVorschlag(
        beleg=_beleg_fuer_agent(v["beleg"]),
        konto=v["konto"],
        konto_grund=v["konto_grund"],
        vermutung=v["vermutung"],
        offener_vorschlag_id=str(offen) if offen else None,
    )


class AgentZeile(BaseModel):
    """Eine Buchungszeile. Kein `steuersatz`: Auf diesem Weg zaehlt nur der
    Schluessel (9/8 Vorsteuer, 3/2 Umsatzsteuer …). Ein Satz wuerde sonst
    still verworfen, und die Buchung haette keine Steuer — deshalb
    `extra="forbid"` und 422 statt Schweigen."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    konto: str = Field(pattern=r"^\d{4,10}$")
    soll_haben: Literal["S", "H"]
    betrag: str = Field(min_length=1, max_length=30, description="Brutto, z. B. 119,00")
    # 20 statt 5 wie in der Maske: Die FK-Schluessel fuer § 13b und den
    # innergemeinschaftlichen Erwerb sind bis zu 13 Zeichen lang. Ob es einen
    # Schluessel gibt, prueft der Dienst gegen die Stammdaten.
    steuerschluessel: str | None = Field(default=None, min_length=1, max_length=20)


class AgentFundstelle(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    feld: str = Field(min_length=1, max_length=50, description="z. B. betrag_brutto")
    fundstelle: str = Field(min_length=1, max_length=300, description="Auszug vom Beleg")


class AgentVorschlagEingabe(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    datum: date = Field(description="Buchungsdatum")
    belegdatum: date | None = None
    leistungsdatum: date | None = None
    buchungstext: str = Field(min_length=1, max_length=500)
    zeilen: list[AgentZeile] = Field(min_length=1, max_length=100)
    konfidenz: int = Field(ge=0, le=100)
    begruendung: str = Field(min_length=1, max_length=2000)
    fundstellen: list[AgentFundstelle] = Field(default_factory=list, max_length=50)

    @field_validator("datum", "belegdatum", "leistungsdatum")
    @classmethod
    def _nicht_zu_weit_weg(cls, wert: date | None) -> date | None:
        return None if wert is None else _plausibles_datum(wert)


@router.post(
    "/belege/{beleg_id}/vorschlag",
    response_model=AgentVorschlagAntwort,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": AgentVorschlagAntwort, "description": "Offener Vorschlag lag schon vor."},
        404: {"description": "Beleg gibt es in diesem Mandanten nicht."},
        409: {"description": "Beleg ist schon gebucht oder aussortiert."},
        422: {"description": "Satz ungueltig, z. B. Steuer am Gegenkonto."},
    },
)
def vorschlag_ablegen(
    beleg_id: UUID,
    eingabe: AgentVorschlagEingabe,
    antwort: Response,
    zugang: zugang_dienst.AgentZugang = Depends(darf_vorschlagen),
    db: Session = Depends(hole_db),
) -> AgentVorschlagAntwort:
    """Legt einen Buchungsvorschlag zu diesem Beleg ab. Es wird NICHT gebucht.

    Der Vorschlag erscheint in fibuklar unter „KI-Vorschläge“ (`/ki`) und wird
    dort von einem Menschen gebucht oder verworfen — die Freigabe nimmt den
    Beleg und seine Daten aus dem Vorschlag mit.
    """
    try:
        v, neu = werkzeuge.vorschlag_zum_beleg(
            db,
            zugang.mandant_id,
            beleg_id=beleg_id,
            agent_zugang_id=zugang.id,
            datum=eingabe.datum,
            belegdatum=eingabe.belegdatum,
            leistungsdatum=eingabe.leistungsdatum,
            zeilen=[z.model_dump(exclude_none=True) for z in eingabe.zeilen],
            buchungstext=eingabe.buchungstext,
            konfidenz=eingabe.konfidenz,
            begruendung=eingabe.begruendung,
            fundstellen=[f.model_dump() for f in eingabe.fundstellen],
        )
    except werkzeuge.BelegUnbekannt as fehler:
        raise HTTPException(404, str(fehler)) from fehler
    except werkzeuge.VorschlagKonflikt as fehler:
        raise HTTPException(409, str(fehler)) from fehler
    except werkzeuge.KIFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler

    antwort.status_code = status.HTTP_201_CREATED if neu else status.HTTP_200_OK
    return AgentVorschlagAntwort(
        vorschlag_id=v["id"],
        bereits_vorhanden=not neu,
        ausgeglichen=v["ausgeglichen"],
        warnungen=list(v["warnungen"]),
        vorbehalte=list(v["vorbehalte"]),
    )


# ---------------------------------------------------------------------------
# Lesen (Recht LESEN, AGENT-02)
# ---------------------------------------------------------------------------
@router.get("/journal")
def journal_lesen(
    grenze: int = Query(default=200, ge=1, le=2000),
    zugang: zugang_dienst.AgentZugang = Depends(darf_lesen),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Die juengsten Buchungen mit Positionen und Stornokennzeichen — dieselbe
    Liste wie in der Oberflaeche (`buchen.journal`), nur mit hoeherer Grenze:
    Wer einen Kontoauszug abgleicht, braucht das ganze Jahr."""
    return buch_dienst.journal(db, zugang.mandant_id, grenze)


@router.get("/saldenliste")
def saldenliste_lesen(
    jahr: int | None = Query(default=None, ge=2000, le=2100),
    zugang: zugang_dienst.AgentZugang = Depends(darf_lesen),
    db: Session = Depends(hole_db),
) -> dict:
    return storno_dienst.saldenliste(db, zugang.mandant_id, jahr)


@router.get(
    "/kontenblatt/{konto_nr}",
    responses={404: {"description": "Konto gibt es nicht."}},
)
def kontenblatt_lesen(
    konto_nr: str = PfadParameter(pattern=r"^\d{4,10}$"),
    jahr: int | None = Query(default=None, ge=2000, le=2100),
    zugang: zugang_dienst.AgentZugang = Depends(darf_lesen),
    db: Session = Depends(hole_db),
) -> dict:
    try:
        return storno_dienst.kontenblatt(db, zugang.mandant_id, konto_nr, jahr)
    except buch_dienst.BuchungsFehler as fehler:
        raise HTTPException(404, str(fehler)) from fehler


@router.get("/belege/offen")
def offene_belege_lesen(
    zugang: zugang_dienst.AgentZugang = Depends(darf_lesen),
    db: Session = Depends(hole_db),
) -> list[dict]:
    """Belege im Eingang ohne Buchung, mit dem, was sicher gelesen wurde
    (`werkzeuge.offene_belege`, derselbe Stand wie fuer die KI ueber MCP).

    Dazu nur, OB ein Beleg der Einkommensteuer zugeordnet ist — nicht wie: Ein
    privater Beleg ist fuer die Buchhaltung erledigt, auch ohne Buchung. Betrag
    und Bezeichnung des privaten Postens bekommt ein Agent nicht (siehe
    `_beleg_fuer_agent`).
    """
    privat = {
        e["id"] for e in beleg_vorschlag.liste(db, zugang.mandant_id) if e["einkommensteuer"]
    }
    return [
        dict(b, der_einkommensteuer_zugeordnet=b["beleg_id"] in privat)
        for b in werkzeuge.offene_belege(db, zugang.mandant_id)
    ]


# ---------------------------------------------------------------------------
# Buchen und Stornieren (Rechte BUCHEN, STORNIEREN — AGENT-02)
# ---------------------------------------------------------------------------
class AgentBuchungEingabe(BaseModel):
    """Ein Buchungssatz aus n Zeilen, wie in der Erfassungsmaske.

    Die Zeilen sind dieselben wie beim Vorschlag (`AgentZeile`): Brutto je
    Zeile, Steuer nur ueber den Schluessel, kein Satz.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    datum: date = Field(description="Buchungsdatum")
    belegdatum: date | None = None
    leistungsdatum: date | None = None
    buchungstext: str = Field(min_length=1, max_length=500)
    zeilen: list[AgentZeile] = Field(min_length=2, max_length=100)
    beleg_id: UUID | None = Field(
        default=None, description="Beleg aus dem Belegeingang dieses Mandanten."
    )
    bank_umsatz_id: UUID | None = Field(
        default=None,
        description="Offener Bankumsatz, aus dem die Buchung entsteht. Er gilt "
        "danach als gebucht.",
    )
    idempotenz_schluessel: str | None = Field(
        default=None,
        min_length=8,
        max_length=100,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="Frei gewaehlte Kennung dieses Vorgangs. Kommt derselbe "
        "Schluessel von diesem Zugang noch einmal, wird nicht neu gebucht, "
        "sondern die erste Buchung zurueckgegeben (200).",
    )

    @field_validator("datum", "belegdatum", "leistungsdatum")
    @classmethod
    def _nicht_zu_weit_weg(cls, wert: date | None) -> date | None:
        return None if wert is None else _plausibles_datum(wert)


class AgentVorschauEingabe(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    datum: date
    zeilen: list[AgentZeile] = Field(min_length=1, max_length=100)
    beleg_id: UUID | None = None

    @field_validator("datum")
    @classmethod
    def _nicht_zu_weit_weg(cls, wert: date) -> date:
        return _plausibles_datum(wert)


class AgentBuchungAntwort(BaseModel):
    buchung_id: str
    beleg_nr: int
    bereits_vorhanden: bool = Field(
        description="true: Zu diesem idempotenz_schluessel gab es schon eine "
        "Buchung; es wurde nichts Neues gebucht (Antwort 200)."
    )
    warnungen: list[str]


class AgentStornoEingabe(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    grund: str = Field(min_length=3, max_length=500)


class AgentStornoAntwort(BaseModel):
    storno_id: str
    beleg_nr: int


def _zeilen(zeilen: list[AgentZeile]) -> list[buch_dienst.ZeileEingabe]:
    return [
        buch_dienst.ZeileEingabe(
            konto_nr=z.konto,
            soll_haben=z.soll_haben,
            betrag=_betrag(z.betrag),
            steuerschluessel=z.steuerschluessel,
        )
        for z in zeilen
    ]


def _protokoll(
    db: Session,
    zugang: zugang_dienst.AgentZugang,
    aktion: str,
    buchung_id: UUID,
    ip: str | None,
    zusatz: dict[str, str | None],
) -> None:
    """Wer gebucht hat, gehoert zur Buchung (§ 145 Abs. 1 S. 2 AO).

    `buchung.created_by` ist der Mensch, der den Zugang ausgestellt hat — so
    steht es auch an den Belegen des Bots. Welcher Agent es war, steht hier,
    neben dem Eintrag, den der Buchungsdienst selbst schreibt.
    """
    payload = {"agent_zugang_id": str(zugang.id), "agent": zugang.bezeichnung}
    payload.update({k: v for k, v in zusatz.items() if v is not None})
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, ip, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, :ip, :a, 'BUCHUNG', :o, CAST(:p AS JSONB))"
        ),
        {
            "m": zugang.mandant_id,
            "u": zugang.angelegt_von,
            "ip": ip,
            "a": aktion,
            "o": buchung_id,
            "p": json.dumps(payload, ensure_ascii=False),
        },
    )


def _beleg_nr(db: Session, buchung_id: UUID) -> int:
    return db.execute(
        text("SELECT beleg_nr FROM buchung WHERE id = :b"), {"b": buchung_id}
    ).scalar_one()


@router.post("/buchungen/vorschau")
def buchung_vorschau(
    eingabe: AgentVorschauEingabe,
    zugang: zugang_dienst.AgentZugang = Depends(darf_buchen),
    db: Session = Depends(hole_db),
) -> dict:
    """Rechnet den Satz vor, ohne zu speichern — wie `/api/buchung/vorschau`.
    Ein Satz, der nicht aufgeht, ist hier kein Fehler, sondern steht mit
    seiner Differenz in der Antwort."""
    try:
        if eingabe.beleg_id is not None:
            # Die Vorschau vergleicht mit dem, was auf dem Beleg steht. Ein
            # fremder Beleg darf dabei nicht einmal gelesen werden.
            buch_dienst._beleg_pruefen(db, zugang.mandant_id, eingabe.beleg_id)
        return buch_dienst.vorschau_zeilen(
            db,
            zeilen=_zeilen(eingabe.zeilen),
            datum=eingabe.datum,
            mandant_id=zugang.mandant_id,
            beleg_id=eingabe.beleg_id,
        )
    except buch_dienst.BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler


@router.post(
    "/buchungen",
    response_model=AgentBuchungAntwort,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": AgentBuchungAntwort, "description": "Schluessel schon gebucht."},
        403: {"description": "Recht BUCHEN fehlt."},
        409: {"description": "Bankumsatz ist nicht mehr offen."},
        422: {"description": "Satz geht nicht auf, Konto/Schluessel unbekannt, "
              "fremder Beleg."},
    },
)
def buchung_anlegen(
    eingabe: AgentBuchungEingabe,
    anfrage: Request,
    antwort: Response,
    zugang: zugang_dienst.AgentZugang = Depends(darf_buchen),
    db: Session = Depends(hole_db),
) -> AgentBuchungAntwort:
    """Bucht. Danach ist die Buchung unveraenderbar; korrigiert wird per Storno.

    Gerechnet und geschrieben wird in `buchen.buchen_zeilen`, wie in der
    Maske: Ausgleich, Steuerschluessel zum Datum, Kleinunternehmer-Sperre,
    Belegnummer, Hash-Kette. Die Warnungen kommen mit zurueck — ein Agent
    soll sie sehen und weitergeben, nicht nur ein Mensch in der Vorschau.
    """
    schluessel = eingabe.idempotenz_schluessel
    if schluessel:
        # Zwei gleichzeitige Anfragen mit demselben Schluessel: Die zweite
        # wartet hier, bis die erste fertig ist, und findet dann deren Buchung.
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"agent-buchung:{zugang.id}:{schluessel}"},
        )
        vorher = db.execute(
            text(
                "SELECT b.id, b.beleg_nr FROM audit_log a"
                "  JOIN buchung b ON b.id = a.objekt_id"
                " WHERE a.aktion = 'AGENT_BUCHUNG' AND a.mandant_id = :m"
                "   AND a.payload->>'agent_zugang_id' = :z"
                "   AND a.payload->>'idempotenz' = :k"
                " LIMIT 1"
            ),
            {"m": zugang.mandant_id, "z": str(zugang.id), "k": schluessel},
        ).first()
        if vorher is not None:
            antwort.status_code = status.HTTP_200_OK
            return AgentBuchungAntwort(
                buchung_id=str(vorher.id),
                beleg_nr=vorher.beleg_nr,
                bereits_vorhanden=True,
                warnungen=[],
            )

    ip = h.absender_ip(anfrage)
    try:
        ergebnis = buch_dienst.buchen_zeilen(
            db,
            mandant_id=zugang.mandant_id,
            benutzer_id=zugang.angelegt_von,
            zeilen=_zeilen(eingabe.zeilen),
            datum=eingabe.datum,
            buchungstext=eingabe.buchungstext,
            belegdatum=eingabe.belegdatum,
            leistungsdatum=eingabe.leistungsdatum,
            beleg_id=eingabe.beleg_id,
            ip=ip,
        )
    except buch_dienst.BuchungsFehler as fehler:
        raise HTTPException(422, str(fehler)) from fehler

    if eingabe.bank_umsatz_id:
        try:
            bank_dienst.als_gebucht_vermerken(
                db,
                mandant_id=zugang.mandant_id,
                umsatz_id=eingabe.bank_umsatz_id,
                buchung_id=ergebnis.buchung_id,
            )
        except bank_dienst.BankFehler as fehler:
            # Die Ausnahme rollt die ganze Anfrage zurueck, die Buchung mit.
            raise HTTPException(409, str(fehler)) from fehler

    _protokoll(
        db,
        zugang,
        "AGENT_BUCHUNG",
        ergebnis.buchung_id,
        ip,
        {
            "idempotenz": schluessel,
            "bank_umsatz_id": str(eingabe.bank_umsatz_id) if eingabe.bank_umsatz_id else None,
        },
    )
    return AgentBuchungAntwort(
        buchung_id=str(ergebnis.buchung_id),
        beleg_nr=_beleg_nr(db, ergebnis.buchung_id),
        bereits_vorhanden=False,
        warnungen=list(ergebnis.warnungen),
    )


@router.post(
    "/buchungen/{buchung_id}/storno",
    response_model=AgentStornoAntwort,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {"description": "Recht STORNIEREN fehlt."},
        404: {"description": "Buchung gibt es in diesem Mandanten nicht."},
        409: {"description": "Schon storniert, oder selbst ein Storno."},
    },
)
def buchung_stornieren(
    buchung_id: UUID,
    eingabe: AgentStornoEingabe,
    anfrage: Request,
    zugang: zugang_dienst.AgentZugang = Depends(darf_stornieren),
    db: Session = Depends(hole_db),
) -> AgentStornoAntwort:
    """Storniert durch Gegenbuchung auf heute (`storno.stornieren`).

    Eine fremde Buchung ist hier „nicht vorhanden“ (404), wie ein fremder
    Beleg. Ein zweites Storno derselben Buchung ist 409 — wiederholt ein
    Agent die Anfrage nach einem Zeitueberlauf, sieht er so, dass das erste
    angekommen ist, und es entsteht kein zweites.
    """
    eigene = db.execute(
        text("SELECT 1 FROM buchung WHERE id = :b AND mandant_id = :m"),
        {"b": buchung_id, "m": zugang.mandant_id},
    ).first()
    if not eigene:
        raise HTTPException(404, "Diese Buchung gibt es nicht.")

    ip = h.absender_ip(anfrage)
    try:
        storno_id = storno_dienst.stornieren(
            db,
            mandant_id=zugang.mandant_id,
            benutzer_id=zugang.angelegt_von,
            buchung_id=buchung_id,
            grund=eingabe.grund,
            ip=ip,
        )
    except ValueError as fehler:
        raise HTTPException(409, str(fehler)) from fehler

    _protokoll(
        db, zugang, "AGENT_STORNO", buchung_id, ip, {"storno_id": str(storno_id)}
    )
    return AgentStornoAntwort(storno_id=str(storno_id), beleg_nr=_beleg_nr(db, storno_id))

"""FastAPI-Anwendung.

Start in der Entwicklung:
    .venv/Scripts/python -m uvicorn app.main:app --reload --port 8400
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from app.api import agent as agent_api
from app.api import agent_zugaenge as agent_zugaenge_api
from app.api import auth as auth_api
from app.api import abschluss as abschluss_api
from app.api import abzug as abzug_api
from app.api import anlagen as anlagen_api
from app.api import buchen as buchen_api
from app.api import einkommensteuer as einkommensteuer_api
from app.api import ki as ki_api
from app.api import waehrung as waehrung_api
from app.api import wertabgabe as wertabgabe_api
from app.core import db
from app.core import demo as demo_modus
from app.core import http as h
from app.core.config import einstellungen

# Strukturierte Logs ohne personenbezogene Daten und ohne Betraege
# (SECURITY.md §4). Es werden nur IDs und Aktionen protokolliert.
structlog.configure(
    processors=[
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
)
log = structlog.get_logger()

app = FastAPI(
    title="FibuKlar",
    description="Buchhaltung fuer EUeR-Freelancer und Kleinunternehmer",
    version="0.1.0",
    # Die interaktive Dokumentation ist in Produktion abgeschaltet: Sie
    # beschreibt die gesamte Angriffsflaeche und gehoert nicht ins offene Netz.
    # docs_url bleibt None, weil /docs weiter unten selbst bereitgestellt wird —
    # mit lokalen Dateien statt eines CDN.
    docs_url=None,
    redoc_url=None,
    # Auch in der Demo aus: Sie steht im offenen Netz (siehe `core/demo.py`).
    openapi_url=(
        None
        if einstellungen().ist_produktion or einstellungen().ist_demo
        else "/openapi.json"
    ),
)

# Statische Dateien: aktuell nur die Oberflaeche der API-Dokumentation.
_STATIK = Path(__file__).parent / "static"
if _STATIK.exists():
    app.mount("/static", StaticFiles(directory=str(_STATIK)), name="static")


if not einstellungen().ist_produktion and not einstellungen().ist_demo:

    @app.get("/docs", include_in_schema=False)
    def api_dokumentation() -> HTMLResponse:
        """Interaktive API-Dokumentation mit LOKAL ausgelieferten Dateien.

        FastAPI laedt die Swagger-Oberflaeche standardmaessig von
        cdn.jsdelivr.net und das Symbol von fastapi.tiangolo.com. Das hat zwei
        Nachteile: Die strenge Content-Security-Policy dieser Anwendung
        blockiert fremde Quellen, sodass die Seite schlicht weiss bleibt — und
        jeder Aufruf wuerde die IP-Adresse des Betrachters an ein
        US-amerikanisches Netzwerk melden. Beides widerspricht der Vorgabe in
        docs/SECURITY.md und CLAUDE.md, keine fremden CDN einzubinden.

        Die beiden Dateien liegen deshalb unter app/static/swagger im Repository
        (swagger-ui-dist 5.17.14). Damit bleibt die CSP unangetastet.
        """
        return get_swagger_ui_html(
            openapi_url=app.openapi_url or "/openapi.json",
            title="FibuKlar — API",
            swagger_js_url="/static/swagger/swagger-ui-bundle.js",
            swagger_css_url="/static/swagger/swagger-ui.css",
            swagger_favicon_url="/static/swagger/favicon.svg",
        )


@app.on_event("startup")
def beim_start() -> None:
    einstellungen().geheimnisse_pruefen()
    # B-08: Verbindet die Anwendung als Eigentuemerin der Tabellen, laeuft der
    # Rechteentzug aus Migration 0013 ins Leere. In Produktion ist das ein
    # Startabbruch, in der Entwicklung eine Warnung.
    zu_weit = db.verbindungsrechte_pruefen(produktion=einstellungen().ist_produktion)
    # Wurde FELD_ENCRYPTION_KEY gewechselt, ohne dass umgeschluesselt wurde,
    # finden die Blindindizes ihre Bestandszeilen nicht mehr und die
    # Geschenk-Freigrenze rechnet still falsch (Migration 0027). In Produktion
    # ist das ein Startabbruch.
    schluessel = db.feldschluessel_pruefen(produktion=einstellungen().ist_produktion)
    # S0.8 woertlich: „Bricht der Test, startet die App nicht." Anders als die
    # beiden Pruefungen darueber ohne Abstufung nach Umgebung — dort fehlt
    # eine Haertung, hier waeren die Steuerstammdaten selbst falsch, und
    # daraus folgen falsche Voranmeldungen in jeder Umgebung.
    db.steuerschluessel_pruefen()
    log.info(
        "gestartet",
        umgebung=einstellungen().umgebung,
        # Keine Tabellennamen ins Log: Die Warnung steht ohnehin auf der
        # Konsole, und ein Log ist der falsche Ort fuer eine Schemalandkarte.
        rechte_zu_weit=len(zu_weit),
        feldschluessel=schluessel,
    )


@app.middleware("http")
async def demo_sperren(
    anfrage: Request, weiter: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Nur in der Demo: weist Uploads, Registrierung, regulaere Anmeldung und
    Agent-Zugang ab (`core/demo.py`). Steht VOR `kopfzeilen_und_fehler`, damit
    die Sicherheitskopfzeilen auch auf diese Abweisung kommen."""
    if einstellungen().ist_demo and demo_modus.demo_sperre(
        anfrage.url.path, anfrage.headers.get("content-type")
    ):
        return JSONResponse(
            status_code=403, content={"detail": demo_modus.MELDUNG}
        )
    return await weiter(anfrage)


@app.middleware("http")
async def kopfzeilen_und_fehler(
    anfrage: Request, weiter: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Setzt die Sicherheitskopfzeilen auf jede Antwort."""
    antwort = await weiter(anfrage)
    # Die Swagger-Oberflaeche baut ihre Initialisierung als Inline-Skript auf und
    # spritzt Stile zur Laufzeit ein. Beides verbietet die strenge Richtlinie der
    # Anwendung zu Recht. Statt sie global aufzuweichen, gilt fuer diesen einen
    # Entwicklungspfad eine eigene, klar abgegrenzte Fassung — in Produktion
    # existiert er gar nicht.
    nur_dokumentation = anfrage.url.path.startswith(("/docs", "/static/swagger"))
    # Die Belegdatei darf in einem Rahmen der eigenen Anwendung stehen, damit
    # man beim Buchen auf den Beleg sehen kann, ohne die Maske zu verlassen.
    # Bewusst eng: nur GET auf genau diesen Pfad, nicht die Belegliste und
    # nicht der Upload. Begruendung in `core/http.sicherheitskopfzeilen`.
    pfad = anfrage.url.path
    beleg_datei = (
        anfrage.method == "GET"
        and pfad.startswith("/api/beleg/")
        and pfad.count("/") == 3
    )
    h.sicherheitskopfzeilen(
        antwort, dokumentationsseite=nur_dokumentation, einbettbar=beleg_datei
    )
    return antwort


@app.exception_handler(SQLAlchemyError)
async def datenbankfehler(anfrage: Request, fehler: SQLAlchemyError) -> JSONResponse:
    """Datenbankfehler duerfen nie nach aussen dringen.

    Eine SQLAlchemy-Meldung enthaelt regelmaessig Tabellennamen, Spalten und
    Teile der Anweisung — fuer einen Angreifer eine Landkarte des Schemas.
    Nach aussen geht deshalb nur eine allgemeine Meldung, die Einzelheiten
    stehen im Serverprotokoll.
    """
    log.error("datenbankfehler", pfad=anfrage.url.path, fehlerart=type(fehler).__name__)
    return JSONResponse(
        status_code=500,
        content={"detail": "Interner Fehler. Der Vorgang wurde nicht gespeichert."},
    )


@app.exception_handler(RequestValidationError)
async def eingabefehler(anfrage: Request, fehler: RequestValidationError) -> JSONResponse:
    """Eingabefehler ohne Rueckgabe der eingegebenen Werte.

    Die Standardantwort von FastAPI spiegelt den Eingabewert zurueck — bei
    einem Anmeldeversuch waere das unter Umstaenden das Passwort, das dann
    in Proxy-Protokollen landet.
    """
    felder = [".".join(str(t) for t in f.get("loc", [])[1:]) for f in fehler.errors()]
    return JSONResponse(
        status_code=422,
        content={"detail": "Eingabe unvollstaendig oder ungueltig.", "felder": felder},
    )


app.include_router(auth_api.router)
app.include_router(buchen_api.router)
app.include_router(anlagen_api.router)

# Der Direkteinstieg fuer die Entwicklung wird in Produktion nicht eingehaengt.
# Nicht per `if` INNERHALB der Endpunkte, sondern hier: Was nicht eingehaengt
# ist, antwortet mit 404 und kann nicht durch einen spaeteren Fehler in einer
# Bedingung doch erreichbar werden. Die Begruendung steht in
# `api/entwicklung.py`; `config.geheimnisse_pruefen()` bricht zusaetzlich den
# Start ab, wenn die Variable in einer produktiven Umgebung gesetzt ist.
if not einstellungen().ist_produktion:
    from app.api import entwicklung as entwicklung_api

    app.include_router(entwicklung_api.router)
app.include_router(abschluss_api.router)
app.include_router(abzug_api.router)
app.include_router(einkommensteuer_api.router)
app.include_router(ki_api.router)
# Agent-Zugang (Migration 0041): nur Bearer-Token, nie das Sitzungscookie.
# Begruendung und die Liste dessen, was es dort bewusst nicht gibt, in
# `api/agent.py`.
app.include_router(agent_api.router)
# Verwaltung der Zugaenge durch den Menschen (Sitzung, AGENT-ZUGANG-UI-01).
app.include_router(agent_zugaenge_api.router)
app.include_router(wertabgabe_api.router)
app.include_router(waehrung_api.router)


@app.get("/api/gesundheit", tags=["Betrieb"])
def gesundheit() -> dict[str, str]:
    """Betriebsanzeige. Bewusst ohne Versions- oder Umgebungsangaben — solche
    Auskuenfte erleichtern die Auswahl passender Angriffe."""
    return {"status": "ok"}

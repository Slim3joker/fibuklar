"""FibuKlar als MCP-Server (stdio) — fuer Claude Desktop und andere Clients.

Slice 1 der KI-Buchungsoberflaeche: Der Nutzer verbindet SEINE KI mit
FibuKlar. FibuKlar braucht dafuer kein eigenes Modell und keinen Schluessel
bei einem Anbieter; es stellt nur Werkzeuge bereit, die lesen und
vorschlagen. Gebucht wird ueber diesen Weg nicht (siehe app/ki/werkzeuge.py).

Start:  python mcp_server.py   (aus backend/, mit .env daneben)
Client: docs/KI_MCP.md

Auf stdout laeuft das Protokoll. Alles, was die Anwendung sonst auf die
Konsole schreibt, geht deshalb hier auf stderr — ein einziges Log-Byte auf
stdout wuerde die Verbindung zerlegen.
"""
from __future__ import annotations

import logging
import sys

import structlog
from mcp.server.fastmcp import FastMCP

from app.core.db import db_sitzung
from app.ki import werkzeuge

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
structlog.configure(
    logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
)

server = FastMCP(
    "FibuKlar",
    instructions=(
        "FibuKlar ist eine deutsche EÜR-Buchhaltung (SKR03). Diese Werkzeuge "
        "LESEN Stammdaten, Belege und Auswertungen und RECHNEN Buchungssätze "
        "vor. Keines davon bucht. Ein Vorschlag wird vom Nutzer in FibuKlar "
        "freigegeben. Erfinde keine Kontonummern oder Steuerschlüssel: Nutze "
        "konten_suchen und kategorien, und gib jeden Vorbehalt aus der "
        "Antwort an den Nutzer weiter."
    ),
)


@server.tool()
def mandanten() -> list[dict]:
    """Alle Mandanten dieser FibuKlar-Installation (Name, Kontenrahmen,
    Gewinnermittlungsart). Der Server arbeitet auf dem Mandanten aus
    FIBUKLAR_MCP_MANDANT_ID oder, wenn es nur einen gibt, auf diesem."""
    with db_sitzung() as db:
        return werkzeuge.mandanten(db)


@server.tool()
def kategorien(jahr: int) -> dict:
    """Die Alltagssprache-Kategorien für ein Jahr: je Kategorie das Konto,
    der vorgeschlagene Steuerschlüssel und die Zeile der Anlage EÜR, mit
    Vorbehalt-Kennzeichen (verifiziert). Erster Anlaufpunkt, um einen
    Geschäftsvorfall einem Konto zuzuordnen."""
    with db_sitzung() as db:
        return werkzeuge.kategorien(db, werkzeuge.mandant_bestimmen(db), jahr)


@server.tool()
def konten_suchen(suchtext: str, grenze: int = 20) -> list[dict]:
    """Sucht im SKR03 nach Kontonummer (Präfix) oder Bezeichnung (Teiltext).
    Liefert Konto, Bezeichnung, Art und ob die Bezeichnung geprüft ist."""
    with db_sitzung() as db:
        return werkzeuge.konten_suchen(db, suchtext, grenze)


@server.tool()
def offene_belege() -> list[dict]:
    """Belege im Archiv ohne Buchung, mit sicher gelesenem Datum und Betrag.
    Was nicht sicher gelesen wurde, steht in nicht_sicher_gelesen und wird
    nicht geraten."""
    with db_sitzung() as db:
        return werkzeuge.offene_belege(db, werkzeuge.mandant_bestimmen(db))


@server.tool()
def eur_stand(jahr: int) -> dict:
    """Die Anlage EÜR nach aktuellem Buchungsstand: Zeilen, Gewinn,
    Besteuerungsart, Hinweise. Solange verifiziert=false, ist es eine
    Vorschau und so zu benennen."""
    with db_sitzung() as db:
        return werkzeuge.eur_stand(db, werkzeuge.mandant_bestimmen(db), jahr)


@server.tool()
def vorschlaege_offen() -> list[dict]:
    """Die KI-Vorschläge, die in FibuKlar noch auf Freigabe warten. Vor einem
    neuen Vorschlag prüfen, ob derselbe Vorgang schon vorliegt."""
    with db_sitzung() as db:
        return werkzeuge.vorschlaege_offen(db, werkzeuge.mandant_bestimmen(db))


@server.tool()
def buchung_vorschlagen(
    datum: str, zeilen: list[dict], buchungstext: str, eingabe_text: str | None = None
) -> dict:
    """Rechnet einen Buchungssatz vor und legt ihn in FibuKlar als Vorschlag
    zur Freigabe ab. Es wird NICHT gebucht; das tut ein Mensch in FibuKlar.

    datum: "2026-03-15" oder "15.03.2026".
    zeilen: Liste von {"konto": "4650", "soll_haben": "S", "betrag": "83,30",
    "steuerschluessel": "9"}; betrag ist brutto, das Gegenkonto (z. B. 1200
    Bank) ohne steuerschluessel.
    buchungstext: kurz, was gebucht wird (Pflicht).
    eingabe_text: der ursprüngliche Satz des Nutzers, wörtlich — er wird zum
    Vorschlag gespeichert, damit später nachvollziehbar ist, warum.
    Unbekannte Konten oder Schlüssel werden abgewiesen. Die Antwort enthält
    Positionen, Erklärung, Warnungen und Vorbehalte — alle an den Nutzer
    weitergeben, zusammen mit dem Hinweis, dass die Freigabe in FibuKlar
    erfolgt."""
    with db_sitzung() as db:
        return werkzeuge.buchung_vorschlagen(
            db,
            werkzeuge.mandant_bestimmen(db),
            datum=datum,
            zeilen=zeilen,
            buchungstext=buchungstext,
            eingabe_text=eingabe_text,
        )


if __name__ == "__main__":
    server.run(transport="stdio")

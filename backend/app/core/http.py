"""HTTP-Bausteine: Sitzungscookie, Sicherheitskopfzeilen, CSRF.

Grundlage: SECURITY.md §2 (Cookies) und §8 (Angriffsvektoren).
"""
from __future__ import annotations

import ipaddress
import secrets

from fastapi import Request, Response

from app.core.config import einstellungen

SITZUNGS_COOKIE = "fibuklar_sitzung"
CSRF_COOKIE = "fibuklar_csrf"
CSRF_HEADER = "X-CSRF-Token"


def sitzungscookie_setzen(antwort: Response, rohtoken: str) -> None:
    """Setzt das Sitzungscookie nach SECURITY.md §2.

    httponly  — JavaScript kommt nicht heran; ein XSS im Frontend kann die
                Sitzung damit nicht auslesen.
    samesite  — 'strict', damit das Cookie bei Aufrufen von fremden Seiten
                gar nicht erst mitgeschickt wird. Das ist zugleich die
                wirksamste CSRF-Bremse.
    secure    — nur in Produktion, sonst funktioniert die lokale Entwicklung
                ueber http nicht. Der Wert haengt bewusst an der Umgebung und
                ist nicht fest verdrahtet.
    max_age   — bewusst NICHT gesetzt: das Cookie ist ein Sitzungscookie und
                verschwindet beim Schliessen des Browsers. Die verbindliche
                Ablaufzeit steht ohnehin serverseitig in der Tabelle `sitzung`.
    """
    antwort.set_cookie(
        key=SITZUNGS_COOKIE,
        value=rohtoken,
        httponly=True,
        secure=einstellungen().ist_produktion,
        samesite="strict",
        path="/",
    )


def sitzungscookie_loeschen(antwort: Response) -> None:
    antwort.delete_cookie(
        key=SITZUNGS_COOKIE,
        httponly=True,
        secure=einstellungen().ist_produktion,
        samesite="strict",
        path="/",
    )


def sitzungstoken_lesen(anfrage: Request) -> str:
    return anfrage.cookies.get(SITZUNGS_COOKIE, "")


# ---------------------------------------------------------------------------
# CSRF
#
# Double-Submit-Verfahren: Der Server setzt ein zufaelliges Token als Cookie,
# das Frontend liest es und schickt es zusaetzlich als Kopfzeile mit. Eine
# fremde Seite kann das Cookie zwar mitschicken lassen, es aber nicht LESEN
# und damit die Kopfzeile nicht setzen.
#
# SameSite=strict allein deckt die gaengigen Faelle bereits ab; das Token ist
# der zweite Riegel fuer aeltere Browser und fuer Faelle, in denen SameSite
# umgangen wird.
# ---------------------------------------------------------------------------
def csrf_token_setzen(antwort: Response) -> str:
    token = secrets.token_urlsafe(32)
    antwort.set_cookie(
        key=CSRF_COOKIE,
        value=token,
        httponly=False,  # das Frontend muss es lesen koennen
        secure=einstellungen().ist_produktion,
        samesite="strict",
        path="/",
    )
    return token


def csrf_pruefen(anfrage: Request) -> bool:
    aus_cookie = anfrage.cookies.get(CSRF_COOKIE, "")
    aus_header = anfrage.headers.get(CSRF_HEADER, "")
    if not aus_cookie or not aus_header:
        return False
    return secrets.compare_digest(aus_cookie, aus_header)


def absender_ip(anfrage: Request) -> str | None:
    """Ermittelt die IP des Anrufers.

    Hinter einem Reverse Proxy steht die echte Adresse in X-Forwarded-For.
    Diese Kopfzeile ist faelschbar, solange sie nicht vom eigenen Proxy
    ueberschrieben wird — deshalb wird sie nur in Produktion beruecksichtigt,
    wo ein Proxy davorsteht, und dort nur der erste Eintrag.

    Der Rueckgabewert wird IMMER validiert. Die Zielspalten sind vom Typ INET;
    ein nicht interpretierbarer Wert — ein falsch gesetzter Proxy-Header, ein
    Unix-Socket, der Testclient — laesst sonst die gesamte Anfrage mit einem
    Datenbankfehler scheitern. Eine unbekannte Herkunft darf die Anmeldung
    nicht verhindern, sie wird als NULL vermerkt.
    """
    roh: str | None = None
    if einstellungen().ist_produktion:
        weitergeleitet = anfrage.headers.get("x-forwarded-for", "")
        if weitergeleitet:
            roh = weitergeleitet.split(",")[0].strip() or None
    if roh is None:
        roh = anfrage.client.host if anfrage.client else None
    return _als_ip(roh)


def _als_ip(wert: str | None) -> str | None:
    if not wert:
        return None
    try:
        return str(ipaddress.ip_address(wert.strip()))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Sicherheitskopfzeilen
# ---------------------------------------------------------------------------
def sicherheitskopfzeilen(
    antwort: Response,
    dokumentationsseite: bool = False,
    einbettbar: bool = False,
) -> None:
    """SECURITY.md §1 und §8.

    `dokumentationsseite` lockert ausschliesslich die Skript- und Stilquellen
    fuer die interaktive API-Dokumentation. Deren Oberflaeche baut ihre
    Initialisierung als Inline-Skript auf; ohne diese Ausnahme bleibt die Seite
    leer. Die Dateien selbst kommen aus dem eigenen Verzeichnis, nicht von einem
    CDN — 'self' genuegt also als Herkunft. In Produktion ist der Pfad
    abgeschaltet, die Ausnahme greift dort nie.

    `einbettbar` erlaubt genau EINER Route, in einem Rahmen der eigenen
    Anwendung zu stehen: der Belegdatei. Warum das noetig ist: Wer bucht, muss
    auf den Beleg sehen koennen, ohne die halb ausgefuellte Maske zu verlassen
    — sonst ist die Eingabe beim Zurueckkommen weg. Mit `DENY` und
    `frame-ancestors 'none'` weigert sich der Browser, die Datei ueberhaupt
    darzustellen, auch auf derselben Herkunft.

    Was dabei NICHT aufgeweicht wird: `SAMEORIGIN` und `frame-ancestors 'self'`
    erlauben nur die eigene Anwendung. Eine fremde Seite kann den Beleg
    weiterhin nicht einbetten, und Clickjacking von aussen bleibt
    ausgeschlossen. Der Abruf verlangt ohnehin eine Anmeldung und prueft den
    Mandanten (`services/belege.abrufen`). Die Lockerung gilt fuer die
    ausgelieferte DATEI, nicht fuer eine Seite der Anwendung: Es gibt dort
    nichts anzuklicken, was eine Handlung ausloest.
    """
    antwort.headers["X-Content-Type-Options"] = "nosniff"
    antwort.headers["X-Frame-Options"] = "SAMEORIGIN" if einbettbar else "DENY"
    antwort.headers["Referrer-Policy"] = "same-origin"
    antwort.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    antwort.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    if dokumentationsseite:
        antwort.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
        )
    elif einbettbar:
        antwort.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'self'; base-uri 'self'; "
            "object-src 'none'; form-action 'self'"
        )
    else:
        antwort.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
            "object-src 'none'; form-action 'self'"
        )
    if einstellungen().ist_produktion:
        # 2 Jahre, wie in SECURITY.md §1 festgelegt
        antwort.headers["Strict-Transport-Security"] = (
            "max-age=63072000; includeSubDomains; preload"
        )


def pdf_antwort(inhalt: bytes, dateiname: str) -> Response:
    """Antwort fuer einen Bericht als PDF.

    `attachment` statt `inline`: Ein Bericht ist zum Aufbewahren und
    Weitergeben da, nicht zum Durchblaettern im Browserfenster. Wer ihn nur
    ansehen will, hat die Bildschirmansicht.

    Kein Zwischenspeichern: Eine Auswertung enthaelt saemtliche Salden eines
    Mandanten und ist damit dasselbe Kaliber personenbezogener Finanzdaten wie
    ein einzelner Beleg (SECURITY.md § 7).

    Der Dateiname wird auf unauffaellige Zeichen beschraenkt. Er stammt zwar
    aus dem Code und nicht aus einer Eingabe, aber die Kontonummer im
    Kontenblatt kommt aus dem Pfad — und ein Anfuehrungszeichen darin wuerde
    die Kopfzeile aufbrechen.
    """
    sicher = "".join(c for c in dateiname if c.isalnum() or c in "-_.") or "bericht.pdf"
    return Response(
        content=inhalt,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{sicher}"',
            "Cache-Control": "no-store, private",
        },
    )

"""HTTP-Schnittstelle der Anmeldung.

Leitgedanke: Diese Schicht trifft keine Sicherheitsentscheidungen. Sie nimmt
Eingaben entgegen, ruft den Dienst und uebersetzt dessen Ergebnis in eine
Antwort. Jede Pruefung liegt in app/services/auth.py, damit es genau eine
Stelle gibt, die man lesen muss.

Wichtig fuer die Fehlerbehandlung: Der Dienst wirft in allen Fehlerfaellen
denselben AnmeldeFehler, und diese Schicht macht daraus immer dieselbe Antwort
(401 mit identischem Text). Ob eine Adresse existiert, das Passwort stimmte,
das Konto gesperrt ist oder der zweite Faktor fehlt, darf von aussen nicht
unterscheidbar sein (Befunde LECKS-01, LECKS-02).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from app.core import http as h
from app.core.db import hole_db
from app.core.sicherheit import PasswortZuKurz
from app.services import auth, ratenbegrenzung

router = APIRouter(prefix="/api/auth", tags=["Anmeldung"])

# Eine einzige Fehlermeldung fuer ALLE Fehlerfaelle der Anmeldung — falsches
# Passwort, unbekannte Adresse, gesperrtes Konto, fehlender oder verbrauchter
# zweiter Faktor. Der Zusatz zum Einmalcode erklaert eine Systemregel und
# verraet nichts ueber das Konto: Er steht in jeder Antwort, unabhaengig davon,
# was tatsaechlich schiefging.
ANMELDUNG_FEHLGESCHLAGEN = (
    "Anmeldung fehlgeschlagen. Bitte E-Mail, Passwort und den aktuell in der "
    "App angezeigten Code pruefen. Jeder Code gilt nur einmal — wurde er "
    "bereits verwendet, den naechsten abwarten."
)


class RegistrierungEingabe(BaseModel):
    email: EmailStr
    passwort: str = Field(min_length=12, max_length=200)


class AnmeldungEingabe(BaseModel):
    email: EmailStr
    passwort: str = Field(min_length=1, max_length=200)


class ZweiterFaktorEingabe(BaseModel):
    vorgang: str = Field(min_length=10, max_length=200)
    code: str = Field(min_length=6, max_length=20)


class EinrichtungEingabe(BaseModel):
    einrichtungstoken: str = Field(min_length=10, max_length=200)


class BestaetigungEingabe(BaseModel):
    einrichtungstoken: str = Field(min_length=10, max_length=200)
    code: str = Field(min_length=6, max_length=10)


def _csrf_verlangen(anfrage: Request) -> None:
    if not h.csrf_pruefen(anfrage):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF-Token fehlt oder passt nicht.",
        )


def _anmeldefehler() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail=ANMELDUNG_FEHLGESCHLAGEN
    )


# ---------------------------------------------------------------------------
# Vorbereitung: CSRF-Token abholen
# ---------------------------------------------------------------------------
@router.get("/csrf")
def csrf_token(antwort: Response) -> dict[str, str]:
    """Setzt das CSRF-Cookie und liefert den Wert. Das Frontend ruft das einmal
    beim Laden auf und schickt den Wert danach als X-CSRF-Token mit."""
    return {"csrf_token": h.csrf_token_setzen(antwort)}


# ---------------------------------------------------------------------------
# Registrierung
# ---------------------------------------------------------------------------
@router.post("/registrieren", status_code=status.HTTP_201_CREATED)
def registrieren(
    eingabe: RegistrierungEingabe,
    anfrage: Request,
    db: Session = Depends(hole_db),
) -> dict[str, str]:
    """Legt ein Konto an und liefert das Token fuer die 2FA-Einrichtung.

    Antwortet auch dann mit 201, wenn die Adresse bereits vergeben ist — sonst
    wird die Registrierung zum Verzeichnis vorhandener Konten (Befund LECKS-03).
    Das zurueckgegebene Token gehoert in dem Fall zu keinem Vorgang.

    Offen: In Produktion muss dieses Token per E-Mail an die Adresse gehen,
    damit nur ihr Inhaber die Einrichtung fortsetzen kann. Solange kein
    Mailversand angebunden ist, kommt es in der Antwort.
    """
    _csrf_verlangen(anfrage)
    ip = h.absender_ip(anfrage)
    try:
        token = auth.registrieren(db, str(eingabe.email), eingabe.passwort, ip)
    except PasswortZuKurz as fehler:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(fehler)) from fehler
    except ValueError as fehler:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(fehler)) from fehler
    return {
        "einrichtungstoken": token,
        "hinweis": "Zweiten Faktor einrichten, bevor die Anmeldung moeglich ist.",
    }


# ---------------------------------------------------------------------------
# Zweiten Faktor einrichten
# ---------------------------------------------------------------------------
@router.post("/2fa/einrichten")
def zwei_faktor_einrichten(
    eingabe: EinrichtungEingabe,
    anfrage: Request,
    db: Session = Depends(hole_db),
) -> dict[str, str]:
    """Liefert Geheimnis und QR-URL fuer die Authenticator-App."""
    _csrf_verlangen(anfrage)
    try:
        geheimnis, url = auth.totp_einrichten(db, eingabe.einrichtungstoken, h.absender_ip(anfrage))
    except auth.AnmeldeFehler as fehler:
        raise _anmeldefehler() from fehler
    return {"geheimnis": geheimnis, "qr_url": url}


@router.post("/2fa/bestaetigen")
def zwei_faktor_bestaetigen(
    eingabe: BestaetigungEingabe,
    anfrage: Request,
    antwort: Response,
    db: Session = Depends(hole_db),
) -> dict[str, object]:
    """Schaltet den zweiten Faktor scharf und liefert die Wiederherstellungscodes.

    Diese Codes werden genau einmal ausgegeben. Danach existieren sie nur noch
    als Hash — auch der Betreiber kann sie nicht mehr einsehen.

    Bei der Ersteinrichtung wird zugleich das Sitzungscookie gesetzt: Der Nutzer
    hat gerade Passwort und zweiten Faktor bewiesen. Ohne das muesste er sich
    sofort neu anmelden, haette aber noch denselben Code auf dem Display, den
    der Wiederverwendungsschutz eben verbraucht hat.
    """
    _csrf_verlangen(anfrage)
    try:
        codes, sitzungstoken = auth.totp_bestaetigen(
            db,
            eingabe.einrichtungstoken,
            eingabe.code,
            h.absender_ip(anfrage),
            anfrage.headers.get("user-agent"),
        )
    except auth.AnmeldeFehler as fehler:
        raise _anmeldefehler() from fehler

    if sitzungstoken:
        h.sitzungscookie_setzen(antwort, sitzungstoken)
    return {
        "wiederherstellungscodes": codes,
        "angemeldet": bool(sitzungstoken),
        "hinweis": (
            "Diese Codes einmalig sicher aufbewahren. Sie sind der einzige Weg "
            "zurueck, wenn das Geraet mit der Authenticator-App verloren geht."
        ),
    }


# ---------------------------------------------------------------------------
# Anmeldung, Schritt 1
# ---------------------------------------------------------------------------
@router.post("/anmelden")
def anmelden(
    eingabe: AnmeldungEingabe,
    anfrage: Request,
    db: Session = Depends(hole_db),
) -> dict[str, object]:
    """Erster Schritt. Liefert bei Erfolg ein kurzlebiges Vorgangstoken.

    Die Ratenbegrenzung laeuft VOR der Passwortpruefung, damit die teure
    Argon2-Rechnung erst gar nicht ausgeloest wird (Befunde SOLLIST-02, KRYPTO-04).
    """
    _csrf_verlangen(anfrage)
    ip = h.absender_ip(anfrage)
    try:
        ratenbegrenzung.pruefen(ip, str(eingabe.email))
    except ratenbegrenzung.ZuVieleVersuche as fehler:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(fehler),
            headers={"Retry-After": str(fehler.sekunden)},
        ) from fehler

    try:
        vorgang = auth.passwort_schritt(db, str(eingabe.email), eingabe.passwort, ip)
    except auth.AnmeldeFehler as fehler:
        raise _anmeldefehler() from fehler
    return {"vorgang": vorgang, "zweiter_faktor_noetig": True}


# ---------------------------------------------------------------------------
# Anmeldung, Schritt 2
# ---------------------------------------------------------------------------
@router.post("/anmelden/2fa")
def anmelden_zweiter_faktor(
    eingabe: ZweiterFaktorEingabe,
    anfrage: Request,
    antwort: Response,
    db: Session = Depends(hole_db),
) -> dict[str, str]:
    """Zweiter Schritt. Setzt bei Erfolg das Sitzungscookie."""
    _csrf_verlangen(anfrage)
    ip = h.absender_ip(anfrage)
    try:
        ratenbegrenzung.pruefen(ip, None)
    except ratenbegrenzung.ZuVieleVersuche as fehler:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(fehler),
            headers={"Retry-After": str(fehler.sekunden)},
        ) from fehler

    try:
        sitzungstoken = auth.zweiter_faktor_schritt(
            db, eingabe.vorgang, eingabe.code, ip, anfrage.headers.get("user-agent")
        )
    except auth.AnmeldeFehler as fehler:
        raise _anmeldefehler() from fehler

    h.sitzungscookie_setzen(antwort, sitzungstoken)
    return {"status": "angemeldet"}


# ---------------------------------------------------------------------------
# Abmelden und Selbstauskunft
# ---------------------------------------------------------------------------
@router.post("/abmelden")
def abmelden(
    anfrage: Request, antwort: Response, db: Session = Depends(hole_db)
) -> dict[str, str]:
    _csrf_verlangen(anfrage)
    auth.abmelden(db, h.sitzungstoken_lesen(anfrage), h.absender_ip(anfrage))
    h.sitzungscookie_loeschen(antwort)
    return {"status": "abgemeldet"}


def aktueller_benutzer(
    anfrage: Request, db: Session = Depends(hole_db)
) -> auth.Benutzer:
    """Abhaengigkeit fuer geschuetzte Endpunkte."""
    benutzer = auth.sitzung_aufloesen(db, h.sitzungstoken_lesen(anfrage))
    if benutzer is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Nicht angemeldet."
        )
    return benutzer


def storno_bestaetigung_verlangen(
    anfrage: Request, db: Session, passwort: str | None
) -> None:
    """Verlangt eine frische Passwortbestaetigung, bevor etwas storniert wird.

    SECURITY.md §2 zaehlt das Stornieren zu den sensiblen Aktionen. Die Pruefung
    stand frueher nur im Endpunkt `/buchung/storno`; die Ruecknahme eines
    Anlagenabgangs storniert ebenfalls und kam ohne sie aus (AUDIT-01). Jeder
    Endpunkt, ueber den ein Mensch ein Storno ausloest, ruft diese Funktion.
    """
    rohtoken = h.sitzungstoken_lesen(anfrage)
    if auth.reauth_frisch(db, rohtoken):
        return
    if not passwort or not auth.reauth_bestaetigen(db, rohtoken, passwort):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Bitte das Passwort zur Bestätigung eingeben. Ein Storno ist "
            "endgültig und wird im Journal dauerhaft festgehalten.",
        )


@router.get("/ich")
def ich(benutzer: auth.Benutzer = Depends(aktueller_benutzer)) -> dict[str, object]:
    return {
        "email": benutzer.email,
        "mandant_id": str(benutzer.mandant_id) if benutzer.mandant_id else None,
        "zweiter_faktor_aktiv": benutzer.totp_bestaetigt,
    }


@router.post("/sitzungen/beenden")
def alle_sitzungen_beenden(
    anfrage: Request,
    antwort: Response,
    benutzer: auth.Benutzer = Depends(aktueller_benutzer),
    db: Session = Depends(hole_db),
) -> dict[str, int]:
    """Beendet alle Sitzungen — nach Geraeteverlust oder Passwortwechsel."""
    _csrf_verlangen(anfrage)
    anzahl = auth.alle_sitzungen_beenden(
        db, benutzer.id, "nutzerwunsch", h.absender_ip(anfrage)
    )
    h.sitzungscookie_loeschen(antwort)
    return {"beendet": anzahl}

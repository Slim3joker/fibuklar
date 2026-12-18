"""Direkteinstieg beim Entwickeln — ein Knopf statt Passwort und TOTP-Code.

WARUM ES DAS GIBT

Die Anmeldung hat zwei Schritte und verlangt einen Einmalcode vom Handy. Das
ist beim Betrieb richtig und beim Ausprobieren im Weg: Wer eine Maske zwanzig
Mal am Tag oeffnet, sucht sich sonst eine eigene Abkuerzung — und die wird
nicht zurueckgebaut, weil niemand mehr weiss, dass es sie gibt.

WAS HIER AUSDRUECKLICH NICHT PASSIERT

Die Anmeldung wird nicht abgeschaltet und nicht aufgeweicht.
`app/services/auth.py` bleibt Zeile fuer Zeile, wie es war — Ratenbegrenzung,
Argon2, TOTP, Sperrfristen. Hier kommt eine zweite Tuer daneben, die es in
einem Produktionsbetrieb nicht gibt.

VIER RIEGEL, NICHT EINER

Ein einzelnes `if` waere zu wenig: Genau solche Schalter ueberleben, weil sie
still sind. Deshalb:

1. `main.py` haengt diesen Router nur ein, wenn `ist_produktion` falsch ist.
   In einem Produktionsbetrieb existieren die Pfade nicht — sie antworten mit
   404, nicht mit 403.
2. `config.geheimnisse_pruefen()` bricht den Start ab, wenn
   `ENTWICKLUNG_DIREKTANMELDUNG` gesetzt ist und die Umgebung produktiv ist.
3. `auth.direkt_anmelden` weist noch einmal ab, falls es doch jemand aufruft.
4. Ohne gesetzte Variable tut der Router nichts: Die Anmeldeseite blendet den
   Knopf dann aus, und der Aufruf antwortet mit 404.

WAS IM PROTOKOLL STEHT

Die Sitzung entsteht ueber dieselbe Funktion wie jede andere, zusaetzlich mit
dem Audit-Eintrag `LOGIN_DIREKT_ENTWICKLUNG`. Im Protokoll muss zu erkennen
sein, dass diese Sitzung ohne zweiten Faktor zustande kam — sonst sieht sie
spaeter aus wie eine regulaere.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy.orm import Session
from fastapi import Depends

from app.core import http as h
from app.core.config import einstellungen
from app.core.db import hole_db
from app.services import auth

router = APIRouter(prefix="/api/entwicklung", tags=["Entwicklung"])


def _adresse() -> str:
    """Die eingestellte Adresse — oder 404, wenn keine eingestellt ist.

    404 und nicht 403: Ohne Einstellung gibt es diese Moeglichkeit nicht, und
    die Anmeldeseite unterscheidet genau daran, ob sie den Knopf zeigt.
    """
    adresse = einstellungen().entwicklung_direktanmeldung.strip()
    if not adresse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Kein Direkteinstieg eingerichtet.",
        )
    return adresse


@router.get("/anmeldung")
def anmeldung_moeglich() -> dict[str, object]:
    """Sagt der Anmeldeseite, ob der Knopf erscheinen soll.

    Die Adresse wird mitgegeben, damit auf dem Knopf steht, als wer man sich
    anmeldet. Bei mehreren Konten in derselben Datenbank ist das der
    Unterschied zwischen „angemeldet" und „als wer eigentlich?".
    """
    # `demo` sagt der Oberflaeche, dass sie eine oeffentliche Vorfuehrung ist
    # (Hinweisband, Impressum-Links, kein Hinweis auf eine Entwicklungsumgebung).
    return {
        "verfuegbar": True,
        "email": _adresse(),
        "demo": einstellungen().ist_demo,
    }


@router.post("/anmelden")
def direkt_anmelden(
    anfrage: Request,
    antwort: Response,
    db: Session = Depends(hole_db),
) -> dict[str, str]:
    """Meldet ohne Passwort und ohne zweiten Faktor an.

    Die CSRF-Pruefung bleibt, obwohl es „nur" die Entwicklung ist: Sie kostet
    nichts, und ein Pfad, der sie auslaesst, ist genau der, an dem man spaeter
    lernt, dass sie anderswo auch verzichtbar sei.
    """
    if not h.csrf_pruefen(anfrage):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF-Token fehlt oder passt nicht.",
        )
    adresse = _adresse()
    try:
        token = auth.direkt_anmelden(
            db, adresse, h.absender_ip(anfrage), anfrage.headers.get("user-agent")
        )
    except auth.AnmeldeFehler as fehler:
        # Hier darf die Meldung deutlich sein — anders als bei der echten
        # Anmeldung gibt es niemanden, vor dem etwas zu verbergen waere, und
        # der haeufigste Fall ist ein Tippfehler in der Variablen.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Kein Konto mit der Adresse {adresse}. ENTWICKLUNG_"
                "DIREKTANMELDUNG zeigt auf ein Konto, das es in dieser "
                "Datenbank nicht gibt."
            ),
        ) from fehler

    h.sitzungscookie_setzen(antwort, token)
    return {"status": "angemeldet", "email": adresse}

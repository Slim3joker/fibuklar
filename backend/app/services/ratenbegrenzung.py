"""Ratenbegrenzung fuer Anmeldeversuche.

Behebt Befund SOLLIST-02 (Rate Limiting pro IP fehlt, SECURITY.md §8) und
entschaerft KRYPTO-04: Jede Passwortpruefung kostet durch Argon2 rund 0,2
Sekunden Rechenzeit und 64 MB Speicher. Ohne Bremse genuegen wenige gleichzeitige
Anfragen, um den Server lahmzulegen — und der Betreiber ist eine Einzelperson,
die das nachts nicht bemerkt.

Grundlage ist die bereits vorhandene Tabelle `anmeldeversuch`. Bewusst kein
Redis: Der Server hat zwar einen, aber eine zusaetzliche Abhaengigkeit fuer
den Anmeldepfad bedeutet auch einen zusaetzlichen Ausfallweg. Bei der
Nutzerzahl dieses Produkts reicht ein Index auf (ip, zeitpunkt) bei Weitem;
sollte das je knapp werden, ist der Umstieg eine lokale Aenderung.

Zwei Grenzen, die zusammenwirken:
  - pro IP-Adresse: bremst breites Durchprobieren vieler Konten
  - pro Konto: bremst gezieltes Raten gegen einen bestimmten Nutzer
    (die Kontosperre in auth.py greift zusaetzlich)
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text

from app.core import sicherheit as sec
from app.core.db import engine

# Fenster und Obergrenzen. Bewusst grosszuegig, damit eine Kanzlei mit mehreren
# Mitarbeitern hinter einer IP nicht ausgesperrt wird, aber eng genug, dass
# maschinelles Durchprobieren unbrauchbar langsam wird.
FENSTER_MINUTEN = 15
MAX_JE_IP = 30
MAX_JE_KONTO = 10


class ZuVieleVersuche(Exception):
    """Wird geworfen, bevor Argon2 ueberhaupt rechnet."""

    def __init__(self, sekunden: int = 900) -> None:
        self.sekunden = sekunden
        super().__init__("Zu viele Versuche. Bitte spaeter erneut versuchen.")


@dataclass(frozen=True)
class Auslastung:
    je_ip: int
    je_konto: int


def stand(ip: str | None, email: str | None) -> Auslastung:
    """Zaehlt die Fehlversuche im laufenden Fenster.

    Laeuft in einer eigenen Verbindung, damit die Zaehlung unabhaengig vom
    Ausgang der Anfrage ist — dieselbe Lehre wie aus Befund DATEN-01.
    """
    with engine().begin() as verbindung:
        je_ip = 0
        if ip:
            je_ip = verbindung.execute(
                text(
                    "SELECT count(*) FROM anmeldeversuch"
                    " WHERE ip = :ip AND erfolg = false"
                    "   AND zeitpunkt > now() - make_interval(mins => :f)"
                ),
                {"ip": ip, "f": FENSTER_MINUTEN},
            ).scalar_one()

        je_konto = 0
        if email:
            je_konto = verbindung.execute(
                text(
                    "SELECT count(*) FROM anmeldeversuch"
                    " WHERE email_hash = :h AND erfolg = false"
                    "   AND zeitpunkt > now() - make_interval(mins => :f)"
                ),
                {"h": sec.email_hashen(email), "f": FENSTER_MINUTEN},
            ).scalar_one()

    return Auslastung(je_ip=je_ip, je_konto=je_konto)


def pruefen(ip: str | None, email: str | None) -> None:
    """Wirft ZuVieleVersuche, wenn eine Grenze erreicht ist.

    Muss VOR der Passwortpruefung aufgerufen werden — der Sinn ist ja gerade,
    die teure Argon2-Rechnung zu vermeiden.
    """
    aktuell = stand(ip, email)
    if aktuell.je_ip >= MAX_JE_IP or aktuell.je_konto >= MAX_JE_KONTO:
        raise ZuVieleVersuche(sekunden=FENSTER_MINUTEN * 60)

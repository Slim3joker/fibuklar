"""Sicherheitsprimitiven: Passwoerter, TOTP, Sitzungstoken, Feldverschluesselung.

Alles, was mit Geheimnissen umgeht, liegt in dieser einen Datei — damit es
genau eine Stelle gibt, die man pruefen muss.

Grundlagen: SECURITY.md §1 und §2.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

import pyotp
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import einstellungen

# ---------------------------------------------------------------------------
# Passwoerter
# ---------------------------------------------------------------------------
# Argon2id mit den Parametern aus SECURITY.md §1: t=3, m=64 MB, p=4.
# Argon2id (nicht -i oder -d), weil es sowohl gegen Seitenkanal- als auch gegen
# GPU-Angriffe haertet. Die Parameter liegen ueber der OWASP-Mindestempfehlung.
_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=64 * 1024,  # KiB, also 64 MB
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Ein vorberechneter Hash, gegen den bei unbekannter E-Mail geprueft wird.
# Ohne das ist an der Antwortzeit ablesbar, ob ein Konto existiert.
_ATTRAPPE = _hasher.hash("attrappe-fuer-konstante-laufzeit")

MIN_PASSWORTLAENGE = 12


class PasswortZuKurz(ValueError):
    pass


def passwort_hashen(passwort: str) -> str:
    if len(passwort) < MIN_PASSWORTLAENGE:
        raise PasswortZuKurz(
            f"Das Passwort muss mindestens {MIN_PASSWORTLAENGE} Zeichen haben."
        )
    return _hasher.hash(passwort)


def passwort_pruefen(passwort: str, hash_wert: str | None) -> bool:
    """Prueft ein Passwort. Bei unbekanntem Konto (hash_wert=None) wird gegen
    eine Attrappe gerechnet, damit die Laufzeit gleich bleibt."""
    ziel = hash_wert or _ATTRAPPE
    try:
        _hasher.verify(ziel, passwort)
    except (VerifyMismatchError, InvalidHashError):
        return False
    return hash_wert is not None


def muss_neu_gehasht_werden(hash_wert: str) -> bool:
    """True, wenn der Hash mit aelteren Parametern erzeugt wurde."""
    try:
        return _hasher.check_needs_rehash(hash_wert)
    except InvalidHashError:
        return True


def pwned_praefix(passwort: str) -> tuple[str, str]:
    """Zerlegt den SHA-1 des Passworts fuer die k-Anonymitaets-Abfrage bei
    Have I Been Pwned. Es verlaesst nur das 5-stellige Praefix den Rechner,
    nie das Passwort und nie der vollstaendige Hash (SECURITY.md §1).

    Der eigentliche Netzabruf liegt bewusst nicht hier — diese Funktion bleibt
    ohne Seiteneffekte und damit testbar.
    """
    digest = hashlib.sha1(passwort.encode("utf-8")).hexdigest().upper()  # noqa: S324
    return digest[:5], digest[5:]


# ---------------------------------------------------------------------------
# Zweiter Faktor (TOTP)
# ---------------------------------------------------------------------------
def totp_geheimnis_erzeugen() -> str:
    return pyotp.random_base32()


def totp_bereitstellungs_url(geheimnis: str, email: str) -> str:
    """URL fuer den QR-Code in der Authenticator-App."""
    return pyotp.TOTP(geheimnis).provisioning_uri(name=email, issuer_name="FibuKlar")


def totp_pruefen(geheimnis: str, code: str) -> bool:
    """Prueft einen TOTP-Code.

    valid_window=1 laesst das vorherige und das naechste 30-Sekunden-Fenster zu.
    Das faengt Uhrenabweichungen zwischen Handy und Server ab — ohne diese
    Toleranz erzeugt man Support-Faelle, die niemand nachvollziehen kann.
    """
    if not code or not code.strip().isdigit():
        return False
    return pyotp.TOTP(geheimnis).verify(code.strip(), valid_window=1)


# ---------------------------------------------------------------------------
# Wiederherstellungscodes
# ---------------------------------------------------------------------------
def wiederherstellungscodes_erzeugen(anzahl: int = 10) -> list[str]:
    """Erzeugt Einmalcodes im Format XXXX-XXXX.

    Ohne Ziffern und ohne die Buchstaben I/O/L, damit beim Abschreiben vom
    Zettel keine Verwechslung entsteht.
    """
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    codes = []
    for _ in range(anzahl):
        roh = "".join(secrets.choice(alphabet) for _ in range(8))
        codes.append(f"{roh[:4]}-{roh[4:]}")
    return codes


def wiederherstellungscode_hashen(code: str) -> str:
    return _hasher.hash(_code_normalisieren(code))


def wiederherstellungscode_pruefen(code: str, hash_wert: str) -> bool:
    try:
        _hasher.verify(hash_wert, _code_normalisieren(code))
    except (VerifyMismatchError, InvalidHashError):
        return False
    return True


def _code_normalisieren(code: str) -> str:
    return code.strip().upper().replace(" ", "").replace("-", "")


# ---------------------------------------------------------------------------
# Sitzungstoken
# ---------------------------------------------------------------------------
def sitzungstoken_erzeugen() -> tuple[str, str]:
    """Liefert (rohtoken, hash). Der Rohtoken geht ins Cookie, der Hash in die
    Datenbank — ein Datenbankleck ergibt damit keine uebernehmbaren Sitzungen."""
    roh = secrets.token_urlsafe(48)
    return roh, token_hashen(roh)


def token_hashen(roh: str) -> str:
    return hashlib.sha256(roh.encode("utf-8")).hexdigest()


# Agent-Zugang (Migration 0041). Das Praefix macht ein Token beim Lesen als
# fibuklar-Agent-Token erkennbar — in einer .env, in einem Log, in einem
# versehentlich geteilten Ausschnitt. Wer eines findet, weiss sofort, was er
# widerrufen muss.
AGENTTOKEN_PRAEFIX = "fka_"


def agenttoken_erzeugen() -> tuple[str, str]:
    """Liefert (rohtoken, hash) fuer einen Agent-Zugang.

    Wie beim Sitzungstoken: Der Rohtoken verlaesst den Rechner genau einmal,
    in der Datenbank steht nur sein SHA-256. 32 Byte Zufall sind 256 Bit —
    ein Erraten ist ausgeschlossen, ein Woerterbuch hilft nicht, deshalb
    reicht ein schneller Hash (anders als bei Passwoertern).
    """
    roh = AGENTTOKEN_PRAEFIX + secrets.token_urlsafe(32)
    return roh, token_hashen(roh)


def token_vergleichen(a: str, b: str) -> bool:
    """Konstante Laufzeit — kein fruehes Abbrechen beim ersten falschen Zeichen."""
    return hmac.compare_digest(a, b)


def ablaufzeitpunkt() -> datetime:
    return datetime.now(UTC) + timedelta(
        hours=einstellungen().session_absolut_stunden
    )


def ist_abgelaufen(letzte_aktivitaet: datetime, laeuft_ab_am: datetime) -> bool:
    """Zwei Grenzen: absolute Laufzeit und Inaktivitaet (SECURITY.md §2)."""
    jetzt = datetime.now(UTC)
    if jetzt >= laeuft_ab_am:
        return True
    leerlauf = timedelta(minutes=einstellungen().session_idle_minuten)
    return jetzt - letzte_aktivitaet >= leerlauf


def email_hashen(email: str) -> str:
    """Fuer das Anmeldeversuch-Protokoll: identifiziert ein Konto wiedererkennbar,
    ohne dass das Log zu einer Nutzerliste wird."""
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Feldverschluesselung (USt-ID, Steuernummer, IBAN, TOTP-Geheimnis,
# Bewirtungsteilnehmer, Geschenkempfaenger, KI-Eingabetext)
# ---------------------------------------------------------------------------
# Entschluesselt wird mit jedem bekannten Schluessel, verschluesselt nur mit
# dem ersten. Genau das ist der Unterschied zwischen einer Rotation, die sich
# durchfuehren laesst, und einer, die es nicht tut: Ohne die Altschluessel
# waere in der Sekunde des Wechsels jedes Bestandsfeld unlesbar, bis
# `wartung/schluessel_rotieren.py` durchgelaufen ist. Mit ihnen laeuft die
# Anwendung waehrenddessen weiter und liefert weiter richtige Auskuenfte.
#
# `MultiFernet` ist dabei kein Komfort, sondern die Stelle, an der Fernet
# selbst die Reihenfolge garantiert: `encrypt` nimmt den ersten Schluessel,
# `decrypt` probiert alle, `rotate` macht aus einem alten Token ein neues.
def _fernet() -> MultiFernet:
    schluessel = einstellungen().feld_schluessel
    if not schluessel:
        raise RuntimeError(
            "FELD_ENCRYPTION_KEY fehlt — sensible Felder koennen nicht "
            "verschluesselt werden. Erzeugen mit: python -c \"from "
            'cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        )
    try:
        return MultiFernet([Fernet(s.encode("utf-8")) for s in schluessel])
    except (ValueError, TypeError) as fehler:
        # Welcher Schluessel unbrauchbar ist, steht bewusst nicht in der
        # Meldung — nur, an welcher Stelle er steht. Ein Schluessel gehoert
        # nicht in eine Fehlerausgabe.
        stellen = ", ".join(
            "FELD_ENCRYPTION_KEY" if i == 0 else f"FELD_ENCRYPTION_KEY_ALT[{i - 1}]"
            for i in range(len(schluessel))
        )
        raise RuntimeError(
            "Ein Feldschluessel ist kein gueltiger Fernet-Schluessel (44 Zeichen "
            f"URL-sicheres Base64). Geprueft wurden: {stellen}."
        ) from fehler


def feld_verschluesseln(klartext: str | None) -> bytes | None:
    if klartext is None or klartext == "":
        return None
    return _fernet().encrypt(klartext.encode("utf-8"))


def feld_entschluesseln(geheim: bytes | memoryview | None) -> str | None:
    if geheim is None:
        return None
    try:
        return _fernet().decrypt(bytes(geheim)).decode("utf-8")
    except InvalidToken as fehler:
        raise RuntimeError(
            "Feld liess sich mit keinem bekannten Schluessel entschluesseln. "
            "Wurde FELD_ENCRYPTION_KEY gewechselt, ohne den vorherigen in "
            "FELD_ENCRYPTION_KEY_ALT einzutragen?"
        ) from fehler


def feld_umschluesseln(geheim: bytes | memoryview | None) -> bytes | None:
    """Traegt ein Feld vom alten auf den aktuellen Schluessel.

    Der Klartext wird dabei nicht angefasst und nicht zurueckgegeben — das
    Umschluesseln ist eine Sache der Ablage, nicht des Inhalts. Fuer ein Feld,
    das bereits auf dem aktuellen Schluessel liegt, ist der Aufruf nicht
    wirkungslos: Fernet erzeugt einen neuen Token mit neuem Zeitstempel. Das
    stoert nicht, spart aber auch nichts — `wartung/schluessel_rotieren.py`
    laeuft ohnehin ueber alle Zeilen.
    """
    if geheim is None:
        return None
    try:
        return _fernet().rotate(bytes(geheim))
    except InvalidToken as fehler:
        raise RuntimeError(
            "Feld liess sich mit keinem bekannten Schluessel entschluesseln und "
            "kann deshalb nicht umgeschluesselt werden. Gehoert der bisherige "
            "Schluessel in FELD_ENCRYPTION_KEY_ALT?"
        ) from fehler


# ---------------------------------------------------------------------------
# Blindindex
# ---------------------------------------------------------------------------
# Ein verschluesseltes Feld laesst sich nicht mehr vergleichen: Fernet ist
# absichtlich nicht deterministisch, derselbe Name ergibt jedes Mal einen
# anderen Schluesseltext. Fuer `geschenk.empfaenger` ist der Vergleich aber die
# ganze Fachlichkeit — die Freigrenze des § 4 Abs. 5 S. 1 Nr. 1 EStG gilt JE
# EMPFAENGER und Jahr, es muss also gruppiert und gesucht werden koennen.
#
# Der Blindindex loest genau das: ein schluesselabhaengiger Hash ueber den
# normierten Wert. Gleiche Eingabe ergibt gleichen Index (Gleichheitssuche und
# GROUP BY bleiben moeglich, der B-Tree-Index auch), aus dem Index selbst
# laesst sich der Name aber nicht zurueckrechnen.
#
# Warum HMAC und nicht das blosse SHA-256 aus `email_hashen`: Namen haben
# wenig Entropie. Ein ungeschluesselter Hash ueber „Mueller GmbH" ist per
# Woerterbuch in Sekunden aufgedeckt; wer die Datenbank hat, haette die
# Empfaengerliste trotz Verschluesselung. Mit HMAC braucht er zusaetzlich den
# Schluessel — und der liegt nicht in der Datenbank.
#
# Der Zweck geht in die Schluesselableitung ein, damit sich zwei Blindindizes
# ueber verschiedene Felder nicht gegenseitig verraten.
def _blindindex_schluessel(zweck: str) -> bytes:
    schluessel = einstellungen().feld_encryption_key
    if not schluessel:
        raise RuntimeError(
            "FELD_ENCRYPTION_KEY fehlt — der Blindindex kann nicht gebildet "
            "werden. Erzeugen mit: python -c \"from cryptography.fernet import "
            'Fernet; print(Fernet.generate_key().decode())"'
        )
    return hmac.new(
        schluessel.encode("utf-8"), b"blindindex:" + zweck.encode("utf-8"), hashlib.sha256
    ).digest()


def feld_blindindex(klartext: str | None, zweck: str) -> bytes | None:
    """Suchbarer, nicht umkehrbarer Index ueber ein verschluesseltes Feld.

    `klartext` muss bereits normiert sein — der Index kennt keine Aehnlichkeit,
    nur Gleichheit. Fuer Geschenkempfaenger normiert `abzug.empfaenger_normieren`.
    """
    if klartext is None or klartext == "":
        return None
    return hmac.new(
        _blindindex_schluessel(zweck), klartext.encode("utf-8"), hashlib.sha256
    ).digest()


# ---------------------------------------------------------------------------
# Fingerabdruck des Schluessels
# ---------------------------------------------------------------------------
# Die Verschluesselung vertraegt einen Schluesselwechsel ohne Umschluesseln —
# der Altschluessel steht in FELD_ENCRYPTION_KEY_ALT und entschluesselt weiter.
# Der Blindindex vertraegt ihn NICHT: Er wird aus dem aktuellen Schluessel
# abgeleitet, und mit einem neuen Schluessel trifft `WHERE empfaenger_hmac = :e`
# die Bestandszeilen nicht mehr. Die Folge waere kein Fehler, sondern eine
# leere Treffermenge: Die Freigrenze des § 4 Abs. 5 S. 1 Nr. 1 EStG faende
# keine Vorgeschenke und liefe still ins Leere. Genau der Fehler, den dieses
# Projekt fuerchtet — die Maske sieht vollstaendig aus, die Zahl ist falsch.
#
# Deshalb haelt die Datenbank fest, unter welchem Schluessel ihre Blindindizes
# gebildet sind. Abgelegt wird nicht der Schluessel, sondern ein HMAC ueber
# eine feste Probe: Er wechselt mit dem Schluessel, gibt ihn aber nicht preis
# — ein Datenbankleck ist dadurch um nichts schlimmer.
FINGERABDRUCK_PROBE = "fibuklar:feldschluessel:probe"
ZWECK_FINGERABDRUCK = "core.fingerabdruck"


def schluessel_fingerabdruck() -> bytes:
    """Wiedererkennungswert des aktuellen Feldschluessels.

    Kein Geheimnis und kein Ersatz fuer eine Pruefung des Schluessels selbst —
    nur die Antwort auf die eine Frage, die beim Start zaehlt: Ist es noch
    derselbe Schluessel, unter dem die Blindindizes in dieser Datenbank
    gebildet wurden?
    """
    wert = feld_blindindex(FINGERABDRUCK_PROBE, ZWECK_FINGERABDRUCK)
    assert wert is not None  # die Probe ist eine Konstante und nie leer
    return wert


def schluessel_erzeugen() -> str:
    """Hilfsfunktion fuer die Einrichtung."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")

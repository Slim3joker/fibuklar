"""Anmeldelogik: Registrierung, Anmeldung, zweiter Faktor, Sitzungen.

Diese Fassung ist das Ergebnis des Sicherheitsreviews vom 24.08.2026. Die
Erstfassung hatte neun schwere Befunde, die hier behoben sind:

SITZUNG-01  Die beiden Anmeldeschritte waren nicht gebunden. Wer eine
            Benutzer-ID kannte, konnte den Passwortschritt ueberspringen.
            Jetzt stellt Schritt 1 ein kurzlebiges Vorgangstoken aus, das
            Schritt 2 zwingend verlangt. Nach aussen geht nie eine Benutzer-ID.
LECKS-01    Die Sperrpruefung lag hinter der Passwortpruefung. Dadurch konnte
            `KontoGesperrt` nur bei RICHTIGEM Passwort entstehen — ein
            perfektes Passwort-Orakel. Jetzt wird die Sperre vor der
            Passwortpruefung ausgewertet und nach aussen nie unterschieden.
LECKS-02    `ZweiterFaktorNoetig` verriet, dass das Passwort stimmte. Der
            Login-Pfad meldet jetzt in allen Fehlerfaellen dasselbe.
DATEN-01/   Zaehler und Protokoll wurden vom Rollback der Anfrage wieder
KRYPTO-01   verworfen — die Sperre existierte faktisch nicht. Sie laufen jetzt
            in einer eigenen, kurzen Transaktion und ueberleben den Rollback.
DATEN-02    Jeder Fehlversuch verlaengerte die Sperre, womit sich ein Konto
            dauerhaft aussperren liess. Eine laufende Sperre wird nicht mehr
            neu gestartet.
ZWEIFAKTOR-01 Ein TOTP-Code war bis zu 90 Sekunden mehrfach einloesbar.
            Verbrauchte Zeitschritte werden jetzt vermerkt.
ZWEIFAKTOR-05 `totp_einrichten` schaltete den bestehenden Faktor sofort ab.
            Ein neues Geheimnis liegt jetzt getrennt, bis es bestaetigt ist.
SITZUNG-02  Sitzungen liessen sich nicht widerrufen. Es gibt jetzt
            `alle_sitzungen_beenden`.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sicherheit as sec
from app.core.config import einstellungen
from app.core.db import engine

# Gueltigkeit des Vorgangstokens zwischen Passwort und zweitem Faktor
VORGANG_MINUTEN = 5
# Gueltigkeit des Einrichtungstokens nach der Registrierung
EINRICHTUNG_STUNDEN = 24


class AnmeldeFehler(Exception):
    """Der einzige Fehler, den der Anmeldepfad nach aussen gibt.

    Bewusst immer dieselbe Meldung: Ob eine Adresse existiert, ob das Passwort
    stimmte, ob das Konto gesperrt ist oder ob der zweite Faktor fehlt, darf
    von aussen nicht unterscheidbar sein (Befunde LECKS-01, LECKS-02).
    """

    def __init__(self, meldung: str = "Anmeldung fehlgeschlagen.") -> None:
        super().__init__(meldung)


@dataclass(frozen=True)
class Benutzer:
    id: UUID
    email: str
    mandant_id: UUID | None
    totp_bestaetigt: bool


# ---------------------------------------------------------------------------
# Protokollierung — bewusst ausserhalb der Anfrage-Transaktion
#
# Diese Schreibvorgaenge muessen bestehen bleiben, auch wenn die Anfrage
# gleich darauf mit einer Ausnahme endet und zurueckgerollt wird. Genau daran
# ist die Erstfassung gescheitert: Die Sperre wurde gezaehlt und im selben
# Atemzug wieder verworfen (Befunde DATEN-01, KRYPTO-01).
# ---------------------------------------------------------------------------
def _protokolliere(email: str | None, ip: str | None, erfolg: bool, grund: str) -> None:
    with engine().begin() as verbindung:
        verbindung.execute(
            text(
                "INSERT INTO anmeldeversuch (email_hash, ip, erfolg, grund)"
                " VALUES (:h, :ip, :e, :g)"
            ),
            {
                "h": sec.email_hashen(email) if email else None,
                "ip": ip,
                "e": erfolg,
                "g": grund[:200],
            },
        )


def _audit_eigenstaendig(
    aktion: str, benutzer_id: UUID | None, ip: str | None
) -> None:
    """Audit-Eintrag, der einen Rollback ueberlebt (Befund SOLLIST-04).
    Das Audit-Log ist append-only und GoBD-relevant."""
    with engine().begin() as verbindung:
        verbindung.execute(
            text(
                "INSERT INTO audit_log (user_id, ip, aktion, objekt_typ, objekt_id)"
                " VALUES (:u, :ip, :a, 'BENUTZER', :u)"
            ),
            {"u": benutzer_id, "ip": ip, "a": aktion},
        )


def _fehlversuch_zaehlen(benutzer_id: UUID) -> None:
    """Zaehlt hoch und sperrt bei Bedarf — in eigener Transaktion.

    Eine bereits laufende Sperre wird NICHT verlaengert, sonst kann ein
    Angreifer den Inhaber mit einer Anfrage alle paar Minuten dauerhaft
    aussperren (Befund DATEN-02, SITZUNG-05).
    """
    cfg = einstellungen()
    with engine().begin() as verbindung:
        verbindung.execute(
            text(
                """
                UPDATE benutzer
                   SET fehlversuche = fehlversuche + 1,
                       gesperrt_bis = CASE
                           WHEN (gesperrt_bis IS NULL OR gesperrt_bis <= now())
                                AND fehlversuche + 1 >= :max
                           THEN now() + make_interval(mins => :dauer)
                           ELSE gesperrt_bis END,
                       gesperrt_seit = CASE
                           WHEN (gesperrt_bis IS NULL OR gesperrt_bis <= now())
                                AND fehlversuche + 1 >= :max
                           THEN now() ELSE gesperrt_seit END,
                       updated_at = now()
                 WHERE id = :id
                """
            ),
            {"id": benutzer_id, "max": cfg.max_fehlversuche, "dauer": cfg.sperre_minuten},
        )


# ---------------------------------------------------------------------------
# Vorgangstoken — bindet Schritt 2 an Schritt 1
# ---------------------------------------------------------------------------
def _vorgang_anlegen(
    db: Session, benutzer_id: UUID, ip: str | None, zweck: str, dauer: timedelta
) -> str:
    roh, hash_wert = sec.sitzungstoken_erzeugen()
    db.execute(
        text(
            "INSERT INTO anmeldevorgang (token_hash, benutzer_id, laeuft_ab_am, ip, zweck)"
            " VALUES (:t, :b, :ab, :ip, :z)"
        ),
        {
            "t": hash_wert,
            "b": benutzer_id,
            "ab": datetime.now(UTC) + dauer,
            "ip": ip,
            "z": zweck,
        },
    )
    return roh


def _vorgang_aufloesen(db: Session, rohtoken: str, zweck: str) -> UUID:
    """Loest ein Vorgangstoken auf. Wirft AnmeldeFehler, wenn es unbekannt,
    abgelaufen, verbraucht oder fuer einen anderen Zweck ausgestellt ist."""
    if not rohtoken:
        raise AnmeldeFehler
    zeile = db.execute(
        text(
            "SELECT id, benutzer_id, laeuft_ab_am, verbraucht_am, zweck"
            "  FROM anmeldevorgang WHERE token_hash = :t"
        ),
        {"t": sec.token_hashen(rohtoken)},
    ).first()
    if not zeile:
        raise AnmeldeFehler
    vorgang_id, benutzer_id, laeuft_ab, verbraucht, gespeicherter_zweck = zeile
    if verbraucht or gespeicherter_zweck != zweck or laeuft_ab <= datetime.now(UTC):
        raise AnmeldeFehler
    return benutzer_id


def _vorgang_verbrauchen(db: Session, rohtoken: str) -> None:
    db.execute(
        text(
            "UPDATE anmeldevorgang SET verbraucht_am = now()"
            " WHERE token_hash = :t AND verbraucht_am IS NULL"
        ),
        {"t": sec.token_hashen(rohtoken)},
    )


# ---------------------------------------------------------------------------
# Registrierung
# ---------------------------------------------------------------------------
def registrieren(db: Session, email: str, passwort: str, ip: str | None = None) -> str:
    """Legt ein Konto an und gibt ein Einrichtungstoken fuer die 2FA zurueck.

    Gibt bei bereits vergebener Adresse KEINEN Fehler nach aussen — sonst wird
    die Registrierung zum Verzeichnis vorhandener Konten (Befund LECKS-03).
    Der Rueckgabewert ist in beiden Faellen ein Token; nur im echten Fall
    gehoert es zu einem Konto.

    In Produktion geht dieses Token per E-Mail an die Adresse, damit nur ihr
    Inhaber die Einrichtung fortsetzen kann. Solange kein Mailversand
    angebunden ist, gibt die Funktion es direkt zurueck.
    """
    email = email.strip().lower()
    if "@" not in email or len(email) < 5:
        raise ValueError("Bitte eine gueltige E-Mail-Adresse angeben.")

    hash_wert = sec.passwort_hashen(passwort)  # wirft PasswortZuKurz

    vorhanden = db.execute(
        text("SELECT id FROM benutzer WHERE lower(email) = :e"), {"e": email}
    ).first()
    if vorhanden:
        _protokolliere(email, ip, False, "registrierung_adresse_vergeben")
        # Attrappentoken: gleiche Form, gehoert zu keinem Vorgang
        return sec.sitzungstoken_erzeugen()[0]

    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, :h) RETURNING id"),
        {"e": email, "h": hash_wert},
    ).scalar_one()
    _audit_eigenstaendig("REGISTRIERUNG", benutzer_id, ip)
    return _vorgang_anlegen(
        db, benutzer_id, ip, "EINRICHTUNG", timedelta(hours=EINRICHTUNG_STUNDEN)
    )


# ---------------------------------------------------------------------------
# Zweiter Faktor einrichten
# ---------------------------------------------------------------------------
def totp_einrichten(db: Session, einrichtungs_token: str, ip: str | None = None) -> tuple[str, str]:
    """Erzeugt ein neues TOTP-Geheimnis und gibt (Geheimnis, QR-URL) zurueck.

    Ein bereits bestaetigter zweiter Faktor bleibt dabei gueltig: Das neue
    Geheimnis liegt in `totp_secret_neu_enc` und wird erst bei erfolgreicher
    Bestaetigung uebernommen. Sonst wuerde ein Angreifer mit kurzzeitigem
    Zugriff den Authenticator des Kunden sofort abschalten (Befund ZWEIFAKTOR-05).
    """
    benutzer_id = _vorgang_aufloesen(db, einrichtungs_token, "EINRICHTUNG")
    zeile = db.execute(
        text("SELECT email, totp_bestaetigt_am FROM benutzer WHERE id = :id"),
        {"id": benutzer_id},
    ).first()
    if not zeile:
        raise AnmeldeFehler
    email, bereits_bestaetigt = zeile

    geheimnis = sec.totp_geheimnis_erzeugen()
    spalte = "totp_secret_neu_enc" if bereits_bestaetigt else "totp_secret_enc"
    db.execute(
        text(f"UPDATE benutzer SET {spalte} = :s, updated_at = now() WHERE id = :id"),  # noqa: S608
        {"s": sec.feld_verschluesseln(geheimnis), "id": benutzer_id},
    )
    _audit_eigenstaendig("2FA_EINRICHTUNG_GESTARTET", benutzer_id, ip)
    return geheimnis, sec.totp_bereitstellungs_url(geheimnis, email)


def totp_bestaetigen(
    db: Session,
    einrichtungs_token: str,
    code: str,
    ip: str | None = None,
    user_agent: str | None = None,
) -> tuple[list[str], str | None]:
    """Bestaetigt die Einrichtung und liefert (Wiederherstellungscodes, Sitzungstoken).

    Die Codes werden genau einmal angezeigt und danach nur als Hash gehalten.

    Bei der ERSTeinrichtung wird zusaetzlich sofort eine Sitzung eroeffnet und
    ihr Token zurueckgegeben. Grund: Wer die Einrichtung abschliesst, hat gerade
    beides bewiesen — das Passwort bei der Registrierung und den zweiten Faktor.
    Ohne das muesste der Nutzer sich direkt danach neu anmelden, haette aber
    noch denselben Code auf dem Display, den der Wiederverwendungsschutz gerade
    verbraucht hat. Er waere fuer bis zu 30 Sekunden ausgesperrt, ohne den Grund
    zu verstehen.

    Beim Faktorwechsel eines bestehenden Kontos entsteht KEINE neue Sitzung —
    dort ist der Nutzer bereits angemeldet, und eine zusaetzliche Sitzung waere
    eine unnoetige Angriffsflaeche.
    """
    benutzer_id = _vorgang_aufloesen(db, einrichtungs_token, "EINRICHTUNG")
    zeile = db.execute(
        text(
            "SELECT totp_secret_enc, totp_secret_neu_enc, totp_bestaetigt_am"
            "  FROM benutzer WHERE id = :id"
        ),
        {"id": benutzer_id},
    ).first()
    if not zeile:
        raise AnmeldeFehler
    alt_enc, neu_enc, bereits_bestaetigt = zeile

    quelle = neu_enc if (bereits_bestaetigt and neu_enc) else alt_enc
    if not quelle:
        raise AnmeldeFehler
    geheimnis = sec.feld_entschluesseln(quelle)
    if not geheimnis or not _totp_einloesen(db, benutzer_id, geheimnis, code):
        _fehlversuch_zaehlen(benutzer_id)
        raise AnmeldeFehler

    db.execute(
        text(
            "UPDATE benutzer SET totp_secret_enc = COALESCE(:neu, totp_secret_enc),"
            " totp_secret_neu_enc = NULL, totp_bestaetigt_am = now(), updated_at = now()"
            " WHERE id = :id"
        ),
        {"neu": neu_enc if bereits_bestaetigt else None, "id": benutzer_id},
    )
    _vorgang_verbrauchen(db, einrichtungs_token)

    codes = sec.wiederherstellungscodes_erzeugen()
    db.execute(
        text("DELETE FROM benutzer_wiederherstellungscode WHERE benutzer_id = :id"),
        {"id": benutzer_id},
    )
    for klartext in codes:
        db.execute(
            text(
                "INSERT INTO benutzer_wiederherstellungscode (benutzer_id, code_hash)"
                " VALUES (:id, :h)"
            ),
            {"id": benutzer_id, "h": sec.wiederherstellungscode_hashen(klartext)},
        )
    _audit_eigenstaendig("2FA_AKTIVIERT", benutzer_id, ip)

    # Nur bei Ersteinrichtung: Sitzung eroeffnen, siehe Docstring.
    sitzungstoken = (
        None if bereits_bestaetigt else _sitzung_anlegen(db, benutzer_id, ip, user_agent)
    )
    return codes, sitzungstoken


# ---------------------------------------------------------------------------
# TOTP mit Wiederverwendungsschutz
# ---------------------------------------------------------------------------
def _totp_einloesen(db: Session, benutzer_id: UUID, geheimnis: str, code: str) -> bool:
    """Prueft einen TOTP-Code und vermerkt ihn als verbraucht.

    Ein TOTP-Code ist ein Einmalpasswort. Ohne diesen Vermerk bleibt er ueber
    drei Zeitfenster, also bis zu 90 Sekunden, beliebig oft einloesbar — wer
    ihn abfaengt, kann ihn parallel selbst verwenden (Befund ZWEIFAKTOR-01).

    Der Primaerschluessel von `totp_verbraucht` entscheidet zugleich das
    Wettrennen zwischen zwei gleichzeitigen Anfragen: Nur der INSERT, der
    tatsaechlich eine Zeile schreibt, gilt als Einloesung.
    """
    if not code or not code.strip().isdigit():
        return False
    import pyotp

    totp = pyotp.TOTP(geheimnis)
    jetzt = int(time.time())
    for versatz in (-1, 0, 1):
        schritt = jetzt // 30 + versatz
        if not sec.token_vergleichen(totp.at(schritt * 30), code.strip()):
            continue
        ergebnis = db.execute(
            text(
                "INSERT INTO totp_verbraucht (benutzer_id, zeitschritt)"
                " VALUES (:b, :z) ON CONFLICT DO NOTHING RETURNING zeitschritt"
            ),
            {"b": benutzer_id, "z": schritt},
        ).first()
        return ergebnis is not None
    return False


# ---------------------------------------------------------------------------
# Anmeldung, Schritt 1: Passwort
# ---------------------------------------------------------------------------
def passwort_schritt(db: Session, email: str, passwort: str, ip: str | None) -> str:
    """Erster Anmeldeschritt. Gibt ein kurzlebiges Vorgangstoken zurueck.

    Nach aussen gibt es genau zwei Ausgaenge: ein Token oder AnmeldeFehler.
    Kein Hinweis darauf, ob die Adresse existiert, ob das Passwort stimmte,
    ob gesperrt ist oder ob der zweite Faktor fehlt.
    """
    email = email.strip().lower()
    zeile = db.execute(
        text(
            "SELECT id, passwort_hash, aktiv, totp_bestaetigt_am, gesperrt_bis"
            "  FROM benutzer WHERE lower(email) = :e"
        ),
        {"e": email},
    ).first()

    gesperrt = bool(zeile) and zeile[4] is not None and zeile[4] > datetime.now(UTC)

    # Argon2 laeuft in JEDEM Fall — auch bei unbekanntem oder gesperrtem Konto.
    # Sonst ist an der Antwortzeit ablesbar, welcher Fall vorliegt.
    hash_wert = None if (not zeile or gesperrt) else zeile[1]
    passt = sec.passwort_pruefen(passwort, hash_wert)

    if not zeile:
        _protokolliere(email, ip, False, "unbekannte_adresse")
        raise AnmeldeFehler
    if gesperrt:
        _protokolliere(email, ip, False, "konto_gesperrt")
        raise AnmeldeFehler
    if not passt:
        _protokolliere(email, ip, False, "passwort_falsch")
        _fehlversuch_zaehlen(zeile[0])
        raise AnmeldeFehler

    benutzer_id, _, aktiv, totp_bestaetigt, _ = zeile
    if not aktiv:
        _protokolliere(email, ip, False, "konto_inaktiv")
        raise AnmeldeFehler
    if not totp_bestaetigt:
        # 2FA ist Pflicht. Der Fehler ist derselbe wie bei falschem Passwort,
        # damit er nicht bestaetigt, dass das Passwort stimmte (Befund LECKS-02).
        # Die Einrichtung laeuft ueber das Token aus der Registrierung.
        _protokolliere(email, ip, False, "2fa_nicht_eingerichtet")
        _fehlversuch_zaehlen(benutzer_id)
        raise AnmeldeFehler

    return _vorgang_anlegen(
        db, benutzer_id, ip, "ANMELDUNG", timedelta(minutes=VORGANG_MINUTEN)
    )


# ---------------------------------------------------------------------------
# Anmeldung, Schritt 2: zweiter Faktor
# ---------------------------------------------------------------------------
def zweiter_faktor_schritt(
    db: Session, vorgangs_token: str, code: str, ip: str | None,
    user_agent: str | None = None,
) -> str:
    """Zweiter Anmeldeschritt. Verlangt das Token aus Schritt 1 und gibt bei
    Erfolg den Sitzungstoken zurueck.

    Ohne gueltiges Vorgangstoken passiert nichts — der zweite Faktor allein
    oeffnet keine Sitzung mehr (Befund SITZUNG-01).
    """
    benutzer_id = _vorgang_aufloesen(db, vorgangs_token, "ANMELDUNG")

    zeile = db.execute(
        text(
            "SELECT totp_secret_enc, email, gesperrt_bis FROM benutzer WHERE id = :id"
        ),
        {"id": benutzer_id},
    ).first()
    if not zeile:
        raise AnmeldeFehler
    geheim_enc, email, gesperrt_bis = zeile
    if gesperrt_bis is not None and gesperrt_bis > datetime.now(UTC):
        raise AnmeldeFehler

    geheimnis = sec.feld_entschluesseln(geheim_enc) if geheim_enc else None
    erfolg = bool(geheimnis) and _totp_einloesen(db, benutzer_id, geheimnis, code)

    if not erfolg:
        erfolg = _wiederherstellungscode_einloesen(db, benutzer_id, code, ip)

    if not erfolg:
        _protokolliere(email, ip, False, "2fa_falsch")
        _fehlversuch_zaehlen(benutzer_id)
        raise AnmeldeFehler

    _vorgang_verbrauchen(db, vorgangs_token)
    return _sitzung_anlegen(db, benutzer_id, ip, user_agent)


def _wiederherstellungscode_einloesen(
    db: Session, benutzer_id: UUID, code: str, ip: str | None
) -> bool:
    """Prueft Wiederherstellungscodes.

    Jeder Vergleich ist eine Argon2-Rechnung. Bei zehn offenen Codes waeren
    das 0,66 Sekunden und 640 MB je Versuch — ein Hebel fuer Ueberlastung
    (Befund ZWEIFAKTOR-03). Deshalb wird nur geprueft, wenn der Code
    ueberhaupt die Form eines Wiederherstellungscodes hat.
    """
    normalisiert = code.strip().upper().replace(" ", "").replace("-", "")
    if len(normalisiert) != 8 or not normalisiert.isalnum():
        return False

    offene = db.execute(
        text(
            "SELECT id, code_hash FROM benutzer_wiederherstellungscode"
            " WHERE benutzer_id = :id AND verbraucht_am IS NULL"
        ),
        {"id": benutzer_id},
    ).all()
    for code_id, code_hash in offene:
        if sec.wiederherstellungscode_pruefen(code, code_hash):
            db.execute(
                text(
                    "UPDATE benutzer_wiederherstellungscode SET verbraucht_am = now()"
                    " WHERE id = :id AND verbraucht_am IS NULL"
                ),
                {"id": code_id},
            )
            _audit_eigenstaendig("WIEDERHERSTELLUNGSCODE_VERWENDET", benutzer_id, ip)
            return True
    return False


# ---------------------------------------------------------------------------
# Sitzungen
# ---------------------------------------------------------------------------
def _sitzung_anlegen(
    db: Session, benutzer_id: UUID, ip: str | None, user_agent: str | None
) -> str:
    roh, hash_wert = sec.sitzungstoken_erzeugen()
    db.execute(
        text(
            "INSERT INTO sitzung (benutzer_id, token_hash, laeuft_ab_am, ip,"
            " user_agent, reauth_am) VALUES (:b, :t, :ab, :ip, :ua, now())"
        ),
        {
            "b": benutzer_id,
            "t": hash_wert,
            "ab": sec.ablaufzeitpunkt(),
            "ip": ip,
            "ua": (user_agent or "")[:500],
        },
    )
    db.execute(
        text(
            "UPDATE benutzer SET fehlversuche = 0, gesperrt_bis = NULL,"
            " gesperrt_seit = NULL, letzter_login_am = now(), updated_at = now()"
            " WHERE id = :id"
        ),
        {"id": benutzer_id},
    )
    _protokolliere(None, ip, True, "ok")
    _audit_eigenstaendig("LOGIN", benutzer_id, ip)
    return roh


def sitzung_aufloesen(db: Session, rohtoken: str) -> Benutzer | None:
    if not rohtoken:
        return None
    zeile = db.execute(
        text(
            "SELECT s.id, s.letzte_aktivitaet, s.laeuft_ab_am, b.id, b.email,"
            "       b.mandant_id, b.totp_bestaetigt_am, b.aktiv"
            "  FROM sitzung s JOIN benutzer b ON b.id = s.benutzer_id"
            " WHERE s.token_hash = :t AND s.beendet_am IS NULL"
        ),
        {"t": sec.token_hashen(rohtoken)},
    ).first()
    if not zeile:
        return None

    sitzung_id, letzte, ablauf, benutzer_id, email, mandant_id, totp, aktiv = zeile
    if not aktiv or sec.ist_abgelaufen(letzte, ablauf):
        # In eigener Transaktion, damit der Vermerk auch dann bestehen bleibt,
        # wenn die Anfrage gleich darauf abgewiesen wird (Befund SITZUNG-06).
        with engine().begin() as verbindung:
            verbindung.execute(
                text(
                    "UPDATE sitzung SET beendet_am = now(),"
                    " beendet_grund = 'abgelaufen' WHERE id = :id"
                ),
                {"id": sitzung_id},
            )
        return None

    db.execute(
        text("UPDATE sitzung SET letzte_aktivitaet = now() WHERE id = :id"),
        {"id": sitzung_id},
    )
    return Benutzer(
        id=benutzer_id, email=email, mandant_id=mandant_id, totp_bestaetigt=bool(totp)
    )


def abmelden(db: Session, rohtoken: str, ip: str | None) -> None:
    zeile = db.execute(
        text(
            "UPDATE sitzung SET beendet_am = now(), beendet_grund = 'abmeldung'"
            " WHERE token_hash = :t AND beendet_am IS NULL RETURNING benutzer_id"
        ),
        {"t": sec.token_hashen(rohtoken)},
    ).first()
    if zeile:
        _audit_eigenstaendig("LOGOUT", zeile[0], ip)


def alle_sitzungen_beenden(
    db: Session, benutzer_id: UUID, grund: str, ip: str | None = None
) -> int:
    """Beendet alle offenen Sitzungen eines Nutzers.

    Noetig bei Passwortwechsel, Geraeteverlust und nach dem Einloesen eines
    Wiederherstellungscodes. Fehlte in der Erstfassung ganz (Befund SITZUNG-02).
    """
    anzahl = db.execute(
        text(
            "UPDATE sitzung SET beendet_am = now(), beendet_grund = :g"
            " WHERE benutzer_id = :b AND beendet_am IS NULL"
        ),
        {"b": benutzer_id, "g": grund[:100]},
    ).rowcount
    _audit_eigenstaendig("ALLE_SITZUNGEN_BEENDET", benutzer_id, ip)
    return anzahl


def reauth_frisch(db: Session, rohtoken: str) -> bool:
    """Fuer sensible Aktionen: Storno, Datenexport, Mandant loeschen.

    Prueft ausdruecklich auch, dass die Sitzung selbst noch gueltig ist —
    die Erstfassung sah nur auf den Zeitstempel (Befund SITZUNG-03).
    """
    zeile = db.execute(
        text(
            "SELECT reauth_am, letzte_aktivitaet, laeuft_ab_am FROM sitzung"
            " WHERE token_hash = :t AND beendet_am IS NULL"
        ),
        {"t": sec.token_hashen(rohtoken)},
    ).first()
    if not zeile or not zeile[0]:
        return False
    if sec.ist_abgelaufen(zeile[1], zeile[2]):
        return False
    grenze = timedelta(minutes=einstellungen().reauth_gueltig_minuten)
    return datetime.now(UTC) - zeile[0] < grenze


def reauth_bestaetigen(db: Session, rohtoken: str, passwort: str) -> bool:
    """Frische Passwortbestaetigung innerhalb einer laufenden Sitzung."""
    zeile = db.execute(
        text(
            "SELECT s.id, b.passwort_hash FROM sitzung s"
            "  JOIN benutzer b ON b.id = s.benutzer_id"
            " WHERE s.token_hash = :t AND s.beendet_am IS NULL"
        ),
        {"t": sec.token_hashen(rohtoken)},
    ).first()
    if not zeile:
        sec.passwort_pruefen(passwort, None)  # gleiche Laufzeit
        return False
    if not sec.passwort_pruefen(passwort, zeile[1]):
        return False
    db.execute(
        text("UPDATE sitzung SET reauth_am = now() WHERE id = :id"), {"id": zeile[0]}
    )
    return True


def passwort_und_code_bestaetigen(
    db: Session, rohtoken: str, benutzer_id: UUID, passwort: str, code: str
) -> bool:
    """Die strengste Bestaetigung: Passwort UND aktueller 2FA-Code, immer.

    Fuer Aktionen, deren Ergebnis ohne den Menschen weiterwirkt — ein
    Agent-Zugang bucht nach dem Ausstellen in seinem Namen, auch wenn die
    Sitzung laengst beendet ist (AGENT-ZUGANG-UI-01). Ein frisches Reauth aus
    den letzten Minuten reicht deshalb nicht, anders als beim Storno.

    Jeder Fehlschlag zaehlt als Fehlversuch und fuehrt wie bei der Anmeldung
    zur Sperre: Sonst liesse sich mit einer gestohlenen Sitzung das Passwort
    hier beliebig oft durchprobieren. Wiederherstellungscodes gelten hier
    nicht; sie sind fuer den verlorenen Zweitfaktor da, nicht fuer neue
    Schluessel.
    """
    passwort_ok = bool(passwort) and reauth_bestaetigen(db, rohtoken, passwort)
    zeile = db.execute(
        text(
            "SELECT totp_secret_enc FROM benutzer"
            " WHERE id = :id AND totp_bestaetigt_am IS NOT NULL"
        ),
        {"id": benutzer_id},
    ).first()
    geheimnis = sec.feld_entschluesseln(zeile[0]) if zeile and zeile[0] else None
    # Den Code nur pruefen (und damit verbrauchen), wenn das Passwort stimmt.
    code_ok = passwort_ok and bool(geheimnis) and _totp_einloesen(
        db, benutzer_id, geheimnis, code or ""
    )
    if not code_ok:
        _fehlversuch_zaehlen(benutzer_id)
        return False
    return True


# ---------------------------------------------------------------------------
# Direkteinstieg fuer die Entwicklung
# ---------------------------------------------------------------------------
def direkt_anmelden(
    db: Session, email: str, ip: str | None, user_agent: str | None
) -> str:
    """Legt eine Sitzung an, ohne Passwort und ohne zweiten Faktor.

    **Nur fuer die Entwicklung.** Der Aufrufer ist `api/entwicklung.py`, und
    dieser Router wird in Produktion nicht einmal eingehaengt — die Pruefung
    steht trotzdem noch einmal hier, weil die Funktion sonst allein auf eine
    Zusage anderswo vertraut.

    Warum das hier steht und nicht im Router: Eine Sitzung entsteht in diesem
    Projekt an genau einer Stelle (`_sitzung_anlegen`). Sie ein zweites Mal
    auszuschreiben hiesse, Ablauffrist, Ratenbegrenzungs-Rueckstellung und
    Protokolleintrag zu verdoppeln — und die zweite Kopie waere die, die beim
    naechsten Umbau vergessen wird.

    Protokolliert wird wie jede andere Anmeldung, zusaetzlich mit einem
    eigenen Audit-Eintrag: Im Protokoll muss zu erkennen sein, dass diese
    Sitzung ohne zweiten Faktor entstanden ist.
    """
    if einstellungen().ist_produktion:
        raise AnmeldeFehler

    benutzer_id = db.execute(
        text("SELECT id FROM benutzer WHERE email = :e"), {"e": email.strip().lower()}
    ).scalar()
    if benutzer_id is None:
        raise AnmeldeFehler

    token = _sitzung_anlegen(db, benutzer_id, ip, user_agent)
    _audit_eigenstaendig("LOGIN_DIREKT_ENTWICKLUNG", benutzer_id, ip)
    return token

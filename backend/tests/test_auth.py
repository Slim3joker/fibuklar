"""Tests der Anmeldelogik.

Jeder Test in der zweiten Haelfte dieser Datei gehoert zu einem Befund aus dem
Sicherheitsreview vom 24.08.2026. Wird einer davon rot, ist eine Haertung
verlorengegangen.

Die Erstfassung hatte eine schwache Stelle in den Tests selbst: Sie liefen mit
einer eigenen Session, die selbst committete. Dadurch fiel nicht auf, dass die
Fehlversuchszaehlung im echten Anfragepfad zurueckgerollt wurde. Die Tests hier
laufen deshalb bewusst ueber `db_sitzung()`, also ueber dieselbe Klammer wie
eine echte Anfrage.
"""
from __future__ import annotations

import os
import time
from datetime import UTC, datetime

import pyotp
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
# Hart setzen, nicht setdefault: conftest hat die .env bereits geladen, sonst
# laufen die eigenen Transaktionen von auth.py gegen die Entwicklungsdatenbank.
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.core.db import db_sitzung  # noqa: E402
from app.services import auth  # noqa: E402

PASSWORT = "einSicheresPasswort2026"


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
        s.commit()
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def konto(db):
    """Konto mit vollstaendig eingerichtetem zweitem Faktor."""
    email = f"test-{sec.secrets.token_hex(6)}@example.de"
    einrichtung = auth.registrieren(db, email, PASSWORT)
    geheimnis, _ = auth.totp_einrichten(db, einrichtung)
    auth.totp_bestaetigen(db, einrichtung, pyotp.TOTP(geheimnis).now())
    benutzer_id = db.execute(
        text("SELECT id FROM benutzer WHERE lower(email) = :e"), {"e": email}
    ).scalar()
    _zeitschritte_freigeben(db, benutzer_id)
    db.commit()
    return benutzer_id, email, geheimnis


def _neuer_code(geheimnis: str, versatz: int = 0) -> str:
    """Frischer TOTP-Code. versatz verschiebt das Zeitfenster."""
    return pyotp.TOTP(geheimnis).at(int(time.time()) + versatz * 30)


def _zeitschritte_freigeben(db, benutzer_id) -> None:
    """Gibt verbrauchte TOTP-Zeitschritte wieder frei.

    Reines Testwerkzeug. Es gibt nur drei gueltige Zeitfenster, und der
    Replay-Schutz verbraucht sie. Ohne dieses Aufraeumen koennte ein Test sich
    nicht zweimal hintereinander anmelden, ohne 30 Sekunden zu warten. Der
    Schutz selbst wird in test_totp_code_gilt_nur_einmal geprueft — dort wird
    bewusst NICHT freigegeben.
    """
    db.execute(
        text("DELETE FROM totp_verbraucht WHERE benutzer_id = :id"), {"id": benutzer_id}
    )


def _anmelden(db, email: str, geheimnis: str, benutzer_id) -> str:
    """Vollstaendige Anmeldung ueber beide Schritte."""
    _zeitschritte_freigeben(db, benutzer_id)
    vorgang = auth.passwort_schritt(db, email, PASSWORT, None)
    return auth.zweiter_faktor_schritt(db, vorgang, _neuer_code(geheimnis), None)


# ---------------------------------------------------------------------------
# Grundfunktionen
# ---------------------------------------------------------------------------
def test_zu_kurzes_passwort_wird_abgelehnt(db):
    with pytest.raises(sec.PasswortZuKurz):
        auth.registrieren(db, "kurz@example.de", "nur11zeich")


def test_passwort_landet_nie_im_klartext(db, konto):
    benutzer_id, _, _ = konto
    hash_wert = db.execute(
        text("SELECT passwort_hash FROM benutzer WHERE id = :id"), {"id": benutzer_id}
    ).scalar()
    assert PASSWORT not in hash_wert
    assert hash_wert.startswith("$argon2id$")
    assert "m=65536" in hash_wert and "t=3" in hash_wert and "p=4" in hash_wert


def test_vollstaendige_anmeldung(db, konto):
    benutzer_id, email, geheimnis = konto
    sitzungstoken = _anmelden(db, email, geheimnis, benutzer_id)
    db.commit()
    benutzer = auth.sitzung_aufloesen(db, sitzungstoken)
    assert benutzer is not None and benutzer.email == email


def test_totp_geheimnis_liegt_verschluesselt_in_der_db(db, konto):
    benutzer_id, _, geheimnis = konto
    roh = db.execute(
        text("SELECT totp_secret_enc FROM benutzer WHERE id = :id"), {"id": benutzer_id}
    ).scalar()
    assert geheimnis.encode() not in bytes(roh)
    assert sec.feld_entschluesseln(roh) == geheimnis


# ---------------------------------------------------------------------------
# SITZUNG-01 — die Anmeldeschritte muessen aneinander gebunden sein
# ---------------------------------------------------------------------------
def test_zweiter_faktor_ohne_passwortschritt_scheitert(db, konto):
    """Der schwerste Befund: Wer eine Benutzer-ID kannte und einen Faktor
    besass, bekam eine Sitzung, ohne je ein Passwort geliefert zu haben."""
    _, _, geheimnis = konto
    with pytest.raises(auth.AnmeldeFehler):
        auth.zweiter_faktor_schritt(db, "erfundenes-vorgangstoken", _neuer_code(geheimnis), None)


def test_vorgangstoken_gilt_nur_einmal(db, konto):
    benutzer_id, email, geheimnis = konto
    vorgang = auth.passwort_schritt(db, email, PASSWORT, None)
    auth.zweiter_faktor_schritt(db, vorgang, _neuer_code(geheimnis), None)
    db.commit()
    _zeitschritte_freigeben(db, benutzer_id)
    with pytest.raises(auth.AnmeldeFehler):
        auth.zweiter_faktor_schritt(db, vorgang, _neuer_code(geheimnis), None)


def test_einrichtungstoken_oeffnet_keine_sitzung(db, konto):
    """Ein Token fuer die 2FA-Einrichtung darf nicht als Anmeldevorgang taugen."""
    _, email, geheimnis = konto
    einrichtung = auth.registrieren(db, f"neu-{sec.secrets.token_hex(4)}@example.de", PASSWORT)
    db.commit()
    with pytest.raises(auth.AnmeldeFehler):
        auth.zweiter_faktor_schritt(db, einrichtung, _neuer_code(geheimnis), None)


# ---------------------------------------------------------------------------
# LECKS-01 / LECKS-02 — kein Passwort-Orakel
# ---------------------------------------------------------------------------
def test_gesperrtes_konto_meldet_dasselbe_wie_falsches_passwort(db, konto):
    """Frueher wurde KontoGesperrt nur bei RICHTIGEM Passwort geworfen. Damit
    konnte ein Angreifer ein Konto absichtlich sperren und dann am Umschlagen
    der Fehlermeldung das richtige Passwort erkennen."""
    benutzer_id, email, _ = konto
    db.execute(
        text(
            "UPDATE benutzer SET gesperrt_bis = now() + interval '15 minutes',"
            " gesperrt_seit = now() WHERE id = :id"
        ),
        {"id": benutzer_id},
    )
    db.commit()

    with pytest.raises(auth.AnmeldeFehler) as mit_richtigem:
        auth.passwort_schritt(db, email, PASSWORT, None)
    with pytest.raises(auth.AnmeldeFehler) as mit_falschem:
        auth.passwort_schritt(db, email, "voelligFalsch123456", None)
    assert str(mit_richtigem.value) == str(mit_falschem.value)


def test_konto_ohne_zweiten_faktor_meldet_dasselbe(db):
    """Frueher verriet ZweiterFaktorNoetig, dass das Passwort stimmte."""
    email = f"ohne2fa-{sec.secrets.token_hex(4)}@example.de"
    auth.registrieren(db, email, PASSWORT)
    db.commit()

    with pytest.raises(auth.AnmeldeFehler) as mit_richtigem:
        auth.passwort_schritt(db, email, PASSWORT, None)
    with pytest.raises(auth.AnmeldeFehler) as mit_falschem:
        auth.passwort_schritt(db, email, "voelligFalsch123456", None)
    assert str(mit_richtigem.value) == str(mit_falschem.value)


def test_unbekannte_adresse_meldet_dasselbe(db, konto):
    _, email, _ = konto
    with pytest.raises(auth.AnmeldeFehler) as bekannt:
        auth.passwort_schritt(db, email, "voelligFalsch123456", None)
    # Die Adresse muss je Lauf verschieden sein. Die Kontogrenze der
    # Ratenbegrenzung (MAX_JE_KONTO = 10 je 15 Minuten) zaehlt ueber den
    # SHA-256 der Adresse und damit laufuebergreifend: Eine fest verdrahtete
    # Adresse sammelt bei jedem Suitelauf einen Fehlversuch, und ab dem
    # sechsten Lauf im Fenster antwortet der Anmeldepfad 429 statt 401 —
    # der Test wird rot, ohne dass sich am Produktionscode etwas geaendert
    # haette. Unbekannt ist die Adresse so oder so.
    with pytest.raises(auth.AnmeldeFehler) as unbekannt:
        auth.passwort_schritt(
            db,
            f"gibtsnicht-{sec.secrets.token_hex(4)}@example.de",
            "voelligFalsch123456",
            None,
        )
    assert str(bekannt.value) == str(unbekannt.value)


def test_registrierung_verraet_keine_vorhandene_adresse(db, konto):
    """Die Registrierung darf kein Verzeichnis bestehender Konten sein."""
    _, email, _ = konto
    token = auth.registrieren(db, email, PASSWORT)
    db.commit()
    assert isinstance(token, str) and len(token) > 20
    # Das Attrappentoken gehoert zu keinem Vorgang
    with pytest.raises(auth.AnmeldeFehler):
        auth.totp_einrichten(db, token)


# ---------------------------------------------------------------------------
# DATEN-01 / KRYPTO-01 — Zaehlung muss den Rollback ueberleben
# ---------------------------------------------------------------------------
def test_fehlversuche_ueberleben_den_rollback(konto):
    """Der Kern des Befunds: Zaehler und Protokoll lagen in derselben
    Transaktion, aus der gleich darauf die Ausnahme flog — und wurden vom
    Rollback wieder verworfen. Dieser Test laeuft ueber db_sitzung(), also
    genau die Klammer, die eine echte Anfrage benutzt."""
    benutzer_id, email, _ = konto

    for _ in range(3):
        with pytest.raises(auth.AnmeldeFehler), db_sitzung() as sitzung:
            auth.passwort_schritt(sitzung, email, "immerFalsch1234567", None)

    with db_sitzung() as pruef:
        zaehler = pruef.execute(
            text("SELECT fehlversuche FROM benutzer WHERE id = :id"), {"id": benutzer_id}
        ).scalar()
        protokoll = pruef.execute(
            text("SELECT count(*) FROM anmeldeversuch WHERE email_hash = :h"),
            {"h": sec.email_hashen(email)},
        ).scalar()

    assert zaehler == 3, f"Fehlversuche wurden zurueckgerollt (Stand {zaehler}, erwartet 3)"
    assert protokoll >= 3, "Anmeldeprotokoll wurde zurueckgerollt"


def test_sperre_greift_nach_fuenf_fehlversuchen(konto):
    benutzer_id, email, _ = konto
    for _ in range(5):
        with pytest.raises(auth.AnmeldeFehler), db_sitzung() as sitzung:
            auth.passwort_schritt(sitzung, email, "immerFalsch1234567", None)

    with db_sitzung() as pruef:
        gesperrt_bis = pruef.execute(
            text("SELECT gesperrt_bis FROM benutzer WHERE id = :id"), {"id": benutzer_id}
        ).scalar()
    assert gesperrt_bis is not None and gesperrt_bis > datetime.now(UTC)


# ---------------------------------------------------------------------------
# DATEN-02 — eine laufende Sperre darf nicht verlaengert werden
# ---------------------------------------------------------------------------
def test_laufende_sperre_wird_nicht_verlaengert(konto):
    """Sonst kann ein Angreifer mit einer Anfrage alle paar Minuten den
    Kontoinhaber dauerhaft aussperren."""
    benutzer_id, email, _ = konto
    for _ in range(5):
        with pytest.raises(auth.AnmeldeFehler), db_sitzung() as sitzung:
            auth.passwort_schritt(sitzung, email, "immerFalsch1234567", None)

    with db_sitzung() as pruef:
        erste = pruef.execute(
            text("SELECT gesperrt_bis FROM benutzer WHERE id = :id"), {"id": benutzer_id}
        ).scalar()

    for _ in range(3):
        with pytest.raises(auth.AnmeldeFehler), db_sitzung() as sitzung:
            auth.passwort_schritt(sitzung, email, "immerFalsch1234567", None)

    with db_sitzung() as pruef:
        zweite = pruef.execute(
            text("SELECT gesperrt_bis FROM benutzer WHERE id = :id"), {"id": benutzer_id}
        ).scalar()

    assert erste == zweite, "Die Sperre wurde verlaengert — dauerhaftes Aussperren moeglich"


# ---------------------------------------------------------------------------
# ZWEIFAKTOR-01 — TOTP ist ein Einmalpasswort
# ---------------------------------------------------------------------------
def test_totp_code_gilt_nur_einmal(db, konto):
    """Ohne Verbrauchsvermerk blieb ein abgefangener Code bis zu 90 Sekunden
    lang ein normales Passwort."""
    _, email, geheimnis = konto
    code = _neuer_code(geheimnis)

    vorgang = auth.passwort_schritt(db, email, PASSWORT, None)
    auth.zweiter_faktor_schritt(db, vorgang, code, None)
    db.commit()

    # Bewusst OHNE Freigabe der Zeitschritte: genau das ist der Replay-Schutz
    vorgang2 = auth.passwort_schritt(db, email, PASSWORT, None)
    with pytest.raises(auth.AnmeldeFehler):
        auth.zweiter_faktor_schritt(db, vorgang2, code, None)


def test_verbrauchter_zeitschritt_steht_in_der_db(db, konto):
    benutzer_id, email, geheimnis = konto
    _anmelden(db, email, geheimnis, benutzer_id)
    db.commit()
    anzahl = db.execute(
        text("SELECT count(*) FROM totp_verbraucht WHERE benutzer_id = :id"),
        {"id": benutzer_id},
    ).scalar()
    assert anzahl >= 1


# ---------------------------------------------------------------------------
# ZWEIFAKTOR-05 — der bestehende Faktor darf nicht sofort sterben
# ---------------------------------------------------------------------------
def test_neueinrichtung_laesst_alten_faktor_gueltig(db, konto):
    """Frueher schaltete totp_einrichten den bisherigen Authenticator sofort ab —
    ein Angreifer mit kurzzeitigem Zugriff konnte den Kunden aussperren."""
    benutzer_id, email, altes_geheimnis = konto
    einrichtung = auth._vorgang_anlegen(
        db, benutzer_id, None, "EINRICHTUNG", auth.timedelta(hours=1)
    )
    neues_geheimnis, _ = auth.totp_einrichten(db, einrichtung)
    db.commit()

    assert neues_geheimnis != altes_geheimnis
    aktiv = db.execute(
        text("SELECT totp_secret_enc, totp_bestaetigt_am FROM benutzer WHERE id = :id"),
        {"id": benutzer_id},
    ).first()
    assert sec.feld_entschluesseln(aktiv[0]) == altes_geheimnis, "Alter Faktor wurde ueberschrieben"
    assert aktiv[1] is not None, "Der zweite Faktor wurde abgeschaltet"

    token = _anmelden(db, email, altes_geheimnis, benutzer_id)
    assert token, "Anmeldung mit dem alten Faktor muss weiter moeglich sein"


# ---------------------------------------------------------------------------
# SITZUNG-02 — Sitzungen muessen widerrufbar sein
# ---------------------------------------------------------------------------
def test_alle_sitzungen_beenden(db, konto):
    benutzer_id, email, geheimnis = konto
    tokens = [_anmelden(db, email, geheimnis, benutzer_id) for _ in range(2)]
    db.commit()

    benutzer = auth.sitzung_aufloesen(db, tokens[0])
    assert benutzer is not None
    auth.alle_sitzungen_beenden(db, benutzer.id, "test")
    db.commit()
    for token in tokens:
        assert auth.sitzung_aufloesen(db, token) is None


# ---------------------------------------------------------------------------
# Wiederherstellungscodes
# ---------------------------------------------------------------------------
def test_wiederherstellungscode_ersetzt_den_zweiten_faktor(db):
    email = f"wh-{sec.secrets.token_hex(4)}@example.de"
    einrichtung = auth.registrieren(db, email, PASSWORT)
    geheimnis, _ = auth.totp_einrichten(db, einrichtung)
    codes, _ = auth.totp_bestaetigen(db, einrichtung, pyotp.TOTP(geheimnis).now())
    db.commit()

    vorgang = auth.passwort_schritt(db, email, PASSWORT, None)
    token = auth.zweiter_faktor_schritt(db, vorgang, codes[0], None)
    assert token


def test_wiederherstellungscode_gilt_nur_einmal(db):
    email = f"wh2-{sec.secrets.token_hex(4)}@example.de"
    einrichtung = auth.registrieren(db, email, PASSWORT)
    geheimnis, _ = auth.totp_einrichten(db, einrichtung)
    codes, _ = auth.totp_bestaetigen(db, einrichtung, pyotp.TOTP(geheimnis).now())
    db.commit()

    vorgang = auth.passwort_schritt(db, email, PASSWORT, None)
    auth.zweiter_faktor_schritt(db, vorgang, codes[0], None)
    db.commit()

    vorgang2 = auth.passwort_schritt(db, email, PASSWORT, None)
    with pytest.raises(auth.AnmeldeFehler):
        auth.zweiter_faktor_schritt(db, vorgang2, codes[0], None)


def test_wiederherstellungscodes_stehen_nur_als_hash_in_der_db(db):
    email = f"wh3-{sec.secrets.token_hex(4)}@example.de"
    einrichtung = auth.registrieren(db, email, PASSWORT)
    geheimnis, _ = auth.totp_einrichten(db, einrichtung)
    codes, _ = auth.totp_bestaetigen(db, einrichtung, pyotp.TOTP(geheimnis).now())
    db.commit()

    benutzer_id = db.execute(
        text("SELECT id FROM benutzer WHERE lower(email) = :e"), {"e": email}
    ).scalar()
    gespeichert = (
        db.execute(
            text(
                "SELECT code_hash FROM benutzer_wiederherstellungscode"
                " WHERE benutzer_id = :id"
            ),
            {"id": benutzer_id},
        )
        .scalars()
        .all()
    )
    for klar in codes:
        assert klar not in gespeichert
        assert klar.replace("-", "") not in gespeichert
    assert all(h.startswith("$argon2id$") for h in gespeichert)


# ---------------------------------------------------------------------------
# Sitzungen
# ---------------------------------------------------------------------------
def test_sitzung_speichert_nur_den_hash(db, konto):
    benutzer_id, email, geheimnis = konto
    roh = _anmelden(db, email, geheimnis, benutzer_id)
    db.commit()
    assert (
        db.execute(
            text("SELECT count(*) FROM sitzung WHERE token_hash = :t"), {"t": roh}
        ).scalar()
        == 0
    ), "Der Rohtoken steht in der Datenbank"
    assert (
        db.execute(
            text("SELECT count(*) FROM sitzung WHERE token_hash = :t"),
            {"t": sec.token_hashen(roh)},
        ).scalar()
        == 1
    )


def test_abgelaufene_sitzung_wird_abgewiesen(db, konto):
    benutzer_id, email, geheimnis = konto
    roh = _anmelden(db, email, geheimnis, benutzer_id)
    db.execute(
        text(
            "UPDATE sitzung SET laeuft_ab_am = now() - interval '1 minute'"
            " WHERE token_hash = :t"
        ),
        {"t": sec.token_hashen(roh)},
    )
    db.commit()
    assert auth.sitzung_aufloesen(db, roh) is None


def _leerlauf_setzen(db, roh, minuten):
    db.execute(
        text(
            "UPDATE sitzung SET letzte_aktivitaet = now() - make_interval(mins => :m)"
            " WHERE token_hash = :t"
        ),
        {"t": sec.token_hashen(roh), "m": minuten},
    )
    db.commit()


def test_inaktivitaet_beendet_die_sitzung(db, konto):
    """Gemessen an der eingestellten Grenze, nicht an einer Zahl im Test — die
    Grenze ist eine Einstellung (SITZUNG-04)."""
    benutzer_id, email, geheimnis = konto
    grenze = sec.einstellungen().session_idle_minuten
    roh = _anmelden(db, email, geheimnis, benutzer_id)
    _leerlauf_setzen(db, roh, grenze + 1)
    assert auth.sitzung_aufloesen(db, roh) is None


def test_pause_unter_der_grenze_meldet_nicht_ab(db, konto):
    benutzer_id, email, geheimnis = konto
    grenze = sec.einstellungen().session_idle_minuten
    roh = _anmelden(db, email, geheimnis, benutzer_id)
    _leerlauf_setzen(db, roh, grenze - 1)
    assert auth.sitzung_aufloesen(db, roh) is not None


def test_vorgabe_ist_ein_arbeitstag():
    """SITZUNG-04: 24 Stunden Leerlauf, 24 Stunden absolut — als Vorgabe im
    Code, unabhängig davon, was eine lokale .env einstellt."""
    from app.core.config import Einstellungen

    felder = Einstellungen.model_fields
    assert felder["session_idle_minuten"].default == 24 * 60
    assert felder["session_absolut_stunden"].default == 24


def test_erfundener_token_ergibt_keine_sitzung(db):
    assert auth.sitzung_aufloesen(db, "voellig-erfundener-token") is None
    assert auth.sitzung_aufloesen(db, "") is None


# ---------------------------------------------------------------------------
# SITZUNG-03 — Re-Auth muss den Sitzungszustand mitpruefen
# ---------------------------------------------------------------------------
def test_reauth_gilt_nicht_fuer_beendete_sitzung(db, konto):
    benutzer_id, email, geheimnis = konto
    roh = _anmelden(db, email, geheimnis, benutzer_id)
    db.commit()
    assert auth.reauth_frisch(db, roh) is True

    auth.abmelden(db, roh, None)
    db.commit()
    assert auth.reauth_frisch(db, roh) is False


# ---------------------------------------------------------------------------
# Protokollierung
# ---------------------------------------------------------------------------
def test_email_steht_nur_als_hash_im_versuchsprotokoll(db, konto):
    _, email, _ = konto
    with pytest.raises(auth.AnmeldeFehler):
        auth.passwort_schritt(db, email, "falschesPasswort1234", None)
    db.commit()
    roh = db.execute(
        text("SELECT email_hash FROM anmeldeversuch ORDER BY id DESC LIMIT 1")
    ).scalar()
    assert roh != email
    assert roh == sec.email_hashen(email)

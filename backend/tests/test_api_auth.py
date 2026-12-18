"""Tests der HTTP-Schnittstelle.

Geprueft wird vor allem, was die Schicht NICHT tut: keine unterschiedlichen
Antworten je nach Fehlerursache, keine Geheimnisse in der Antwort, keine
Schemadetails in Fehlermeldungen.
"""
from __future__ import annotations

import os

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.core.db import db_sitzung  # noqa: E402
from app.main import app  # noqa: E402

PASSWORT = "einSicheresPasswort2026"


@pytest.fixture()
def klient():
    with TestClient(app) as c:
        # CSRF-Token holen und fuer alle Folgeanfragen mitschicken
        antwort = c.get("/api/auth/csrf")
        c.headers.update({"X-CSRF-Token": antwort.json()["csrf_token"]})
        yield c


@pytest.fixture()
def frische_email():
    return f"api-{sec.secrets.token_hex(6)}@example.de"


def _konto_anlegen(klient, email: str) -> tuple[str, str]:
    """Registriert und richtet 2FA ein. Gibt (geheimnis, ein Wiederherstellungscode)."""
    antwort = klient.post(
        "/api/auth/registrieren", json={"email": email, "passwort": PASSWORT}
    )
    assert antwort.status_code == 201, antwort.text
    token = antwort.json()["einrichtungstoken"]

    antwort = klient.post("/api/auth/2fa/einrichten", json={"einrichtungstoken": token})
    assert antwort.status_code == 200, antwort.text
    geheimnis = antwort.json()["geheimnis"]

    antwort = klient.post(
        "/api/auth/2fa/bestaetigen",
        json={"einrichtungstoken": token, "code": pyotp.TOTP(geheimnis).now()},
    )
    assert antwort.status_code == 200, antwort.text
    codes = antwort.json()["wiederherstellungscodes"]

    # Der bei der Bestaetigung verbrauchte Zeitschritt wird fuer die Tests
    # freigegeben — es gibt nur drei gueltige Fenster.
    with db_sitzung() as db:
        db.execute(
            text(
                "DELETE FROM totp_verbraucht WHERE benutzer_id ="
                " (SELECT id FROM benutzer WHERE lower(email) = :e)"
            ),
            {"e": email.lower()},
        )
    return geheimnis, codes[0]


def _anmelden(klient, email: str, geheimnis: str):
    antwort = klient.post(
        "/api/auth/anmelden", json={"email": email, "passwort": PASSWORT}
    )
    assert antwort.status_code == 200, antwort.text
    vorgang = antwort.json()["vorgang"]
    return klient.post(
        "/api/auth/anmelden/2fa",
        json={"vorgang": vorgang, "code": pyotp.TOTP(geheimnis).now()},
    )


# ---------------------------------------------------------------------------
# Vollstaendiger Ablauf
# ---------------------------------------------------------------------------
def test_registrieren_einrichten_anmelden(klient, frische_email):
    geheimnis, _ = _konto_anlegen(klient, frische_email)
    antwort = _anmelden(klient, frische_email, geheimnis)
    assert antwort.status_code == 200
    assert antwort.json()["status"] == "angemeldet"

    ich = klient.get("/api/auth/ich")
    assert ich.status_code == 200
    assert ich.json()["email"] == frische_email
    assert ich.json()["zweiter_faktor_aktiv"] is True


def test_abmelden_beendet_die_sitzung(klient, frische_email):
    geheimnis, _ = _konto_anlegen(klient, frische_email)
    _anmelden(klient, frische_email, geheimnis)
    assert klient.get("/api/auth/ich").status_code == 200

    assert klient.post("/api/auth/abmelden").status_code == 200
    assert klient.get("/api/auth/ich").status_code == 401


def test_ohne_anmeldung_kein_zugriff(klient):
    assert klient.get("/api/auth/ich").status_code == 401


# ---------------------------------------------------------------------------
# Das Sitzungscookie
# ---------------------------------------------------------------------------
def test_sitzungscookie_ist_httponly_und_samesite_strict(klient, frische_email):
    geheimnis, _ = _konto_anlegen(klient, frische_email)
    antwort = _anmelden(klient, frische_email, geheimnis)
    rohkopfzeile = antwort.headers.get("set-cookie", "")
    assert "fibuklar_sitzung=" in rohkopfzeile
    assert "HttpOnly" in rohkopfzeile, "Ohne HttpOnly kann ein XSS die Sitzung stehlen"
    assert "SameSite=strict" in rohkopfzeile.replace("Strict", "strict")


def test_sitzungstoken_steht_nicht_im_antworttext(klient, frische_email):
    geheimnis, _ = _konto_anlegen(klient, frische_email)
    antwort = _anmelden(klient, frische_email, geheimnis)
    cookie = klient.cookies.get("fibuklar_sitzung")
    assert cookie and cookie not in antwort.text


# ---------------------------------------------------------------------------
# Kein Passwort-Orakel ueber HTTP
# ---------------------------------------------------------------------------
def test_alle_fehlerfaelle_antworten_identisch(klient, frische_email):
    """Der Kern von LECKS-01 und LECKS-02, hier auf HTTP-Ebene geprueft:
    Statuscode UND Text muessen in allen Fehlerfaellen gleich sein."""
    geheimnis, _ = _konto_anlegen(klient, frische_email)

    falsches_passwort = klient.post(
        "/api/auth/anmelden", json={"email": frische_email, "passwort": "falsch1234567"}
    )
    # Die Adresse muss je Lauf verschieden sein. Die Kontogrenze der
    # Ratenbegrenzung (MAX_JE_KONTO = 10 je 15 Minuten) zaehlt ueber den
    # SHA-256 der Adresse und damit laufuebergreifend: Eine fest verdrahtete
    # Adresse sammelt bei jedem Suitelauf einen Fehlversuch, und ab dem
    # sechsten Lauf im Fenster antwortet der Anmeldepfad 429 statt 401 —
    # der Test wird rot, ohne dass sich am Produktionscode etwas geaendert
    # haette. Unbekannt ist die Adresse so oder so.
    unbekannte_adresse = klient.post(
        "/api/auth/anmelden",
        json={
            "email": f"gibtsnicht-{sec.secrets.token_hex(4)}@example.de",
            "passwort": "falsch1234567",
        },
    )
    ohne_2fa_email = f"o2fa-{sec.secrets.token_hex(4)}@example.de"
    klient.post(
        "/api/auth/registrieren", json={"email": ohne_2fa_email, "passwort": PASSWORT}
    )
    richtiges_passwort_ohne_2fa = klient.post(
        "/api/auth/anmelden", json={"email": ohne_2fa_email, "passwort": PASSWORT}
    )

    antworten = [falsches_passwort, unbekannte_adresse, richtiges_passwort_ohne_2fa]
    assert {a.status_code for a in antworten} == {401}
    assert len({a.json()["detail"] for a in antworten}) == 1, (
        "Die Fehlermeldungen unterscheiden sich und verraten die Ursache"
    )


def test_registrierung_verraet_bestehende_adresse_nicht(klient, frische_email):
    erste = klient.post(
        "/api/auth/registrieren", json={"email": frische_email, "passwort": PASSWORT}
    )
    zweite = klient.post(
        "/api/auth/registrieren", json={"email": frische_email, "passwort": PASSWORT}
    )
    assert erste.status_code == zweite.status_code == 201
    assert set(erste.json()) == set(zweite.json())


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------
def test_ohne_csrf_token_kein_schreibzugriff(frische_email):
    with TestClient(app) as roh:
        antwort = roh.post(
            "/api/auth/registrieren",
            json={"email": frische_email, "passwort": PASSWORT},
        )
        assert antwort.status_code == 403


def test_falsches_csrf_token_wird_abgewiesen(klient, frische_email):
    klient.headers.update({"X-CSRF-Token": "voellig-falscher-wert"})
    antwort = klient.post(
        "/api/auth/registrieren", json={"email": frische_email, "passwort": PASSWORT}
    )
    assert antwort.status_code == 403


# ---------------------------------------------------------------------------
# Zweiter Faktor ueber HTTP
# ---------------------------------------------------------------------------
def test_zweiter_faktor_ohne_vorgang_scheitert(klient, frische_email):
    geheimnis, _ = _konto_anlegen(klient, frische_email)
    antwort = klient.post(
        "/api/auth/anmelden/2fa",
        json={"vorgang": "erfundenes-token-lang-genug", "code": pyotp.TOTP(geheimnis).now()},
    )
    assert antwort.status_code == 401
    assert "fibuklar_sitzung" not in antwort.headers.get("set-cookie", "")


def test_wiederherstellungscode_funktioniert_ueber_http(klient, frische_email):
    _, code = _konto_anlegen(klient, frische_email)
    antwort = klient.post(
        "/api/auth/anmelden", json={"email": frische_email, "passwort": PASSWORT}
    )
    vorgang = antwort.json()["vorgang"]
    antwort = klient.post(
        "/api/auth/anmelden/2fa", json={"vorgang": vorgang, "code": code}
    )
    assert antwort.status_code == 200


# ---------------------------------------------------------------------------
# Sicherheitskopfzeilen und Fehlerbehandlung
# ---------------------------------------------------------------------------
def test_sicherheitskopfzeilen_sind_gesetzt(klient):
    antwort = klient.get("/api/gesundheit")
    assert antwort.headers["X-Content-Type-Options"] == "nosniff"
    assert antwort.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in antwort.headers["Content-Security-Policy"]


def test_nur_die_belegdatei_darf_eingebettet_werden(klient):
    """Die Einbettungs-Ausnahme gilt fuer GENAU eine Route.

    Wer bucht, muss auf den Beleg sehen koennen, ohne die halb ausgefuellte
    Maske zu verlassen. Dafuer darf `/api/beleg/{id}` in einem Rahmen der
    eigenen Anwendung stehen — `SAMEORIGIN` statt `DENY`.

    Dieser Test haelt die Grenze fest. Die Gefahr ist nicht die Ausnahme
    selbst, sondern dass sie wandert: Ein `startswith("/api/beleg")` ohne den
    abschliessenden Schraegstrich wuerde auch die Belegliste einbettbar
    machen, und eine Pruefung ohne Methode auch den Upload. Beides steht hier
    ausdruecklich drin.

    Der Abruf selbst braucht eine Anmeldung; 401 oder 404 ist hier die
    erwartete Antwort. Geprueft werden die Kopfzeilen, nicht der Inhalt —
    die Middleware setzt sie auf jede Antwort.
    """
    # Die Datei: eingebettet erlaubt, aber nur auf eigener Herkunft.
    datei = klient.get("/api/beleg/00000000-0000-0000-0000-000000000000")
    assert datei.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in datei.headers["Content-Security-Policy"]

    # Die Liste: unveraendert streng.
    liste = klient.get("/api/belege")
    assert liste.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in liste.headers["Content-Security-Policy"]

    # Ein Unterpfad der Belegroute: ebenfalls streng.
    lesen = klient.post("/api/beleg/00000000-0000-0000-0000-000000000000/lesen")
    assert lesen.headers["X-Frame-Options"] == "DENY"

    # Der Upload teilt sich den Pfad, aber nicht die Methode.
    upload = klient.post("/api/beleg")
    assert upload.headers["X-Frame-Options"] == "DENY"


def test_eingabefehler_spiegelt_das_passwort_nicht_zurueck(klient):
    """Die Standardantwort von FastAPI gibt den Eingabewert zurueck — bei einer
    Anmeldung waere das das Passwort, das dann in Proxy-Protokollen landet."""
    antwort = klient.post(
        "/api/auth/anmelden", json={"email": "keine-email", "passwort": "geheimnis12345"}
    )
    assert antwort.status_code == 422
    assert "geheimnis12345" not in antwort.text


def test_gesundheitsanzeige_verraet_keine_version(klient):
    antwort = klient.get("/api/gesundheit")
    assert antwort.json() == {"status": "ok"}


def test_nach_einrichtung_sofort_angemeldet(klient, frische_email):
    """Der Wiederverwendungsschutz verbraucht bei der Bestaetigung den aktuellen
    Code. Ohne sofortige Sitzung waere der Nutzer bis zu 30 Sekunden ausgesperrt,
    weil er noch denselben Code auf dem Display hat."""
    antwort = klient.post(
        "/api/auth/registrieren", json={"email": frische_email, "passwort": PASSWORT}
    )
    token = antwort.json()["einrichtungstoken"]
    geheimnis = klient.post(
        "/api/auth/2fa/einrichten", json={"einrichtungstoken": token}
    ).json()["geheimnis"]

    antwort = klient.post(
        "/api/auth/2fa/bestaetigen",
        json={"einrichtungstoken": token, "code": pyotp.TOTP(geheimnis).now()},
    )
    assert antwort.status_code == 200
    assert antwort.json()["angemeldet"] is True
    assert "fibuklar_sitzung" in antwort.headers.get("set-cookie", "")
    assert klient.get("/api/auth/ich").status_code == 200


def test_dokumentation_laedt_keine_fremden_quellen(klient):
    """FastAPI laedt die Swagger-Oberflaeche standardmaessig von cdn.jsdelivr.net
    und das Symbol von fastapi.tiangolo.com. Beides widerspricht der Vorgabe,
    keine fremden CDN einzubinden — und die strenge CSP blockiert es ohnehin,
    sodass die Seite leer bliebe."""
    antwort = klient.get("/docs")
    assert antwort.status_code == 200
    assert "jsdelivr" not in antwort.text
    assert "tiangolo" not in antwort.text
    assert "/static/swagger/swagger-ui-bundle.js" in antwort.text
    for datei in ("swagger-ui-bundle.js", "swagger-ui.css", "favicon.svg"):
        assert klient.get(f"/static/swagger/{datei}").status_code == 200


def test_strenge_csp_gilt_weiterhin_fuer_die_api(klient):
    """Die Lockerung darf ausschliesslich die Dokumentationsseite betreffen."""
    api = klient.get("/api/gesundheit").headers["Content-Security-Policy"]
    assert "unsafe-inline" not in api
    doku = klient.get("/docs").headers["Content-Security-Policy"]
    assert "unsafe-inline" in doku

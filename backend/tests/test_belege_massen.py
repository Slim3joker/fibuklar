"""Massen-Upload des Belegeingangs.

Anlass: Am 19.09.2026 wurden 65 Belege auf einmal hochgeladen. Jeder Beleg
mit Umlaut im Dateinamen („Rechnung_März.pdf") scheiterte als 500, weil der
Name unkodiert als S3-Metadatum mitging — S3-Metadaten sind HTTP-Kopfzeilen
und nur ASCII. Dazu kostete jeder Upload rund 2 s, davon 2 s die Bucket-
Pruefung, die bei jedem Beleg neu lief.

Die Tests hier sichern drei Dinge:
  1. Dateinamen mit Umlaut kommen durch, und der Name bleibt umkehrbar.
  2. Ein nicht erreichbares Archiv ist eine klare Meldung (503), kein 500.
  3. Viele Belege nacheinander kommen alle an, und die Liste stimmt danach.

Wie in test_belege.py brauchen die Archiv-Tests das Belegarchiv und werden
ohne es uebersprungen.
"""
from __future__ import annotations

import os

import pyotp
import pytest
from botocore.exceptions import EndpointConnectionError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.core.db import db_sitzung  # noqa: E402
from app.main import app  # noqa: E402
from app.services import belege as dienst  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.services import pdf  # noqa: E402

braucht_archiv = pytest.mark.skipif(
    not os.environ.get("MINIO_ENDPOINT"), reason="Belegarchiv nicht konfiguriert"
)

PASSWORT = "einSicheresPasswort2026"

ARCHIV_WEG = "http://archiv.unerreichbar:9000"


def _rechnung(nr: int, datum: str = "01.03.2026", betrag: str = "100,00") -> bytes:
    """Jede Rechnung anders — der Hash ist der Dublettenschluessel.

    Zweimal dieselbe Nummer ergibt NICHT dieselben Bytes: reportlab schreibt
    einen Zeitstempel ins PDF. Wer eine Dublette braucht, hebt die Bytes auf.
    """
    return pdf.rendern(
        pdf.Auswertung(
            titel=f"Rechnung {nr}",
            mandant="Musterlieferant GmbH",
            zeitraum="Rechnung",
            kopfangaben=[("Rechnungsdatum", datum), ("Nummer", str(nr))],
            tabellen=[
                pdf.Tabelle(
                    spalten=[pdf.Spalte("Bezeichnung", 0.7), pdf.Spalte("Betrag", 0.3, True)],
                    zeilen=[["Gesamtbetrag", f"{betrag} EUR"]],
                )
            ],
        )
    )


# ---------------------------------------------------------------------------
# 1. Umlaute im Dateinamen
# ---------------------------------------------------------------------------
def test_metadatum_ist_ascii_und_umkehrbar():
    name = "Rechnung_März_Bürobedarf_ß.pdf"
    kodiert = dienst.metadatum_kodieren(name)
    assert kodiert.isascii()
    assert dienst.metadatum_dekodieren(kodiert) == name


def test_metadatum_kuerzt_auf_120_zeichen_vor_dem_kodieren():
    name = "ä" * 200 + ".pdf"
    assert dienst.metadatum_dekodieren(dienst.metadatum_kodieren(name)) == name[:120]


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
def mandant(db):
    email = f"massen-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Massentest", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


@braucht_archiv
def test_umlaut_im_dateinamen_wird_archiviert(db, mandant):
    _, mandant_id = mandant
    original = _rechnung(1)
    info = dienst.hochladen(
        db, mandant_id=mandant_id, inhalt=original, dateiname="Rechnung_März.pdf"
    )
    assert info.bereits_vorhanden is False
    inhalt, mime, _ = dienst.abrufen(db, mandant_id, info.id)
    assert mime == "application/pdf"
    assert inhalt == original


# ---------------------------------------------------------------------------
# 2. Archiv nicht erreichbar
# ---------------------------------------------------------------------------
class _KaputtesArchiv:
    def head_bucket(self, **_):
        raise EndpointConnectionError(endpoint_url=ARCHIV_WEG)

    def put_object(self, **_):  # pragma: no cover — head_bucket wirft schon
        raise EndpointConnectionError(endpoint_url=ARCHIV_WEG)


def test_archiv_ausfall_ist_archivfehler(db, mandant, monkeypatch):
    """Kein Traceback nach aussen: Der Nutzer soll wissen, dass ER nichts
    falsch gemacht hat und es spaeter noch einmal geht."""
    _, mandant_id = mandant
    monkeypatch.setattr(dienst, "_minio", lambda: _KaputtesArchiv())
    monkeypatch.setattr(dienst, "_bucket_geprueft", set())
    with pytest.raises(dienst.ArchivFehler, match="nicht erreichbar"):
        dienst.hochladen(db, mandant_id=mandant_id, inhalt=_rechnung(2), dateiname="x.pdf")
    # Nichts vermerkt: ein Beleg-Datensatz ohne Datei waere ein Aufbewahrungsmangel.
    anzahl = db.execute(
        text("SELECT count(*) FROM beleg WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar_one()
    assert anzahl == 0


def test_archivfehler_ist_ein_belegfehler():
    """Aeltere Aufrufer fangen BelegFehler — die duerfen nicht ploetzlich
    einen unbehandelten Fehler sehen."""
    assert issubclass(dienst.ArchivFehler, dienst.BelegFehler)


# ---------------------------------------------------------------------------
# 3. Ueber die Schnittstelle, viele nacheinander
# ---------------------------------------------------------------------------
@pytest.fixture()
def angemeldet():
    with TestClient(app) as c:
        c.headers.update({"X-CSRF-Token": c.get("/api/auth/csrf").json()["csrf_token"]})
        email = f"massenapi-{sec.secrets.token_hex(6)}@example.de"
        antwort = c.post("/api/auth/registrieren", json={"email": email, "passwort": PASSWORT})
        assert antwort.status_code == 201, antwort.text
        token = antwort.json()["einrichtungstoken"]
        antwort = c.post("/api/auth/2fa/einrichten", json={"einrichtungstoken": token})
        geheimnis = antwort.json()["geheimnis"]
        antwort = c.post(
            "/api/auth/2fa/bestaetigen",
            json={"einrichtungstoken": token, "code": pyotp.TOTP(geheimnis).now()},
        )
        assert antwort.status_code == 200, antwort.text
        with db_sitzung() as db:
            db.execute(
                text(
                    "DELETE FROM totp_verbraucht WHERE benutzer_id ="
                    " (SELECT id FROM benutzer WHERE lower(email) = :e)"
                ),
                {"e": email.lower()},
            )
        antwort = c.post("/api/auth/anmelden", json={"email": email, "passwort": PASSWORT})
        vorgang = antwort.json()["vorgang"]
        antwort = c.post(
            "/api/auth/anmelden/2fa",
            json={"vorgang": vorgang, "code": pyotp.TOTP(geheimnis).now()},
        )
        assert antwort.status_code == 200, antwort.text
        antwort = c.post(
            "/api/mandant", json={"name": "Massen-API", "rechtsform": None, "jahr": 2026}
        )
        assert antwort.status_code == 201, antwort.text
        yield c


@braucht_archiv
def test_umlaut_ueber_die_schnittstelle(angemeldet):
    antwort = angemeldet.post(
        "/api/beleg/erkennen",
        files={"datei": ("Rechnung_März.pdf", _rechnung(3), "application/pdf")},
    )
    assert antwort.status_code == 201, antwort.text
    assert antwort.json()["dateiname"] == "Rechnung_März.pdf"


@braucht_archiv
def test_dreissig_belege_nacheinander_kommen_alle_an(angemeldet):
    """Wie die Belege-Seite es tut: eine Datei nach der anderen. Jede dritte
    traegt einen Umlaut, jede zehnte ist eine Dublette der ersten."""
    neu = schon = 0
    dublette = _rechnung(0)
    for i in range(30):
        monat = "März" if i % 3 == 0 else "April"
        name = f"Beleg_{i:02d}_{monat}.pdf"
        inhalt = dublette if i % 10 == 9 else _rechnung(100 + i)
        antwort = angemeldet.post(
            "/api/beleg/erkennen", files={"datei": (name, inhalt, "application/pdf")}
        )
        assert antwort.status_code == 201, f"{name}: {antwort.text}"
        if antwort.json()["bereits_vorhanden"]:
            schon += 1
        else:
            neu += 1
    # Die drei Dubletten (i = 9, 19, 29) sind je dieselbe Datei: die erste
    # davon ist neu, die zwei weiteren sind schon da.
    assert (neu, schon) == (28, 2)
    liste = angemeldet.get("/api/belege").json()
    assert len(liste) == 28
    assert all(e["lesart"] is not None for e in liste)


def test_archivausfall_ist_503_nicht_500(angemeldet, monkeypatch):
    monkeypatch.setattr(dienst, "_minio", lambda: _KaputtesArchiv())
    monkeypatch.setattr(dienst, "_bucket_geprueft", set())
    antwort = angemeldet.post(
        "/api/beleg/erkennen", files={"datei": ("x.pdf", _rechnung(4), "application/pdf")}
    )
    assert antwort.status_code == 503, antwort.text
    assert "nicht erreichbar" in antwort.json()["detail"]

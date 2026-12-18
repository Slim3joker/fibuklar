"""Die Agent-Schnittstelle /api/agent über HTTP (Migrationen 0041, 0042).

Was hier gesichert wird, folgt aus der Lage: Ein Programm ohne Mensch davor
liefert Belege ein und schlägt Buchungen vor. Es wird unterbrochen und
wiederholt sich; es kann zu zweit gleichzeitig laufen; es hat ein Token und
sonst nichts. Daraus:

- Wiederholbar: dieselbe Datei → dieselbe `beleg_id`, 201 dann 200, ein
  Beleg, eine Herkunft, zwei Protokolleinträge.
- Mandantentrennung allein über das Token (es gibt keine Row-Level-Security):
  ein fremder Beleg ist „nicht vorhanden".
- Kein Weg über das Cookie herein und kein Token an den übrigen Routen.
- Keine Route, die bucht, freigibt, verwirft, löscht oder storniert.
- Die beiden Fallen aus Befund Block A: `steuersatz` auf dem Vorschlagsweg
  fiel still weg; Steuer am Gegenkonto 1600 erfand eine Umsatzsteuer.

MinIO wird durch die Fixture `archiv` ersetzt (tests/speicherarchiv.py) —
nie das Produktiv-Archiv.
"""
from __future__ import annotations

import hashlib
import io
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url
from speicherarchiv import SpeicherArchiv, archiv  # noqa: F401 — Fixture

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.api import agent as agent_api  # noqa: E402
from app.core import http as h  # noqa: E402
from app.core import sicherheit as sec  # noqa: E402
from app.ki import vorschlaege  # noqa: E402
from app.main import app  # noqa: E402
from app.services import auth as auth_dienst  # noqa: E402
from app.services import belege as belege_dienst  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.services import pdf  # noqa: E402


# ---------------------------------------------------------------------------
# Aufbau
# ---------------------------------------------------------------------------
@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
        motor.dispose()


def _benutzer_mit_mandant(db, name="Agent-API"):
    email = f"agentapi-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, name, None, 2026)
    db.commit()
    return email, benutzer_id, mandant_id


def _token(db, email, rechte=("BELEG_ANLEGEN", "VORSCHLAG_SCHREIBEN")):
    from app.services import agent_zugang

    zugang_id, roh = agent_zugang.anlegen(
        db, benutzer_email=email, bezeichnung="Beleg-Bot", rechte=list(rechte)
    )
    db.commit()
    return zugang_id, roh


class Bot:
    """Ein Mandant mit Benutzer und Agent-Token."""

    def __init__(self, db, rechte=("BELEG_ANLEGEN", "VORSCHLAG_SCHREIBEN")):
        self.email, self.benutzer_id, self.mandant_id = _benutzer_mit_mandant(db)
        self.zugang_id, self.token = _token(db, self.email, rechte)

    @property
    def kopf(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}


@pytest.fixture()
def bot(db, archiv):
    return Bot(db)


@pytest.fixture()
def klient():
    with TestClient(app) as c:
        yield c


def _rechnung(betrag: str = "119,00") -> bytes:
    """Eine Rechnung mit Textebene, je Aufruf eine andere Datei."""
    return pdf.rendern(
        pdf.Auswertung(
            titel=f"Rechnung {sec.secrets.token_hex(4)}",
            mandant="Musterlieferant GmbH",
            zeitraum="Rechnung",
            kopfangaben=[("Rechnungsdatum", "15.03.2026")],
            tabellen=[
                pdf.Tabelle(
                    spalten=[
                        pdf.Spalte("Pos", 0.1),
                        pdf.Spalte("Bezeichnung", 0.6),
                        pdf.Spalte("Betrag", 0.3, True),
                    ],
                    zeilen=[
                        ["1", "Druckerpapier", f"{betrag} EUR"],
                        ["", "Gesamtbetrag", f"{betrag} EUR"],
                        ["", "darin 19 % USt", "19,00 EUR"],
                    ],
                )
            ],
        )
    )


def _foto() -> bytes:
    """Ein echtes JPEG, wie es ein Handy liefert — nur kleiner."""
    from PIL import Image, ImageDraw

    bild = Image.new("RGB", (320, 120), "white")
    ImageDraw.Draw(bild).text((10, 40), f"Quittung {sec.secrets.token_hex(3)}", fill="black")
    puffer = io.BytesIO()
    bild.save(puffer, "JPEG")
    return puffer.getvalue()


def _einliefern(klient, bot, inhalt, *, name="rechnung.pdf", quelle="GMAIL",
                quelle_ref=None, **felder):
    daten = {"quelle": quelle, "quelle_ref": quelle_ref or f"<{sec.secrets.token_hex(6)}@mail>"}
    daten.update({k: str(v) for k, v in felder.items()})
    return klient.post(
        "/api/agent/belege",
        headers=bot.kopf,
        files={"datei": (name, inhalt, "application/octet-stream")},
        data=daten,
    )


def _anzahl(db, sql, **p) -> int:
    db.rollback()  # frischer Schnappschuss
    return db.execute(text(sql), p).scalar_one()


ZEILEN = [
    {"konto": "4930", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
    {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
]


def _vorschlag(**ueber):
    eingabe = {
        "datum": "2026-03-16",
        "belegdatum": "2026-03-15",
        "leistungsdatum": "2026-03-14",
        "buchungstext": "Druckerpapier Musterlieferant",
        "zeilen": ZEILEN,
        "konfidenz": 87,
        "begruendung": "Lieferant bisher immer auf 4930 gebucht",
        "fundstellen": [{"feld": "betrag_brutto", "fundstelle": "Gesamtbetrag 119,00 EUR"}],
    }
    eingabe.update(ueber)
    return eingabe


# ---------------------------------------------------------------------------
# Einliefern: wiederholbar
# ---------------------------------------------------------------------------
def test_gleiche_datei_zweimal_ergibt_201_dann_200_und_einen_beleg(db, bot, klient):
    inhalt = _rechnung()
    ref = "<abc-123@mail.gmail.com>"

    erste = _einliefern(klient, bot, inhalt, quelle_ref=ref, paperless_id=4711)
    zweite = _einliefern(klient, bot, inhalt, quelle_ref=ref, paperless_id=4711)

    assert erste.status_code == 201, erste.text
    assert zweite.status_code == 200, zweite.text
    a, b = erste.json(), zweite.json()
    assert a["beleg_id"] == b["beleg_id"]
    assert a["datei_hash"] == hashlib.sha256(inhalt).hexdigest()
    assert (a["bereits_vorhanden"], a["herkunft_neu"]) == (False, True)
    assert (b["bereits_vorhanden"], b["herkunft_neu"]) == (True, False)
    assert a["verworfen"] is False and a["gebucht"] is False
    assert a["lesart_status"] is not None  # beim ersten Mal gelesen

    m = bot.mandant_id
    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE mandant_id = :m", m=m) == 1
    assert _anzahl(db, "SELECT count(*) FROM beleg_herkunft WHERE mandant_id = :m", m=m) == 1
    assert _anzahl(
        db, "SELECT count(*) FROM beleg_extraktion WHERE mandant_id = :m", m=m
    ) == 1, "Eine zweite Lieferung liest nicht noch einmal"
    aktionen = db.execute(
        text(
            "SELECT aktion FROM audit_log WHERE mandant_id = :m AND aktion LIKE 'AGENT_BELEG%'"
            " ORDER BY id"
        ),
        {"m": m},
    ).scalars().all()
    assert aktionen == ["AGENT_BELEG_ANGELEGT", "AGENT_BELEG_VORHANDEN"]


def test_herkunft_und_protokoll_tragen_keine_betraege_und_namen(db, bot, klient):
    antwort = _einliefern(
        klient, bot, _rechnung("4.711,00"), name="Rechnung Erika Mustermann.pdf",
        quelle_ref="<x@mail>", paperless_id=17, empfangen_am="2026-10-17T09:12:00+02:00",
    )
    assert antwort.status_code == 201, antwort.text

    herkunft = db.execute(
        text(
            "SELECT quelle, quelle_ref, paperless_id, empfangen_am, agent_zugang_id"
            "  FROM beleg_herkunft WHERE beleg_id = :b"
        ),
        {"b": antwort.json()["beleg_id"]},
    ).one()
    assert herkunft.quelle == "GMAIL" and herkunft.quelle_ref == "<x@mail>"
    assert herkunft.paperless_id == 17
    assert herkunft.empfangen_am == datetime(2026, 10, 17, 7, 12, tzinfo=UTC)
    assert herkunft.agent_zugang_id == bot.zugang_id

    payload = db.execute(
        text("SELECT payload FROM audit_log WHERE objekt_id = :b AND aktion = 'AGENT_BELEG_ANGELEGT'"),
        {"b": antwort.json()["beleg_id"]},
    ).scalar_one()
    assert set(payload) == {
        "agent_zugang_id", "quelle", "quelle_ref", "paperless_id", "datei_hash", "herkunft_neu"
    }
    roh = str(payload)
    assert "4.711" not in roh and "Mustermann" not in roh
    # Der Protokolleintrag hat keinen Benutzer — gehandelt hat der Bot.
    assert db.execute(
        text("SELECT user_id FROM audit_log WHERE objekt_id = :b AND aktion = 'AGENT_BELEG_ANGELEGT'"),
        {"b": antwort.json()["beleg_id"]},
    ).scalar_one() is None


def test_gleiche_datei_ueber_zweiten_weg_ergibt_zwei_herkunftszeilen(db, bot, klient):
    inhalt = _rechnung()
    a = _einliefern(klient, bot, inhalt, quelle="GMAIL", quelle_ref="<mail-1@x>")
    b = _einliefern(klient, bot, inhalt, quelle="SCAN", quelle_ref="scan/2026-10-17-001.pdf")

    assert (a.status_code, b.status_code) == (201, 200)
    assert a.json()["beleg_id"] == b.json()["beleg_id"]
    assert b.json()["herkunft_neu"] is True
    m = bot.mandant_id
    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE mandant_id = :m", m=m) == 1
    assert _anzahl(db, "SELECT count(*) FROM beleg_herkunft WHERE mandant_id = :m", m=m) == 2


def test_gmail_heisst_email_sonst_upload(db, bot, klient):
    a = _einliefern(klient, bot, _rechnung(), quelle="GMAIL")
    b = _einliefern(klient, bot, _rechnung(), quelle="SCAN")
    arten = {
        str(z[0]): z[1]
        for z in db.execute(
            text("SELECT id, erfassungsart FROM beleg WHERE id IN (:a, :b)"),
            {"a": a.json()["beleg_id"], "b": b.json()["beleg_id"]},
        )
    }
    assert arten == {a.json()["beleg_id"]: "EMAIL", b.json()["beleg_id"]: "UPLOAD"}
    erfasst_von = db.execute(
        text("SELECT created_by FROM beleg WHERE id = :a"), {"a": a.json()["beleg_id"]}
    ).scalar_one()
    assert erfasst_von == bot.benutzer_id


def test_ein_jpg_foto_wird_angenommen(db, bot, klient):
    """Handyfotos kommen über Paperless mit ?original=true als Bild
    (Korrektur 1 der Bauleitung): dieselben Typen wie beim normalen Upload."""
    antwort = _einliefern(klient, bot, _foto(), name="IMG_2041.jpg", quelle="TELEGRAM")
    assert antwort.status_code == 201, antwort.text
    typ, pfad = db.execute(
        text("SELECT typ, original_datei FROM beleg WHERE id = :b"),
        {"b": antwort.json()["beleg_id"]},
    ).one()
    assert typ == "BILD"
    assert pfad.endswith(".jpg")
    assert antwort.json()["lesart_status"] is not None


def test_verworfener_beleg_kommt_als_200_mit_verworfen_zurueck(db, bot, klient):
    inhalt = _rechnung()
    erste = _einliefern(klient, bot, inhalt)
    belege_dienst.verwerfen(
        db, mandant_id=bot.mandant_id, beleg_id=erste.json()["beleg_id"],
        grund="AGB, kein Beleg", benutzer_id=bot.benutzer_id,
    )
    db.commit()

    zweite = _einliefern(klient, bot, inhalt)
    assert zweite.status_code == 200
    assert zweite.json()["verworfen"] is True
    assert zweite.json()["beleg_id"] == erste.json()["beleg_id"]


def test_paperless_id_mit_anderer_datei_ist_ein_konflikt(db, bot, klient):
    """Paperless hat das Dokument bearbeitet oder die Archiv-PDF geliefert —
    als zweiter Beleg wäre das eine stille Dublette."""
    erste = _einliefern(klient, bot, _rechnung(), paperless_id=99)
    zweite = _einliefern(klient, bot, _rechnung(), paperless_id=99)
    assert erste.status_code == 201
    assert zweite.status_code == 409, zweite.text
    assert erste.json()["beleg_id"] in zweite.json()["detail"]
    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE mandant_id = :m", m=bot.mandant_id) == 1


# ---------------------------------------------------------------------------
# Einliefern: abgewiesen
# ---------------------------------------------------------------------------
def test_falscher_datei_hash_wird_abgewiesen(db, bot, klient):
    antwort = _einliefern(klient, bot, _rechnung(), datei_hash="a" * 64)
    assert antwort.status_code == 422
    assert "datei_hash" in antwort.json()["detail"]
    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE mandant_id = :m", m=bot.mandant_id) == 0


def test_richtiger_datei_hash_wird_angenommen(bot, klient):
    inhalt = _rechnung()
    antwort = _einliefern(klient, bot, inhalt, datei_hash=hashlib.sha256(inhalt).hexdigest().upper())
    assert antwort.status_code == 201, antwort.text


def test_unerlaubter_dateityp_bekommt_dieselbe_antwort_wie_beim_upload(bot, klient):
    antwort = _einliefern(klient, bot, b"MZ\x90\x00 ausfuehrbar", name="rechnung.pdf")
    assert antwort.status_code == 422
    with pytest.raises(belege_dienst.BelegFehler) as erwartet:
        belege_dienst.typ_erkennen(b"MZ\x90\x00")
    assert antwort.json()["detail"] == str(erwartet.value)


@pytest.mark.parametrize(
    "fehlt,daten",
    [
        ("quelle_ref", {"quelle": "GMAIL"}),
        ("quelle", {"quelle_ref": "<x@y>"}),
        ("quelle", {"quelle": "FAX", "quelle_ref": "<x@y>"}),
        ("empfangen_am", {"quelle": "GMAIL", "quelle_ref": "<x@y>",
                          "empfangen_am": "2026-10-17T09:12:00"}),
        ("unbekannt", {"quelle": "GMAIL", "quelle_ref": "<x@y>", "unbekannt": "1"}),
    ],
)
def test_pflichtfelder_und_formate(bot, klient, fehlt, daten):
    antwort = klient.post(
        "/api/agent/belege",
        headers=bot.kopf,
        files={"datei": ("r.pdf", _rechnung(), "application/pdf")},
        data=daten,
    )
    assert antwort.status_code == 422, antwort.text
    assert antwort.json()["felder"] == [fehlt]


def test_ohne_datei_ist_422(bot, klient):
    antwort = klient.post(
        "/api/agent/belege", headers=bot.kopf, data={"quelle": "GMAIL", "quelle_ref": "<x@y>"}
    )
    assert antwort.status_code == 422
    assert antwort.json()["felder"] == ["datei"]


def test_zwei_dateien_in_einer_anfrage_werden_abgewiesen(db, bot, klient):
    """Ein Beleg je Anfrage. Die zweite Datei liest Starlette gar nicht mehr
    (`max_files=1`) und antwortet 400."""
    antwort = klient.post(
        "/api/agent/belege",
        headers=bot.kopf,
        files=[
            ("datei", ("a.pdf", _rechnung(), "application/pdf")),
            ("datei", ("b.pdf", _rechnung(), "application/pdf")),
        ],
        data={"quelle": "GMAIL", "quelle_ref": "<zwei@mail>"},
    )
    assert antwort.status_code == 400
    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE mandant_id = :m", m=bot.mandant_id) == 0


def test_ueber_21_mb_wird_gar_nicht_erst_gelesen(bot, klient):
    zu_gross = b"%PDF-1.4\n" + b"0" * (agent_api.ANFRAGE_GRENZE + 10)
    antwort = _einliefern(klient, bot, zu_gross)
    assert antwort.status_code == 413


def test_knapp_ueber_20_mb_ist_wie_beim_upload_422(bot, klient):
    zu_gross = b"%PDF-1.4\n" + b"0" * belege_dienst.MAX_BYTES
    antwort = _einliefern(klient, bot, zu_gross)
    assert antwort.status_code == 422
    assert "zu groß" in antwort.json()["detail"]


def test_fehlendes_recht_ist_403(db, archiv, klient):
    nur_vorschlag = Bot(db, rechte=("VORSCHLAG_SCHREIBEN",))
    assert _einliefern(klient, nur_vorschlag, _rechnung()).status_code == 403
    assert klient.get(
        "/api/agent/belege", params={"paperless_id": 1}, headers=nur_vorschlag.kopf
    ).status_code == 403

    nur_belege = Bot(db, rechte=("BELEG_ANLEGEN",))
    beleg = _einliefern(klient, nur_belege, _rechnung()).json()["beleg_id"]
    assert klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=nur_belege.kopf, json=_vorschlag()
    ).status_code == 403
    assert klient.get(
        f"/api/agent/belege/{beleg}/vorschlag", headers=nur_belege.kopf
    ).status_code == 403


# ---------------------------------------------------------------------------
# Gleichzeitig
# ---------------------------------------------------------------------------
class _WartendesArchiv(SpeicherArchiv):
    """Hält beide Uploads an, bis beide die Dublettenprüfung hinter sich
    haben. Erst dann treffen sie in der Datenbank aufeinander — der Fall,
    der bisher mit 500 endete."""

    def __init__(self, beteiligte: int = 2):
        super().__init__()
        self.schranke = threading.Barrier(beteiligte, timeout=20)

    def put_object(self, **kw):
        self.schranke.wait()
        return super().put_object(**kw)


def test_zwei_gleichzeitige_uploads_ergeben_einen_beleg_ohne_500(db, monkeypatch):
    bot = Bot(db)
    wartend = _WartendesArchiv()
    monkeypatch.setattr(belege_dienst, "_minio", lambda: wartend)
    monkeypatch.setattr(belege_dienst, "_bucket_geprueft", set())
    inhalt = _rechnung()
    ref = "<gleichzeitig@mail>"

    def senden(_):
        return _einliefern(TestClient(app), bot, inhalt, quelle_ref=ref)

    with ThreadPoolExecutor(max_workers=2) as pool:
        antworten = list(pool.map(senden, range(2)))

    assert sorted(a.status_code for a in antworten) == [200, 201], [a.text for a in antworten]
    assert antworten[0].json()["beleg_id"] == antworten[1].json()["beleg_id"]
    m = bot.mandant_id
    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE mandant_id = :m", m=m) == 1
    assert _anzahl(db, "SELECT count(*) FROM beleg_herkunft WHERE mandant_id = :m", m=m) == 1
    assert _anzahl(
        db, "SELECT count(*) FROM audit_log WHERE mandant_id = :m AND aktion LIKE 'AGENT_BELEG%'",
        m=m,
    ) == 2


def test_gleichzeitige_uploads_ueber_den_dienst_auch(db, monkeypatch):
    """Die Reparatur sitzt in `belege._ablegen` und gilt damit für jeden Weg —
    auch für die Oberfläche, die dasselbe bisher mit 500 beantwortete."""
    _, benutzer_id, mandant_id = _benutzer_mit_mandant(db)
    wartend = _WartendesArchiv()
    monkeypatch.setattr(belege_dienst, "_minio", lambda: wartend)
    monkeypatch.setattr(belege_dienst, "_bucket_geprueft", set())
    inhalt = _rechnung()
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)

    def hochladen(_):
        with Sitzung() as s:
            info = belege_dienst.hochladen(
                s, mandant_id=mandant_id, inhalt=inhalt, dateiname="r.pdf",
                erfasst_von=benutzer_id,
            )
            s.commit()
            return info

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            ergebnisse = list(pool.map(hochladen, range(2)))
    finally:
        motor.dispose()

    assert ergebnisse[0].id == ergebnisse[1].id
    assert sorted(e.bereits_vorhanden for e in ergebnisse) == [False, True]
    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE mandant_id = :m", m=mandant_id) == 1


# ---------------------------------------------------------------------------
# Suchen
# ---------------------------------------------------------------------------
def test_suche_nach_hash_ref_und_paperless_id(bot, klient):
    inhalt = _rechnung()
    beleg = _einliefern(klient, bot, inhalt, quelle_ref="<such@mail>", paperless_id=321).json()

    for params in (
        {"datei_hash": beleg["datei_hash"]},
        {"quelle": "GMAIL", "quelle_ref": "<such@mail>"},
        {"paperless_id": 321},
    ):
        antwort = klient.get("/api/agent/belege", params=params, headers=bot.kopf)
        assert antwort.status_code == 200, (params, antwort.text)
        treffer = antwort.json()
        assert [t["beleg_id"] for t in treffer] == [beleg["beleg_id"]]
        assert treffer[0]["herkunft"][0]["paperless_id"] == 321


def test_eine_mail_kann_zwei_belege_tragen(bot, klient):
    ref = "<rechnung-und-quittung@mail>"
    a = _einliefern(klient, bot, _rechnung(), quelle_ref=ref).json()["beleg_id"]
    b = _einliefern(klient, bot, _rechnung(), quelle_ref=ref).json()["beleg_id"]
    treffer = klient.get(
        "/api/agent/belege", params={"quelle": "GMAIL", "quelle_ref": ref}, headers=bot.kopf
    ).json()
    assert {t["beleg_id"] for t in treffer} == {a, b}


@pytest.mark.parametrize(
    "params",
    [{}, {"quelle": "GMAIL"}, {"datei_hash": "0" * 64, "paperless_id": 1}],
)
def test_suche_braucht_genau_ein_merkmal(bot, klient, params):
    assert klient.get("/api/agent/belege", params=params, headers=bot.kopf).status_code == 422


# ---------------------------------------------------------------------------
# Mandantentrennung und Anmeldung
# ---------------------------------------------------------------------------
def test_token_b_sieht_beleg_a_nicht(db, archiv, klient):
    a, b = Bot(db), Bot(db)
    inhalt = _rechnung()
    beleg = _einliefern(klient, a, inhalt, paperless_id=55, quelle_ref="<a@mail>").json()

    for params in (
        {"datei_hash": beleg["datei_hash"]},
        {"quelle": "GMAIL", "quelle_ref": "<a@mail>"},
        {"paperless_id": 55},
    ):
        assert klient.get("/api/agent/belege", params=params, headers=b.kopf).status_code == 404
    assert klient.get(
        f"/api/agent/belege/{beleg['beleg_id']}/vorschlag", headers=b.kopf
    ).status_code == 404
    assert klient.post(
        f"/api/agent/belege/{beleg['beleg_id']}/vorschlag", headers=b.kopf, json=_vorschlag()
    ).status_code == 404

    # Dieselbe Datei bei B ist B's eigener, neuer Beleg — kein Hinweis auf A.
    eigener = _einliefern(klient, b, inhalt, paperless_id=55)
    assert eigener.status_code == 201
    assert eigener.json()["beleg_id"] != beleg["beleg_id"]


def _sitzung(db, klient, email):
    """Ein angemeldeter Mensch — über den Direkteinstieg der Entwicklung,
    der dieselbe Sitzung anlegt wie die Anmeldung."""
    roh = auth_dienst.direkt_anmelden(db, email, None, "pytest")
    db.commit()
    klient.cookies.set(h.SITZUNGS_COOKIE, roh)
    csrf = klient.get("/api/auth/csrf").json()["csrf_token"]
    klient.headers.update({"X-CSRF-Token": csrf})
    assert klient.get("/api/auth/ich").status_code == 200


def test_cookie_kommt_an_die_agent_routen_nicht_heran(db, bot, klient):
    _sitzung(db, klient, bot.email)
    antwort = klient.get("/api/agent/belege", params={"paperless_id": 1})
    assert antwort.status_code == 401
    antwort = klient.post(
        "/api/agent/belege",
        files={"datei": ("r.pdf", _rechnung(), "application/pdf")},
        data={"quelle": "GMAIL", "quelle_ref": "<x@y>"},
    )
    assert antwort.status_code == 401


def test_token_kommt_an_die_uebrigen_routen_nicht_heran(bot, klient):
    antwort = klient.post(
        "/api/beleg",
        headers={**bot.kopf, "X-CSRF-Token": "egal"},
        files={"datei": ("r.pdf", _rechnung(), "application/pdf")},
    )
    assert antwort.status_code == 401
    assert klient.get("/api/journal", headers=bot.kopf).status_code == 401
    assert klient.get("/api/ki/vorschlaege", headers=bot.kopf).status_code == 401
    # AGENT-ZUGANG-UI-01: Ein Token verwaltet keine Zugaenge, auch nicht seinen eigenen.
    assert klient.get("/api/agent-zugaenge", headers=bot.kopf).status_code == 401
    antwort = klient.post(
        "/api/agent-zugaenge",
        headers={**bot.kopf, "X-CSRF-Token": "egal"},
        json={"bezeichnung": "x", "rechte": ["LESEN"], "tage": 1,
              "passwort": "x", "code": "000000"},
    )
    assert antwort.status_code in (401, 403)


def test_es_gibt_keine_route_die_freigibt_verwirft_oder_loescht():
    """An der Routentabelle geprüft, nicht an der Absicht.

    Buchen und Stornieren gibt es seit AGENT-02 — hinter eigenen Rechten,
    geprueft in tests/test_api_agent_buchen.py. Freigeben, Verwerfen,
    Loeschen und Abschluss gibt es weiterhin nicht."""
    agent_routen = [(r.path, m) for r in agent_api.router.routes for m in r.methods]
    pfade_in_der_app = {
        (pfad, methode.upper())
        for pfad, eintrag in app.openapi()["paths"].items()
        # Mit Schraegstrich: /api/agent-zugaenge ist die Verwaltung durch den
        # Menschen mit Sitzung (AGENT-ZUGANG-UI-01), nicht die Token-Schnittstelle.
        if pfad.startswith("/api/agent/")
        for methode in eintrag
    }
    assert set(agent_routen) == pfade_in_der_app == {
        ("/api/agent/belege", "POST"),
        ("/api/agent/belege", "GET"),
        ("/api/agent/belege/{beleg_id}/vorschlag", "GET"),
        ("/api/agent/belege/{beleg_id}/vorschlag", "POST"),
        ("/api/agent/journal", "GET"),
        ("/api/agent/saldenliste", "GET"),
        ("/api/agent/kontenblatt/{konto_nr}", "GET"),
        ("/api/agent/belege/offen", "GET"),
        ("/api/agent/buchungen/vorschau", "POST"),
        ("/api/agent/buchungen", "POST"),
        ("/api/agent/buchungen/{buchung_id}/storno", "POST"),
    }
    verboten = ("loesch", "verwerf", "freigeb", "abschluss")
    assert not [p for p, _ in agent_routen if any(w in p for w in verboten)]


# ---------------------------------------------------------------------------
# Vorschlagen
# ---------------------------------------------------------------------------
def test_kontovorschlag_lesen_bucht_nichts_und_zeigt_keine_privaten_posten(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    antwort = klient.get(f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf)
    assert antwort.status_code == 200, antwort.text
    v = antwort.json()
    assert v["beleg"]["id"] == beleg
    assert v["beleg"]["lesart"] is not None
    assert "einkommensteuer" not in v["beleg"]
    assert "verworfen_grund" not in v["beleg"]
    assert v["offener_vorschlag_id"] is None
    assert _anzahl(db, "SELECT count(*) FROM ki_vorschlag WHERE beleg_id = :b", b=beleg) == 0


def test_vorschlag_wird_mit_beleg_abgelegt_und_bucht_nicht(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    antwort = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag()
    )
    assert antwort.status_code == 201, antwort.text
    a = antwort.json()
    assert a["bereits_vorhanden"] is False and a["gebucht"] is False
    assert a["ausgeglichen"] is True

    v = vorschlaege.einzeln(db, bot.mandant_id, a["vorschlag_id"])
    assert v["quelle"] == "AGENT"
    assert v["beleg_id"] == beleg
    assert (v["belegdatum"], v["leistungsdatum"]) == ("2026-03-15", "2026-03-14")
    assert v["konfidenz"] == 87
    assert v["begruendung"] == "Lieferant bisher immer auf 4930 gebucht"
    assert v["fundstellen"] == [
        {"feld": "betrag_brutto", "fundstelle": "Gesamtbetrag 119,00 EUR"}
    ]
    assert v["agent_bezeichnung"] == "Beleg-Bot"
    assert _anzahl(db, "SELECT count(*) FROM buchung WHERE mandant_id = :m", m=bot.mandant_id) == 0


def test_die_begruendung_liegt_verschluesselt(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    vid = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf,
        json=_vorschlag(begruendung="Briefkopf nennt Erika Mustermann"),
    ).json()["vorschlag_id"]
    roh = db.execute(
        text("SELECT begruendung_enc FROM ki_vorschlag WHERE id = :v"), {"v": vid}
    ).scalar_one()
    assert roh is not None and b"Mustermann" not in bytes(roh)


def test_zweiter_vorschlag_zum_selben_beleg_ist_200_mit_derselben_id(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    erste = klient.post(f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag())
    zweite = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf,
        json=_vorschlag(buchungstext="anderer Text", konfidenz=10),
    )
    assert (erste.status_code, zweite.status_code) == (201, 200)
    assert erste.json()["vorschlag_id"] == zweite.json()["vorschlag_id"]
    assert zweite.json()["bereits_vorhanden"] is True
    assert _anzahl(db, "SELECT count(*) FROM ki_vorschlag WHERE beleg_id = :b", b=beleg) == 1
    # Der offene Vorschlag ist auch beim Lesen zu sehen.
    gelesen = klient.get(f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf).json()
    assert gelesen["offener_vorschlag_id"] == erste.json()["vorschlag_id"]


def test_steuersatz_statt_schluessel_wird_abgewiesen(bot, klient):
    """Befund Block A: auf dem Vorschlagsweg fiel `steuersatz` still weg —
    die Buchung hätte keine Vorsteuer gehabt."""
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    zeilen = [
        {"konto": "4930", "soll_haben": "S", "betrag": "119,00", "steuersatz": "19"},
        {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
    ]
    antwort = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag(zeilen=zeilen)
    )
    assert antwort.status_code == 422
    assert antwort.json()["felder"] == ["zeilen.0.steuersatz"]


@pytest.mark.parametrize("gegenkonto", ["1600", "1200", "1000", "1590"])
def test_steuer_am_gegenkonto_wird_abgewiesen(bot, klient, gegenkonto):
    """Die Falle aus dem Befund: 4930 S / 1600 H, beide mit Steuer, ging
    ausgeglichen und ohne Warnung durch — mit erfundener Umsatzsteuer."""
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    zeilen = [
        {"konto": "4930", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
        {"konto": gegenkonto, "soll_haben": "H", "betrag": "119,00", "steuerschluessel": "3"},
    ]
    antwort = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag(zeilen=zeilen)
    )
    assert antwort.status_code == 422, antwort.text
    assert "Klasse 1" in antwort.json()["detail"]


def test_unbekanntes_konto_wird_nicht_geraten(bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    zeilen = [
        {"konto": "4999999", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
        {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
    ]
    antwort = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag(zeilen=zeilen)
    )
    assert antwort.status_code == 422
    assert "4999999" in antwort.json()["detail"]


def test_konfidenz_ausserhalb_0_bis_100_ist_422(bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    antwort = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag(konfidenz=101)
    )
    assert antwort.status_code == 422
    assert antwort.json()["felder"] == ["konfidenz"]


def test_langer_buchungstext_wird_nicht_auf_200_gekappt(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    lang = "Druckerpapier " + "x" * 400
    vid = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag(buchungstext=lang)
    ).json()["vorschlag_id"]
    assert vorschlaege.einzeln(db, bot.mandant_id, vid)["buchungstext"] == lang


# ---------------------------------------------------------------------------
# Freigabe durch den Menschen (Stufe 1, /ki)
# ---------------------------------------------------------------------------
def test_freigabe_nimmt_beleg_und_daten_aus_dem_vorschlag(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    vid = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag()
    ).json()["vorschlag_id"]

    ergebnis = vorschlaege.freigeben(
        db, mandant_id=bot.mandant_id, benutzer_id=bot.benutzer_id, vorschlag_id=vid
    )
    db.commit()

    kopf = db.execute(
        text("SELECT beleg_id, belegdatum, leistungsdatum, buchungsdatum FROM buchung WHERE id = :b"),
        {"b": ergebnis.buchung_id},
    ).one()
    assert str(kopf.beleg_id) == beleg
    assert (kopf.belegdatum.isoformat(), kopf.leistungsdatum.isoformat()) == (
        "2026-03-15", "2026-03-14",
    )
    assert kopf.buchungsdatum.isoformat() == "2026-03-16"
    positionen = db.execute(
        text("SELECT konto_nr, betrag FROM buchungsposition WHERE buchung_id = :b"
             " ORDER BY position_nr"),
        {"b": ergebnis.buchung_id},
    ).all()
    assert [(p[0], p[1]) for p in positionen] == [
        ("4930", Decimal("100.00")), ("1576", Decimal("19.00")), ("1200", Decimal("119.00")),
    ]
    # Danach ist der Beleg gebucht — und ein neuer Vorschlag wäre eine Doppelbuchung.
    neu = klient.post(f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag())
    assert neu.status_code == 409


def test_freigabe_mit_fremdem_beleg_im_rumpf_wird_abgewiesen(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    anderer = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    vid = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag()
    ).json()["vorschlag_id"]
    with pytest.raises(vorschlaege.VorschlagFehler, match="anderen Beleg"):
        vorschlaege.freigeben(
            db, mandant_id=bot.mandant_id, benutzer_id=bot.benutzer_id,
            vorschlag_id=vid, beleg_id=anderer,
        )
    db.rollback()


def test_freigabe_bucht_einen_inzwischen_gebuchten_beleg_nicht_zweimal(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    vid = klient.post(
        f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag()
    ).json()["vorschlag_id"]
    # Ein Mensch bucht denselben Beleg in der Maske.
    buch_dienst.buchen_zeilen(
        db, mandant_id=bot.mandant_id, benutzer_id=bot.benutzer_id,
        zeilen=[buch_dienst.ZeileEingabe("4930", "S", Decimal("119.00"), "9"),
                buch_dienst.ZeileEingabe("1200", "H", Decimal("119.00"))],
        datum=date(2026, 3, 16), buchungstext="von Hand",
        beleg_id=UUID(beleg),
    )
    db.commit()
    with pytest.raises(vorschlaege.VorschlagFehler, match="schon eine Buchung"):
        vorschlaege.freigeben(
            db, mandant_id=bot.mandant_id, benutzer_id=bot.benutzer_id, vorschlag_id=vid
        )
    db.rollback()


def test_aussortierter_beleg_bekommt_keinen_vorschlag(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    belege_dienst.verwerfen(db, mandant_id=bot.mandant_id, beleg_id=beleg, grund="privat")
    db.commit()
    antwort = klient.post(f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag())
    assert antwort.status_code == 409


def test_die_oberflaeche_bekommt_die_agentenangaben(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung()).json()["beleg_id"]
    klient.post(f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag())

    _sitzung(db, klient, bot.email)
    offen = klient.get("/api/ki/vorschlaege").json()
    assert len(offen) == 1
    v = offen[0]
    assert (v["quelle"], v["beleg_id"], v["konfidenz"], v["agent_bezeichnung"]) == (
        "AGENT", beleg, 87, "Beleg-Bot",
    )
    assert v["begruendung"] and v["fundstellen"]

    # Freigabe über die Oberfläche, mit leerem Rumpf wie in /ki.
    gebucht = klient.post(f"/api/ki/vorschlaege/{v['id']}/freigeben", json={})
    assert gebucht.status_code == 200, gebucht.text
    assert str(db.execute(
        text("SELECT beleg_id FROM buchung WHERE id = :b"), {"b": gebucht.json()["buchung_id"]}
    ).scalar_one()) == beleg


# ---------------------------------------------------------------------------
# Fehlupload und normaler Upload
# ---------------------------------------------------------------------------
def test_fehlupload_mit_herkunft_und_vorschlag_bleibt_loeschbar(db, bot, klient):
    beleg = _einliefern(klient, bot, _rechnung(), paperless_id=777).json()["beleg_id"]
    klient.post(f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag())

    belege_dienst.endgueltig_loeschen(
        db, mandant_id=bot.mandant_id, beleg_id=beleg, grund="AGB, kein Beleg",
        benutzer_id=bot.benutzer_id,
    )
    db.commit()

    assert _anzahl(db, "SELECT count(*) FROM beleg WHERE id = :b", b=beleg) == 0
    assert _anzahl(db, "SELECT count(*) FROM beleg_herkunft WHERE beleg_id = :b", b=beleg) == 0
    assert _anzahl(db, "SELECT count(*) FROM ki_vorschlag WHERE beleg_id = :b", b=beleg) == 0
    # Die Spur bleibt im Protokoll.
    assert _anzahl(
        db, "SELECT count(*) FROM audit_log WHERE objekt_id = :b AND aktion IN"
        " ('AGENT_BELEG_ANGELEGT', 'BELEG_GELOESCHT')", b=beleg,
    ) == 2
    # Und dieselbe Paperless-ID ist wieder frei.
    assert _einliefern(klient, bot, _rechnung(), paperless_id=777).status_code == 201


def test_upload_ueber_die_oberflaeche_bleibt_wie_er_war(db, bot, klient):
    """Regressionsschutz: Der ON-CONFLICT-Umbau in `belege._ablegen` darf am
    Verhalten der Maske nichts ändern — 201 auch bei der Dublette, dieselbe
    ID, `bereits_vorhanden` gesetzt, keine Herkunftszeile, kein Protokoll."""
    _sitzung(db, klient, bot.email)
    inhalt = _rechnung()

    erste = klient.post("/api/beleg", files={"datei": ("r.pdf", inhalt, "application/pdf")})
    zweite = klient.post("/api/beleg", files={"datei": ("r.pdf", inhalt, "application/pdf")})
    assert (erste.status_code, zweite.status_code) == (201, 201), zweite.text
    assert erste.json()["beleg_id"] == zweite.json()["beleg_id"]
    assert (erste.json()["bereits_vorhanden"], zweite.json()["bereits_vorhanden"]) == (False, True)

    erkannt = klient.post(
        "/api/beleg/erkennen", files={"datei": ("r2.pdf", _rechnung(), "application/pdf")}
    )
    nochmal = klient.post(
        "/api/beleg/erkennen", files={"datei": ("r2.pdf", inhalt, "application/pdf")}
    )
    assert erkannt.status_code == nochmal.status_code == 201
    assert erkannt.json()["bereits_vorhanden"] is False
    assert nochmal.json()["bereits_vorhanden"] is True
    assert nochmal.json()["id"] == erste.json()["beleg_id"]

    arten = dict(db.execute(
        text("SELECT id::text, erfassungsart FROM beleg WHERE mandant_id = :m"),
        {"m": bot.mandant_id},
    ).all())
    assert arten == {erste.json()["beleg_id"]: None, erkannt.json()["id"]: "UPLOAD"}
    assert _anzahl(
        db, "SELECT count(*) FROM beleg_herkunft WHERE mandant_id = :m", m=bot.mandant_id
    ) == 0
    assert _anzahl(
        db, "SELECT count(*) FROM audit_log WHERE mandant_id = :m AND aktion LIKE 'AGENT_BELEG%'",
        m=bot.mandant_id,
    ) == 0


# ---------------------------------------------------------------------------
# Derselbe Weg mit der eingeschraenkten Rolle (B-08)
# ---------------------------------------------------------------------------
# Die Produktivinstanz verbindet heute als Superuser; nach Schritt 0 des Plans
# (Hakans Entscheidung) als `fibuklar_anwendung`. Der Code muss mit beidem
# arbeiten. Mit dem Superuser laufen alle Tests oben; hier laeuft der ganze
# Weg einmal mit der Rolle, die keine Tabellen besitzt — und die Startpruefung
# muss dabei nichts zu beanstanden haben.
def _anwendungs_url() -> str | None:
    from conftest import _lade_env

    _lade_env()
    url = os.environ.get("TEST_DATABASE_URL_ANWENDUNG")
    if url and not url.rstrip("/").endswith("_test"):
        pytest.fail("TEST_DATABASE_URL_ANWENDUNG zeigt nicht auf eine _test-Datenbank.")
    return url


def test_der_ganze_weg_laeuft_auch_mit_der_eingeschraenkten_rolle(db, archiv, monkeypatch):
    url = _anwendungs_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL_ANWENDUNG nicht gesetzt (backend/.env.example).")
    from app.core import db as db_modul
    from app.services import agent_zugang

    bot = Bot(db)
    motor = create_engine(url, future=True)
    monkeypatch.setattr(db_modul, "_engine", motor)
    monkeypatch.setattr(db_modul, "_factory", None)
    try:
        assert db_modul.zu_weite_rechte() == []

        with TestClient(app) as c:
            inhalt = _rechnung()
            erste = _einliefern(c, bot, inhalt, quelle_ref="<rolle@mail>", paperless_id=5)
            zweite = _einliefern(c, bot, inhalt, quelle_ref="<rolle@mail>", paperless_id=5)
            assert (erste.status_code, zweite.status_code) == (201, 200), zweite.text
            beleg = erste.json()["beleg_id"]
            assert c.get(
                "/api/agent/belege", params={"paperless_id": 5}, headers=bot.kopf
            ).status_code == 200
            assert c.get(
                f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf
            ).status_code == 200
            vorschlag = c.post(
                f"/api/agent/belege/{beleg}/vorschlag", headers=bot.kopf, json=_vorschlag()
            )
            assert vorschlag.status_code == 201, vorschlag.text

        Eingeschraenkt = sessionmaker(bind=motor, expire_on_commit=False, future=True)
        with Eingeschraenkt() as s:
            vorschlaege.freigeben(
                s, mandant_id=bot.mandant_id, benutzer_id=bot.benutzer_id,
                vorschlag_id=UUID(vorschlag.json()["vorschlag_id"]),
            )
            agent_zugang.widerrufen(s, bot.zugang_id, "Ende des Tests")
            s.commit()
            assert agent_zugang.aufloesen(s, bot.token) is None

        # Ein Fehlupload mit Herkunft laesst sich auch mit der Rolle loeschen —
        # die Kaskade auf beleg_herkunft braucht kein eigenes DELETE-Recht.
        zweiter = Bot(db)
        with TestClient(app) as c:
            fehl = _einliefern(c, zweiter, _rechnung()).json()["beleg_id"]
        with Eingeschraenkt() as s:
            belege_dienst.endgueltig_loeschen(
                s, mandant_id=zweiter.mandant_id, beleg_id=UUID(fehl), grund="AGB",
                benutzer_id=zweiter.benutzer_id,
            )
            s.commit()
        assert _anzahl(db, "SELECT count(*) FROM beleg_herkunft WHERE beleg_id = :b", b=fehl) == 0
    finally:
        motor.dispose()

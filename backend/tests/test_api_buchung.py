"""Tests der Buchungs-Schnittstelle über HTTP.

Warum eigene HTTP-Tests, obwohl der Dienst schon geprüft ist: Zwischen Dienst
und Nutzer liegt eine Schicht, die entscheidet, **welchen** Weg eine Anfrage
nimmt — Zeilenform oder Kurzform — und die Beträge aus Text erzeugt. Ein
Fehler dort erzeugt eine Buchung, die für sich genommen schlüssig aussieht und
trotzdem nicht das ist, was in der Maske stand. Weil Buchungen unveränderbar
sind, fällt das erst beim Jahresabschluss auf.

Der Ablauf spiegelt die echte Anwendung: registrieren, 2FA einrichten,
anmelden, Mandant anlegen, buchen.
"""
from __future__ import annotations

import os
import pathlib
from decimal import Decimal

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
        antwort = c.get("/api/auth/csrf")
        c.headers.update({"X-CSRF-Token": antwort.json()["csrf_token"]})
        yield c


@pytest.fixture()
def angemeldet(klient):
    """Ein angemeldeter Benutzer mit Mandant und Wirtschaftsjahr 2026."""
    email = f"buchapi-{sec.secrets.token_hex(6)}@example.de"

    antwort = klient.post("/api/auth/registrieren", json={"email": email, "passwort": PASSWORT})
    assert antwort.status_code == 201, antwort.text
    token = antwort.json()["einrichtungstoken"]

    antwort = klient.post("/api/auth/2fa/einrichten", json={"einrichtungstoken": token})
    geheimnis = antwort.json()["geheimnis"]
    antwort = klient.post(
        "/api/auth/2fa/bestaetigen",
        json={"einrichtungstoken": token, "code": pyotp.TOTP(geheimnis).now()},
    )
    assert antwort.status_code == 200, antwort.text

    # Der verbrauchte Zeitschritt wird freigegeben — es gibt nur drei Fenster.
    with db_sitzung() as db:
        db.execute(
            text(
                "DELETE FROM totp_verbraucht WHERE benutzer_id ="
                " (SELECT id FROM benutzer WHERE lower(email) = :e)"
            ),
            {"e": email.lower()},
        )

    antwort = klient.post("/api/auth/anmelden", json={"email": email, "passwort": PASSWORT})
    vorgang = antwort.json()["vorgang"]
    antwort = klient.post(
        "/api/auth/anmelden/2fa",
        json={"vorgang": vorgang, "code": pyotp.TOTP(geheimnis).now()},
    )
    assert antwort.status_code == 200, antwort.text

    antwort = klient.post(
        "/api/mandant", json={"name": "API-Testbetrieb", "rechtsform": None, "jahr": 2026}
    )
    assert antwort.status_code == 201, antwort.text
    return klient


BEWIRTUNG = [
    {"konto": "4650", "soll_haben": "S", "betrag": "83,30", "steuerschluessel": "9"},
    {"konto": "4654", "soll_haben": "S", "betrag": "35,70", "steuerschluessel": "9"},
    {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
]


def test_vorschau_mit_drei_zeilen_geht_auf(angemeldet):
    antwort = angemeldet.post(
        "/api/buchung/vorschau", json={"zeilen": BEWIRTUNG, "datum": "2026-03-15"}
    )
    assert antwort.status_code == 200, antwort.text
    v = antwort.json()

    assert v["ausgeglichen"] is True
    assert v["summe_soll"] == v["summe_haben"] == "119.00"
    assert [(p["konto_nr"], p["soll_haben"], p["betrag"]) for p in v["positionen"]] == [
        ("4650", "S", "70.00"),
        ("1576", "S", "19.00"),
        ("4654", "S", "30.00"),
        ("1200", "H", "119.00"),
    ]


def test_vorschau_meldet_die_differenz_statt_eines_fehlers(angemeldet):
    """Die Maske braucht den halbfertigen Stand, sonst kann sie nicht anzeigen,
    wie viel zum Ausgleich fehlt (S1.2)."""
    antwort = angemeldet.post(
        "/api/buchung/vorschau",
        json={
            "zeilen": [
                {"konto": "4980", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
                {"konto": "1200", "soll_haben": "H", "betrag": "100,00"},
            ],
            "datum": "2026-03-15",
        },
    )
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["ausgeglichen"] is False
    assert antwort.json()["differenz"] == "19.00"


def test_jede_zeile_bringt_ihre_eigene_erklaerung_mit(angemeldet):
    """Der Erklär-Hint ist der beworbene Kern des Produkts. Bei einer
    Bewirtung braucht gerade die Zeile 4654 ihre eigene Erklärung — sie ist
    der Teil, der den Gewinn NICHT mindert."""
    antwort = angemeldet.post(
        "/api/buchung/vorschau", json={"zeilen": BEWIRTUNG, "datum": "2026-03-15"}
    )
    zeilen = antwort.json()["zeilen"]
    assert len(zeilen) == 3
    assert all(z["hint"]["kurz"] for z in zeilen), "Es darf nie ein leerer Hint erscheinen"
    assert zeilen[0]["hint"]["kurz"] != zeilen[1]["hint"]["kurz"]
    assert "70" in zeilen[0]["hint"]["kurz"] or "abziehbar" in zeilen[0]["hint"]["kurz"]


def test_buchung_mit_drei_zeilen_landet_als_ein_vorgang(angemeldet):
    antwort = angemeldet.post(
        "/api/buchung",
        json={
            "zeilen": BEWIRTUNG,
            "datum": "2026-03-15",
            "belegdatum": "2026-03-14",
            "leistungsdatum": "2026-03-12",
            "buchungstext": "Geschäftsessen Kunde Meyer",
        },
    )
    assert antwort.status_code == 201, antwort.text
    buchung_id = antwort.json()["buchung_id"]

    with db_sitzung() as db:
        kopf = db.execute(
            text(
                "SELECT buchungsdatum, belegdatum, leistungsdatum, buchungstext"
                "  FROM buchung WHERE id = :b"
            ),
            {"b": buchung_id},
        ).first()
        positionen = db.execute(
            text(
                "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
                " WHERE buchung_id = :b ORDER BY position_nr"
            ),
            {"b": buchung_id},
        ).all()

    assert kopf[0].isoformat() == "2026-03-15"
    assert kopf[1].isoformat() == "2026-03-14", "Belegdatum wurde bisher gar nicht angenommen"
    assert kopf[2].isoformat() == "2026-03-12", "§ 13 UStG hängt am Leistungsdatum"
    assert [(p[0], p[1], p[2]) for p in positionen] == [
        ("4650", "S", Decimal("70.00")),
        ("1576", "S", Decimal("19.00")),
        ("4654", "S", Decimal("30.00")),
        ("1200", "H", Decimal("119.00")),
    ]


def test_journal_zeigt_die_vier_positionen_unter_einem_beleg(angemeldet):
    angemeldet.post(
        "/api/buchung",
        json={"zeilen": BEWIRTUNG, "datum": "2026-03-15", "buchungstext": "Geschäftsessen"},
    )
    journal = angemeldet.get("/api/journal")
    assert journal.status_code == 200, journal.text
    eintrag = journal.json()[0]
    assert len(eintrag["positionen"]) == 4, (
        "Vier Positionen unter EINEM Beleg — nicht zwei Buchungen, die zufällig "
        "zusammengehören"
    )


def test_unausgeglichene_buchung_wird_abgelehnt(angemeldet):
    antwort = angemeldet.post(
        "/api/buchung",
        json={
            "zeilen": [
                {"konto": "4980", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
                {"konto": "1200", "soll_haben": "H", "betrag": "100,00"},
            ],
            "datum": "2026-03-15",
            "buchungstext": "Zahlendreher",
        },
    )
    assert antwort.status_code == 422
    assert "geht nicht auf" in antwort.json()["detail"]


def test_kurzform_funktioniert_weiter(angemeldet):
    """Der E-Rechnungs-Weg benutzt sie noch. Bricht sie, bricht er still mit."""
    antwort = angemeldet.post(
        "/api/buchung",
        json={
            "soll_konto": "4980",
            "haben_konto": "1200",
            "betrag": "119,00",
            "steuerschluessel": "9",
            "datum": "2026-03-15",
            "buchungstext": "Kurzform",
        },
    )
    assert antwort.status_code == 201, antwort.text

    with db_sitzung() as db:
        positionen = db.execute(
            text(
                "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
                " WHERE buchung_id = :b ORDER BY position_nr"
            ),
            {"b": antwort.json()["buchung_id"]},
        ).all()
    assert [(p[0], p[1], p[2]) for p in positionen] == [
        ("4980", "S", Decimal("100.00")),
        ("1576", "S", Decimal("19.00")),
        ("1200", "H", Decimal("119.00")),
    ]


def _positionen(buchung_id: str) -> list[tuple]:
    with db_sitzung() as db:
        return [
            tuple(p)
            for p in db.execute(
                text(
                    "SELECT konto_nr, soll_haben, betrag, steuerschluessel"
                    "  FROM buchungsposition"
                    " WHERE buchung_id = :b ORDER BY position_nr"
                ),
                {"b": buchung_id},
            ).all()
        ]


def test_konto_an_gegenkonto_ohne_bank_und_ohne_schluessel(angemeldet):
    """Die Maske „Konto an Gegenkonto" ohne Steuerschlüssel.

    Jedes Konto gegen jedes — hier eine Privatentnahme gegen Geldtransit, also
    weder Aufwand noch Bank noch Kasse, und ohne Steuer. Bricht dieser Weg,
    bleibt nur „bezahlt über Bank oder Kasse" buchbar.
    """
    antwort = angemeldet.post(
        "/api/buchung",
        json={
            "zeilen": [
                {"konto": "1800", "soll_haben": "S", "betrag": "250,00"},
                {"konto": "1360", "soll_haben": "H", "betrag": "250,00"},
            ],
            "datum": "2026-03-15",
            "buchungstext": "Privatentnahme",
        },
    )
    assert antwort.status_code == 201, antwort.text
    assert _positionen(antwort.json()["buchung_id"]) == [
        ("1800", "S", Decimal("250.00"), None),
        ("1360", "H", Decimal("250.00"), None),
    ]


def test_steuerseite_laesst_sich_gegen_die_steuerart_festlegen(angemeldet):
    """Erlösminderung: Der Erlös steht im SOLL, und dort gehört die Steuer hin.

    Die Kurzform hängt einen Umsatzsteuerschlüssel immer an das Habenkonto —
    hier wäre das die Bank, und die Steuer würde aus der Bankzeile gerechnet.
    Mit Zeilen und dem Schlüssel am Erlöskonto stimmt der Satz.
    """
    antwort = angemeldet.post(
        "/api/buchung",
        json={
            "zeilen": [
                {"konto": "8400", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "3"},
                {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
            ],
            "datum": "2026-03-15",
            "buchungstext": "Gutschrift an Kunden",
        },
    )
    assert antwort.status_code == 201, antwort.text
    assert _positionen(antwort.json()["buchung_id"]) == [
        ("8400", "S", Decimal("100.00"), "3"),
        ("1776", "S", Decimal("19.00"), None),
        ("1200", "H", Decimal("119.00"), None),
    ]


# ---------------------------------------------------------------------------
# Steuersatz statt Steuerschluessel: Die Maske nennt nur den Satz vom Beleg,
# der Dienst erkennt am Konto, ob das Vorsteuer oder Umsatzsteuer ist.
# ---------------------------------------------------------------------------
def _buche_mit_satz(klient, zeilen, text_="Satz statt Schlüssel"):
    return klient.post(
        "/api/buchung",
        json={"zeilen": zeilen, "datum": "2026-03-15", "buchungstext": text_},
    )


def test_satz_auf_aufwandskonto_wird_vorsteuer(angemeldet):
    antwort = _buche_mit_satz(
        angemeldet,
        [
            {"konto": "4980", "soll_haben": "S", "betrag": "119,00", "steuersatz": "19"},
            {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
        ],
    )
    assert antwort.status_code == 201, antwort.text
    assert _positionen(antwort.json()["buchung_id"]) == [
        ("4980", "S", Decimal("100.00"), "9"),
        ("1576", "S", Decimal("19.00"), None),
        ("1200", "H", Decimal("119.00"), None),
    ]


def test_satz_auf_ertragskonto_wird_umsatzsteuer(angemeldet):
    antwort = _buche_mit_satz(
        angemeldet,
        [
            {"konto": "8300", "soll_haben": "H", "betrag": "107,00", "steuersatz": "7"},
            {"konto": "1200", "soll_haben": "S", "betrag": "107,00"},
        ],
    )
    assert antwort.status_code == 201, antwort.text
    assert _positionen(antwort.json()["buchung_id"]) == [
        ("8300", "H", Decimal("100.00"), "2"),
        ("1771", "H", Decimal("7.00"), None),
        ("1200", "S", Decimal("107.00"), None),
    ]


def test_satz_folgt_dem_konto_nicht_der_seite(angemeldet):
    """Erlösminderung im Soll bleibt Umsatzsteuer, Erstattung im Haben Vorsteuer.

    Hinge die Steuerart an der Seite, würde aus der Gutschrift an einen Kunden
    Vorsteuer — ein Abzug, den es nicht gibt.
    """
    antwort = _buche_mit_satz(
        angemeldet,
        [
            {"konto": "8400", "soll_haben": "S", "betrag": "119,00", "steuersatz": "19"},
            {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
        ],
    )
    assert antwort.status_code == 201, antwort.text
    assert _positionen(antwort.json()["buchung_id"])[:2] == [
        ("8400", "S", Decimal("100.00"), "3"),
        ("1776", "S", Decimal("19.00"), None),
    ]

    antwort = _buche_mit_satz(
        angemeldet,
        [
            {"konto": "4980", "soll_haben": "H", "betrag": "119,00", "steuersatz": "19"},
            {"konto": "1200", "soll_haben": "S", "betrag": "119,00"},
        ],
    )
    assert antwort.status_code == 201, antwort.text
    assert _positionen(antwort.json()["buchung_id"])[:2] == [
        ("4980", "H", Decimal("100.00"), "9"),
        ("1576", "H", Decimal("19.00"), None),
    ]


def test_satz_auf_neutralem_konto_folgt_der_seite(angemeldet):
    """Ein Anlagekonto verrät die Steuerart nicht — im Soll ist es ein Kauf."""
    antwort = angemeldet.post(
        "/api/buchung/vorschau",
        json={
            "zeilen": [
                {"konto": "0420", "soll_haben": "S", "betrag": "119,00", "steuersatz": "19"},
                {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
            ],
            "datum": "2026-03-15",
        },
    )
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["zeilen"][0]["steuerschluessel"] == "9"


def test_satz_auf_dem_bankkonto_wird_abgelehnt(angemeldet):
    """Sonst würde die Steuer aus der Bankzeile gerechnet."""
    antwort = _buche_mit_satz(
        angemeldet,
        [
            {"konto": "8400", "soll_haben": "H", "betrag": "119,00"},
            {"konto": "1200", "soll_haben": "S", "betrag": "119,00", "steuersatz": "19"},
        ],
    )
    assert antwort.status_code == 422
    assert "Zahlungsmittelkonto" in antwort.json()["detail"]


def test_satz_und_schluessel_zugleich_werden_abgelehnt(angemeldet):
    antwort = _buche_mit_satz(
        angemeldet,
        [
            {
                "konto": "4980",
                "soll_haben": "S",
                "betrag": "119,00",
                "steuersatz": "19",
                "steuerschluessel": "9",
            },
            {"konto": "1200", "soll_haben": "H", "betrag": "119,00"},
        ],
    )
    assert antwort.status_code == 422


def test_unbekannter_satz_wird_nicht_geraten(angemeldet):
    antwort = _buche_mit_satz(
        angemeldet,
        [
            {"konto": "4980", "soll_haben": "S", "betrag": "116,00", "steuersatz": "16"},
            {"konto": "1200", "soll_haben": "H", "betrag": "116,00"},
        ],
    )
    assert antwort.status_code == 422
    assert "von Hand" in antwort.json()["detail"]


def test_kontensuche_nennt_zahlungsmittelkonten(angemeldet):
    konten = {k["nummer"]: k for k in angemeldet.get("/api/konten?suche=1200").json()}
    assert konten["1200"]["geldkonto"] is True
    konten = {k["nummer"]: k for k in angemeldet.get("/api/konten?suche=4980").json()}
    assert konten["4980"]["geldkonto"] is False


def test_kontenliste_ganz_mit_allen_aufwandskonten(angemeldet):
    """Ohne Suchbegriff kamen nur 40 Konten ab 0005, keines der Klasse 4."""
    konten = angemeldet.get("/api/konten?alle=true").json()
    nummern = [k["nummer"] for k in konten]
    assert len(konten) > 1000
    assert nummern == sorted(nummern)
    vierer = [k for k in konten if k["klasse"] == "4"]
    assert len(vierer) > 200
    assert {"4600", "4930", "4980"} <= {k["nummer"] for k in vierer}
    # Die Suche bleibt begrenzt.
    assert len(angemeldet.get("/api/konten").json()) == 40


def test_beide_eingabeformen_zugleich_werden_abgelehnt(angemeldet):
    """Sonst hinge es von der Auswertungsreihenfolge ab, was gebucht wird."""
    antwort = angemeldet.post(
        "/api/buchung",
        json={
            "zeilen": BEWIRTUNG,
            "soll_konto": "4980",
            "haben_konto": "1200",
            "betrag": "119,00",
            "steuerschluessel": "9",
            "datum": "2026-03-15",
            "buchungstext": "Zweideutig",
        },
    )
    assert antwort.status_code == 422


def test_buchen_ohne_csrf_token_wird_abgewiesen(angemeldet):
    """Buchen ist eine schreibende Aktion — ohne Token kein Zugriff
    (SECURITY.md § 2). Ein fremder Tab darf keine Buchung auslösen können."""
    antwort = angemeldet.post(
        "/api/buchung",
        json={"zeilen": BEWIRTUNG, "datum": "2026-03-15", "buchungstext": "Ohne Token"},
        headers={"X-CSRF-Token": ""},
    )
    assert antwort.status_code == 403


# ---------------------------------------------------------------------------
# E-Rechnung: vom Vorschlag zur Buchung, über HTTP (S2.4)
#
# Die Zuordnung der Vorschlagsfelder auf die Antwort ist handgeschrieben.
# Bricht sie, sieht die Oberfläche einen leeren Vorschlag und der Nutzer tippt
# alles von Hand ab — ohne dass irgendein Dienst-Test rot wird.
# ---------------------------------------------------------------------------
BEISPIELE = pathlib.Path(__file__).parent / "beispiele"

benoetigt_minio = pytest.mark.skipif(
    not os.environ.get("MINIO_ENDPOINT"), reason="Belegarchiv nicht konfiguriert"
)


def _rechnung_einzigartig() -> bytes:
    """Die Beispielrechnung je Testlauf eindeutig machen — sonst greift die
    Dublettenerkennung über den Datei-Hash zwischen den Läufen."""
    roh = (BEISPIELE / "mustang-facturx.xml").read_bytes()
    marker = f"<!-- testlauf {sec.secrets.token_hex(8)} -->".encode()
    return roh.replace(b"?>", b"?>" + marker, 1)


@benoetigt_minio
def test_erechnung_liefert_eine_zeile_je_steuersatz(angemeldet):
    antwort = angemeldet.post(
        "/api/erechnung",
        files={"datei": ("rechnung.xml", _rechnung_einzigartig(), "application/xml")},
    )
    assert antwort.status_code == 201, antwort.text
    v = antwort.json()

    assert v["betrag_brutto"] == "571.04"
    assert v["gegenkonto"] == "1200"
    assert v["gegenkonto_seite"] == "H"
    assert v["gegenkonto_betrag"] == "571.04"

    nach_satz = {z["satz"]: z for z in v["zeilen"]}
    assert set(nach_satz) == {"7.00", "19.00"}
    assert nach_satz["7.00"]["betrag"] == "171.20"
    assert nach_satz["7.00"]["steuerschluessel"] == "8"
    assert nach_satz["19.00"]["betrag"] == "399.84"
    assert nach_satz["19.00"]["steuerschluessel"] == "9"


@benoetigt_minio
def test_erechnungsvorschlag_wird_zu_einer_buchung_mit_fuenf_positionen(angemeldet):
    """Der ganze Weg: Rechnung rein, Konten ergänzt, eine Buchung raus.

    Fünf Positionen, weil aus zwei Erfassungszeilen mit Vorsteuer je zwei
    Kontozeilen werden (netto und Steuer) und das Gegenkonto dazukommt. Die
    Nettobeträge müssen wieder genau die Bemessungsgrundlagen der Rechnung
    sein — sonst steht in der Buchhaltung ein anderer Betrag als auf dem Beleg.
    """
    antwort = angemeldet.post(
        "/api/erechnung",
        files={"datei": ("rechnung.xml", _rechnung_einzigartig(), "application/xml")},
    )
    v = antwort.json()

    konten = {"7.00": "4940", "19.00": "4930"}
    zeilen = [
        {
            "konto": konten[z["satz"]],
            "soll_haben": z["soll_haben"],
            "betrag": z["betrag"],
            "steuerschluessel": z["steuerschluessel"],
        }
        for z in v["zeilen"]
    ]
    zeilen.append(
        {
            "konto": v["gegenkonto"],
            "soll_haben": v["gegenkonto_seite"],
            "betrag": v["gegenkonto_betrag"],
        }
    )

    gebucht = angemeldet.post(
        "/api/buchung",
        json={
            "zeilen": zeilen,
            "datum": "2026-03-15",
            "buchungstext": v["buchungstext"],
            "beleg_id": v["beleg_id"],
            "erech_id": v["erech_id"],
        },
    )
    assert gebucht.status_code == 201, gebucht.text

    with db_sitzung() as db:
        positionen = db.execute(
            text(
                "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
                " WHERE buchung_id = :b ORDER BY position_nr"
            ),
            {"b": gebucht.json()["buchung_id"]},
        ).all()
    assert [(p[0], p[1], p[2]) for p in positionen] == [
        ("4940", "S", Decimal("160.00")),
        ("1571", "S", Decimal("11.20")),
        ("4930", "S", Decimal("336.00")),
        ("1576", "S", Decimal("63.84")),
        ("1200", "H", Decimal("571.04")),
    ]

    # Die Rechnung verschwindet aus den offenen — der Bezug bleibt.
    offen = angemeldet.get("/api/erechnungen").json()
    assert v["erech_id"] not in [o["id"] for o in offen]


# ---------------------------------------------------------------------------
# Berichte als PDF (S5.6)
#
# Geprueft wird hier die Schicht, nicht der Inhalt: Kommt ein PDF heraus, hat
# es die richtigen Kopfzeilen, und wird es ohne Anmeldung verweigert? Was im
# Dokument steht, prueft test_berichte.py.
# ---------------------------------------------------------------------------
def _pdf_holen(klient, pfad: str):
    antwort = klient.get(pfad)
    assert antwort.status_code == 200, antwort.text
    return antwort


def test_saldenliste_kommt_als_pdf(angemeldet):
    angemeldet.post(
        "/api/buchung",
        json={"zeilen": BEWIRTUNG, "datum": "2026-03-15", "buchungstext": "Geschäftsessen"},
    )
    antwort = _pdf_holen(angemeldet, "/api/saldenliste/pdf?jahr=2026")

    assert antwort.content[:5] == b"%PDF-", "Das ist keine PDF-Datei"
    assert antwort.headers["content-type"] == "application/pdf"
    assert "attachment" in antwort.headers["content-disposition"]
    assert "saldenliste-2026.pdf" in antwort.headers["content-disposition"]
    # Eine Auswertung enthaelt saemtliche Salden des Mandanten.
    assert "no-store" in antwort.headers["cache-control"]


def test_kontenblatt_kommt_als_pdf(angemeldet):
    angemeldet.post(
        "/api/buchung",
        json={"zeilen": BEWIRTUNG, "datum": "2026-03-15", "buchungstext": "Geschäftsessen"},
    )
    antwort = _pdf_holen(angemeldet, "/api/kontenblatt/1200/pdf?jahr=2026")
    assert antwort.content[:5] == b"%PDF-"
    assert "kontenblatt-1200-2026.pdf" in antwort.headers["content-disposition"]


def test_kontenblatt_pdf_fuer_unbekanntes_konto_ist_404(angemeldet):
    assert angemeldet.get("/api/kontenblatt/9999999/pdf").status_code == 404


def test_bwa_kommt_als_pdf(angemeldet):
    antwort = _pdf_holen(angemeldet, "/api/bwa/pdf?jahr=2026&monat=3")
    assert antwort.content[:5] == b"%PDF-"
    assert "bwa-2026-03.pdf" in antwort.headers["content-disposition"]


def test_bwa_pdf_lehnt_unmoeglichen_monat_ab(angemeldet):
    assert angemeldet.get("/api/bwa/pdf?jahr=2026&monat=13").status_code == 422


def test_anlagenverzeichnis_kommt_als_pdf(angemeldet):
    """Anlage AVEÜR — nach § 4 Abs. 3 Satz 5 EStG Pflichtanlage."""
    antwort = _pdf_holen(angemeldet, "/api/anlagen/pdf")
    assert antwort.content[:5] == b"%PDF-"
    assert "anlagenverzeichnis.pdf" in antwort.headers["content-disposition"]


def test_berichte_verlangen_eine_anmeldung(klient):
    """Ein Bericht ist der vollstaendigste Datenabzug, den die Anwendung
    kennt. Ohne Sitzung darf er nicht herausgehen."""
    for pfad in (
        "/api/saldenliste/pdf",
        "/api/bwa/pdf?jahr=2026&monat=3",
        "/api/anlagen/pdf",
        "/api/eur/pdf?jahr=2025",
    ):
        assert klient.get(pfad).status_code == 401, pfad


# ---------------------------------------------------------------------------
# Kategorien in Alltagssprache
# ---------------------------------------------------------------------------
def test_kategorien_kommen_mit_konto_und_euer_zeile(angemeldet):
    """Die Einsteigerebene ist nur dann mehr als eine Umbenennung, wenn sie
    beides mitliefert: das Konto dahinter und die Zeile der Anlage EÜR."""
    antwort = angemeldet.get("/api/kategorien?jahr=2026")
    assert antwort.status_code == 200, antwort.text
    k = antwort.json()

    assert k["geladen"] is True
    assert k["ausgaben"] and k["einnahmen"] and k["zahlungswege"]

    buero = next(a for a in k["ausgaben"] if a["schluessel"] == "buerobedarf")
    assert buero["konto_nr"] == "4930"
    assert buero["bezeichnung"] == "Bürobedarf"
    assert buero["verifiziert"] is False, (
        "Die Zuordnung ist eine Entscheidung und wird ungeprüft ausgeliefert"
    )
    assert buero["quelle"], "Ohne Herkunft ist die Zuordnung nicht nachvollziehbar"


def test_kategorien_verlangen_eine_anmeldung(klient):
    assert klient.get("/api/kategorien?jahr=2026").status_code == 401


def test_ueber_eine_kategorie_laesst_sich_buchen(angemeldet):
    """Der ganze Weg der Einsteigermaske: Kategorie holen, daraus die zwei
    Zeilen bauen, buchen. Gebucht wird über denselben Endpunkt wie die
    Kontenmaske — ein eigener Weg für Einsteiger wäre die zweite Wahrheit."""
    k = angemeldet.get("/api/kategorien?jahr=2026").json()
    buero = next(a for a in k["ausgaben"] if a["schluessel"] == "buerobedarf")
    bank = next(z for z in k["zahlungswege"] if z["schluessel"] == "bank")

    gebucht = angemeldet.post(
        "/api/buchung",
        json={
            "zeilen": [
                {
                    "konto": buero["konto_nr"],
                    "soll_haben": "S",
                    "betrag": "119,00",
                    "steuerschluessel": "9",
                },
                {"konto": bank["konto_nr"], "soll_haben": "H", "betrag": "119,00"},
            ],
            "datum": "2026-03-15",
            "buchungstext": buero["bezeichnung"],
        },
    )
    assert gebucht.status_code == 201, gebucht.text

    with db_sitzung() as db:
        positionen = db.execute(
            text(
                "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
                " WHERE buchung_id = :b ORDER BY position_nr"
            ),
            {"b": gebucht.json()["buchung_id"]},
        ).all()
    assert [(p[0], p[1], p[2]) for p in positionen] == [
        ("4930", "S", Decimal("100.00")),
        ("1576", "S", Decimal("19.00")),
        ("1200", "H", Decimal("119.00")),
    ]


# ---------------------------------------------------------------------------
# Umsatzsteuer-Status (S6.4)
# ---------------------------------------------------------------------------
def test_ust_status_ist_abrufbar(angemeldet):
    antwort = angemeldet.get("/api/mandant/ust-status")
    assert antwort.status_code == 200, antwort.text
    s = antwort.json()
    assert s["aktuell"] is not None, "Die Ersteinrichtung legt einen Status an"
    assert s["aktuell"]["kleinunternehmer"] is False
    assert s["verlauf"]


def test_ust_status_laesst_sich_umstellen(angemeldet):
    """Der Kern von S6.4: Vorher gab es keine Route, die das konnte."""
    antwort = angemeldet.post(
        "/api/mandant/ust-status",
        json={
            "kleinunternehmer": True,
            "ust_verfahren": "SOLL",
            "gueltig_ab": "2026-01-01",
            "grund": "Umsatz im Vorjahr unter der Grenze des § 19 UStG",
        },
    )
    assert antwort.status_code == 201, antwort.text

    nachher = angemeldet.get("/api/mandant/ust-status").json()
    assert nachher["aktuell"]["kleinunternehmer"] is True
    assert "§ 19 UStG" in nachher["aktuell"]["grund"]


def test_ust_status_ohne_grund_wird_abgelehnt(angemeldet):
    antwort = angemeldet.post(
        "/api/mandant/ust-status",
        json={
            "kleinunternehmer": True,
            "ust_verfahren": "SOLL",
            "gueltig_ab": "2026-01-01",
            "grund": "x",
        },
    )
    assert antwort.status_code == 422


def test_ust_status_ohne_anmeldung_ist_gesperrt(klient):
    assert klient.get("/api/mandant/ust-status").status_code == 401

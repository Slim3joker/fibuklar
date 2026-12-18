"""Wechselkurse und Umrechnung von Fremdwährung in Euro.

Zwei Kurse, beide mit Fundstelle (Migration 0040):

- **EZB-Referenzkurs** je Arbeitstag, aus dem Datenportal der EZB.
- **Umsatzsteuer-Umrechnungskurs** je Monat, den das BMF nach § 16 Abs. 6
  UStG bekanntgibt, aus dem Datenportal des BMF.

Notiert wird wie bei EZB und BMF: Einheiten der Fremdwährung für einen Euro.
Euro = Fremdbetrag / Kurs, kaufmännisch auf Cent gerundet.

Ein Kurs wird einmal abgerufen und dann aus der Tabelle gelesen. Der Rechner
zeigt, was die amtlichen Kurse ergeben — nicht, was eine Bank oder ein
Zahlungsdienst mit eigenem Kurs und Gebühren abbucht.
"""
from __future__ import annotations

import csv
import html
import io
import re
import urllib.error
import urllib.request
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import text
from sqlalchemy.orm import Session

EZB = "EZB_TAG"
BMF = "BMF_UST_MONAT"

EZB_URL = (
    "https://data-api.ecb.europa.eu/service/data/EXR/D.{w}.EUR.SP00.A"
    "?startPeriod={von}&endPeriod={bis}&format=csvdata"
)
BMF_BASIS = "https://www.bundesfinanzministerium.de"
BMF_PORTAL = (
    BMF_BASIS + "/Datenportal/Daten/offene-daten/steuern-zoelle/"
    "umsatzsteuer-umrechnungskurse/umsatzsteuer-umrechnungskurse.html"
)

# So weit wird zurückgeschaut, wenn am gefragten Tag kein Kurs festgestellt
# wurde (Wochenende, Feiertage des TARGET-Systems wie Ostern).
RUECKSCHAU_TAGE = 10

MONATE = [
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
]

CENT = Decimal("0.01")


class KursFehler(ValueError):
    """Ein Kurs lässt sich nicht bestimmen; die Meldung ist für Menschen."""


def _abrufen(url: str) -> bytes:
    anfrage = urllib.request.Request(url, headers={"User-Agent": "FibuKlar"})
    with urllib.request.urlopen(anfrage, timeout=20) as antwort:  # noqa: S310
        return antwort.read()


def _waehrung(w: str) -> str:
    w = w.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", w):
        raise KursFehler("Die Währung bitte als dreistelligen Code angeben, z. B. USD.")
    if w == "EUR":
        raise KursFehler("Euro muss nicht umgerechnet werden.")
    return w


def _speichern(db: Session, zeilen: list[dict]) -> int:
    for z in zeilen:
        db.execute(
            text(
                "INSERT INTO wechselkurs (quelle, waehrung, stichtag, kurs, fundstelle)"
                " VALUES (:quelle, :waehrung, :stichtag, :kurs, :fundstelle)"
                " ON CONFLICT (quelle, waehrung, stichtag) DO UPDATE"
                "   SET kurs = EXCLUDED.kurs, fundstelle = EXCLUDED.fundstelle,"
                "       abgerufen_am = now()"
                " WHERE wechselkurs.kurs <> EXCLUDED.kurs"
                "    OR wechselkurs.fundstelle <> EXCLUDED.fundstelle"
            ),
            z,
        )
    return len(zeilen)


# ---------------------------------------------------------------------------
# BMF: Umsatzsteuer-Umrechnungskurse je Monat
# ---------------------------------------------------------------------------
def bmf_csv_link(seite: str, jahr: int) -> str | None:
    """Der Link zur CSV des Jahres auf der Seite des Datenportals.

    Der Link trägt eine Versionsnummer (``&v=12``), die mit jeder monatlichen
    Fortschreibung steigt. Deshalb wird er jedes Mal von der Seite gelesen.
    """
    m = re.search(rf'href="([^"]*uu-kurse-{jahr}-csv\.csv[^"]*)"', seite)
    return html.unescape(m.group(1)) if m else None


def _zahl(roh: str) -> Decimal:
    return Decimal(roh.replace(".", "").replace(",", "."))


def bmf_csv_lesen(inhalt: bytes, jahr: int) -> list[dict]:
    """Liest die Monatsübersicht des BMF.

    Aufbau: eine Zeile je Land, Spalte „Währung" mit „1 Euro", dann zwölf
    Monate als „1,1738 USD". Unter der Tabelle die Fußnoten mit dem
    BMF-Schreiben je Monat: „[9] entsprechend BMF-Schreiben vom 1. Oktober
    2026 - III C 3 - S 7329/…".
    """
    text_ = inhalt.decode("cp1252")
    zeilen = list(csv.reader(io.StringIO(text_), delimiter=";"))
    kopf = next((z for z in zeilen if len(z) > 13 and z[0].strip() == "Land"), None)
    if kopf is None:
        raise KursFehler("Die Kursdatei des BMF hat einen unbekannten Aufbau.")
    for i, monat in enumerate(MONATE):
        if not kopf[2 + i].strip().startswith(monat):
            raise KursFehler("Die Kursdatei des BMF hat einen unbekannten Aufbau.")

    schreiben: dict[int, str] = {}
    for z in zeilen:
        m = re.match(r"^\s*\[(\d{1,2})\]\s*entsprechend\s+(BMF-Schreiben.+?)\s*$", z[0] if z else "")
        if m:
            schreiben[int(m.group(1))] = m.group(2)

    kurse: list[dict] = []
    for z in zeilen:
        if len(z) < 14 or z[1].strip() != "1 Euro":
            continue
        for i in range(12):
            zelle = z[2 + i].strip()
            if not zelle:
                continue
            # Meist „1,1738 USD“; 2025 steht bei Korea „1.634,39KRW“ ohne Leerzeichen.
            m = re.fullmatch(r"([\d.]+,\d+)\s*([A-Z]{3})", zelle)
            if not m:
                raise KursFehler(f"Unlesbarer Kurs in der BMF-Datei: „{zelle}“ ({z[0]}).")
            fundstelle = f"Umsatzsteuer-Umrechnungskurse {jahr}, {MONATE[i]}"
            if i + 1 in schreiben:
                fundstelle += f" — {schreiben[i + 1]}"
            kurse.append(
                {
                    "quelle": BMF,
                    "waehrung": m.group(2),
                    "stichtag": date(jahr, i + 1, 1),
                    "kurs": _zahl(m.group(1)),
                    "fundstelle": fundstelle,
                }
            )
    if not kurse:
        raise KursFehler(f"Die Kursdatei des BMF für {jahr} enthält keine Kurse.")
    return kurse


def bmf_laden(db: Session, jahr: int) -> int:
    """Holt die Monatskurse eines Jahres aus dem Datenportal des BMF."""
    try:
        seite = _abrufen(BMF_PORTAL).decode("utf-8", "replace")
        link = bmf_csv_link(seite, jahr)
        if not link:
            raise KursFehler(f"Das Datenportal des BMF führt für {jahr} keine Kursdatei.")
        inhalt = _abrufen(BMF_BASIS + link)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise KursFehler("Das Datenportal des BMF ist gerade nicht erreichbar.") from e
    return _speichern(db, bmf_csv_lesen(inhalt, jahr))


def kurs_bmf(db: Session, waehrung: str, tag: date) -> dict | None:
    """Der Umsatzsteuer-Umrechnungskurs des Monats, oder None, wenn das BMF
    ihn (noch) nicht bekanntgegeben hat — er erscheint Anfang des Folgemonats."""
    waehrung = _waehrung(waehrung)
    monat = tag.replace(day=1)

    def lesen():
        return db.execute(
            text(
                "SELECT kurs, fundstelle FROM wechselkurs"
                " WHERE quelle = :q AND waehrung = :w AND stichtag = :t"
            ),
            {"q": BMF, "w": waehrung, "t": monat},
        ).first()

    z = lesen()
    if z is None and monat < date.today().replace(day=1):
        try:
            bmf_laden(db, monat.year)
        except KursFehler:
            return None
        z = lesen()
    if z is None:
        return None
    return {"kurs": z[0], "monat": monat, "fundstelle": z[1]}


# ---------------------------------------------------------------------------
# EZB: Referenzkurs je Tag
# ---------------------------------------------------------------------------
def ezb_csv_lesen(inhalt: bytes, waehrung: str) -> list[dict]:
    kurse = []
    for z in csv.DictReader(io.StringIO(inhalt.decode("utf-8"))):
        if z.get("CURRENCY") not in (None, waehrung) or not z.get("OBS_VALUE"):
            continue
        tag = date.fromisoformat(z["TIME_PERIOD"])
        try:
            kurs = Decimal(z["OBS_VALUE"])
        except InvalidOperation:
            raise KursFehler(f"Unlesbarer Kurs der EZB: „{z['OBS_VALUE']}“.") from None
        kurse.append(
            {
                "quelle": EZB,
                "waehrung": waehrung,
                "stichtag": tag,
                "kurs": kurs,
                "fundstelle": (
                    f"Euro-Referenzkurs der EZB vom {tag:%d.%m.%Y}"
                    f" (Datenreihe EXR.D.{waehrung}.EUR.SP00.A)"
                ),
            }
        )
    return kurse


def ezb_laden(db: Session, waehrung: str, von: date, bis: date) -> int:
    url = EZB_URL.format(w=waehrung, von=von.isoformat(), bis=bis.isoformat())
    try:
        inhalt = _abrufen(url)
    except urllib.error.HTTPError as e:
        # Die EZB antwortet mit 404, wenn es im Zeitraum keinen Kurs gibt —
        # oder die Währung nicht führt.
        if e.code == 404:
            return 0
        raise KursFehler("Die EZB ist gerade nicht erreichbar.") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise KursFehler("Die EZB ist gerade nicht erreichbar.") from e
    return _speichern(db, ezb_csv_lesen(inhalt, waehrung))


def kurs_ezb(db: Session, waehrung: str, tag: date) -> dict | None:
    """Der Referenzkurs des Tages. Wurde an dem Tag keiner festgestellt, der
    letzte davor — mit seinem eigenen Datum, damit das sichtbar bleibt."""
    waehrung = _waehrung(waehrung)
    if tag > date.today():
        raise KursFehler("Für einen künftigen Tag gibt es keinen Kurs.")

    def lesen():
        return db.execute(
            text(
                "SELECT stichtag, kurs, fundstelle FROM wechselkurs"
                " WHERE quelle = :q AND waehrung = :w"
                "   AND stichtag BETWEEN :von AND :bis"
                " ORDER BY stichtag DESC LIMIT 1"
            ),
            {"q": EZB, "w": waehrung, "von": tag - timedelta(days=RUECKSCHAU_TAGE), "bis": tag},
        ).first()

    z = lesen()
    # Gespeichert ist nur ein älterer Tag: Der gefragte ist vielleicht noch nicht
    # abgerufen. Ein Wochenende kostet so eine Anfrage mehr — dafür steht nie
    # der Freitag da, wenn es den Montag längst gibt.
    if z is None or z[0] != tag:
        ezb_laden(db, waehrung, tag - timedelta(days=RUECKSCHAU_TAGE), tag)
        z = lesen()
    if z is None:
        return None
    return {"kurs": z[1], "tag": z[0], "fundstelle": z[2]}


# ---------------------------------------------------------------------------
# Umrechnen
# ---------------------------------------------------------------------------
def in_euro(betrag: Decimal, kurs: Decimal) -> Decimal:
    return (betrag / kurs).quantize(CENT, rounding=ROUND_HALF_UP)


def umrechnen(db: Session, *, waehrung: str, tag: date, betrag: Decimal | None) -> dict:
    waehrung = _waehrung(waehrung)
    if betrag is not None and betrag <= 0:
        raise KursFehler("Der Betrag muss größer als null sein.")

    ergebnis: dict = {
        "waehrung": waehrung,
        "tag": tag.isoformat(),
        "betrag": None if betrag is None else str(betrag),
        "ezb": None,
        "ezb_meldung": None,
        "bmf": None,
        "bmf_meldung": None,
    }

    try:
        ezb = kurs_ezb(db, waehrung, tag)
    except KursFehler as e:
        ezb, ergebnis["ezb_meldung"] = None, str(e)
    if ezb:
        ergebnis["ezb"] = {
            "kurs": format(ezb["kurs"].normalize(), "f"),
            "tag": ezb["tag"].isoformat(),
            "fundstelle": ezb["fundstelle"],
            "euro": None if betrag is None else str(in_euro(betrag, ezb["kurs"])),
        }
    elif not ergebnis["ezb_meldung"]:
        ergebnis["ezb_meldung"] = (
            f"Die EZB führt für {waehrung} um diesen Tag keinen Referenzkurs."
        )

    try:
        bmf = kurs_bmf(db, waehrung, tag)
    except KursFehler as e:
        bmf, ergebnis["bmf_meldung"] = None, str(e)
    if bmf:
        ergebnis["bmf"] = {
            "kurs": format(bmf["kurs"].normalize(), "f"),
            "monat": bmf["monat"].isoformat()[:7],
            "fundstelle": bmf["fundstelle"],
            "euro": None if betrag is None else str(in_euro(betrag, bmf["kurs"])),
        }
    elif not ergebnis["bmf_meldung"]:
        ergebnis["bmf_meldung"] = (
            f"Für {MONATE[tag.month - 1]} {tag.year} hat das BMF noch keinen Kurs für"
            f" {waehrung} bekanntgegeben. Er erscheint Anfang des Folgemonats."
        )
    return ergebnis


def waehrungen(db: Session) -> list[str]:
    """Die Währungen mit amtlichem Kurs — die Liste der Euro-Referenzkurse."""
    return [
        z[0]
        for z in db.execute(
            text("SELECT DISTINCT waehrung FROM wechselkurs ORDER BY waehrung")
        ).all()
    ]

"""Tests der Belegbrücke Paperless → fibuklar (app/wartung/paperless_bruecke.py).

Die fibuklar-Seite ist echt: die Anwendung über den TestClient, mit einem
echten Agent-Zugang und dem Speicherarchiv. Paperless ist nachgebaut — nur
die Aufrufe, die die Brücke braucht (Tags, benutzerdefinierte Felder,
Dokumentliste, Original, Massenbearbeitung), so wie Paperless-ngx 3.2.1 sie
am 20.10.2026 auf dem Server beantwortete.

Geprüft wird:
- ein neues Dokument wird Beleg und in Paperless als übergeben markiert;
- die Quelle ist GMAIL bei Tag „eingang-gmail“, sonst SCAN;
- dieselbe Datei zweimal in Paperless ergibt einen Beleg;
- abgelehnte Dateien und Konflikte werden markiert und nicht wiederholt;
- Netzfehler markieren nichts, die nächste Runde versucht es erneut;
- ein ungültiger Zugang hält die Brücke an;
- ein Tag ``fibuklar``, den Paperless-AI vorher vergibt, hält den Beleg nicht auf.
"""
from __future__ import annotations

import json
import os
import urllib.parse

import pytest
from sqlalchemy import text

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.services import beleg_vorschlag as bv  # noqa: E402
from app.wartung import dateinamen_nachtragen  # noqa: E402
from app.wartung import paperless_bruecke as pb  # noqa: E402
from test_api_agent import Bot, _rechnung, archiv, db, klient  # noqa: E402,F401 — Fixtures

PAPERLESS = "http://paperless.test"
FIBUKLAR = "http://fibuklar.test"


class NachgebautesPaperless:
    def __init__(self):
        self.tags: dict[str, int] = {}
        self.felder: dict[str, int] = {}
        self.dokumente: dict[int, dict] = {}
        self.download_kaputt: set[int] = set()

    def tag(self, name: str) -> int:
        if name not in self.tags:
            self.tags[name] = len(self.tags) + 1
        return self.tags[name]

    def dokument(self, did: int, inhalt: bytes, tags=(), name=None) -> None:
        self.dokumente[did] = {
            "id": did,
            "original_file_name": name,
            "added": f"2026-10-20T10:0{did % 10}:00+02:00",
            "tags": [self.tag(t) for t in tags],
            "custom_fields": [],
            "inhalt": inhalt,
        }

    def feldwert(self, did: int) -> str | None:
        fid = self.felder.get("FibuKlar-Beleg")
        werte = [c["value"] for c in self.dokumente[did]["custom_fields"] if c["field"] == fid]
        return werte[0] if werte else None

    def tags_von(self, did: int) -> set[str]:
        namen = {v: k for k, v in self.tags.items()}
        return {namen[t] for t in self.dokumente[did]["tags"]}

    def antworte(self, methode: str, url: str, rumpf: bytes | None) -> pb.Antwort:
        teile = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(teile.query)
        pfad = teile.path
        if pfad == "/api/tags/" and methode == "GET":
            name = q["name__iexact"][0]
            treffer = [{"id": self.tags[name], "name": name}] if name in self.tags else []
            return pb.Antwort(200, {"results": treffer})
        if pfad == "/api/tags/" and methode == "POST":
            name = json.loads(rumpf)["name"]
            return pb.Antwort(201, {"id": self.tag(name), "name": name})
        if pfad == "/api/custom_fields/" and methode == "GET":
            name = q["name__iexact"][0]
            treffer = [{"id": self.felder[name], "name": name}] if name in self.felder else []
            return pb.Antwort(200, {"results": treffer})
        if pfad == "/api/custom_fields/" and methode == "POST":
            daten = json.loads(rumpf)
            assert daten["data_type"] == "string"
            self.felder[daten["name"]] = len(self.felder) + 1
            return pb.Antwort(201, {"id": self.felder[daten["name"]], "name": daten["name"]})
        if pfad == "/api/documents/" and methode == "GET":
            ohne = {int(x) for x in q["custom_fields__id__none"][0].split(",")}
            offen = [
                {k: v for k, v in d.items() if k != "inhalt"}
                for d in sorted(self.dokumente.values(), key=lambda d: d["id"])
                if not ohne & {c["field"] for c in d["custom_fields"]}
            ]
            return pb.Antwort(200, {"results": offen, "next": None})
        if pfad.endswith("/download/"):
            did = int(pfad.split("/")[3])
            if did in self.download_kaputt:
                return pb.Antwort(500, None, b"")
            return pb.Antwort(200, None, self.dokumente[did]["inhalt"])
        if pfad == "/api/documents/bulk_edit/":
            daten = json.loads(rumpf)
            for did in daten["documents"]:
                d = self.dokumente[did]
                if daten["method"] == "add_tag":
                    if daten["parameters"]["tag"] not in d["tags"]:
                        d["tags"].append(daten["parameters"]["tag"])
                elif daten["method"] == "modify_custom_fields":
                    for fid, wert in daten["parameters"]["add_custom_fields"].items():
                        d["custom_fields"] = [
                            c for c in d["custom_fields"] if c["field"] != int(fid)
                        ] + [{"field": int(fid), "value": wert}]
                else:
                    raise AssertionError(daten["method"])
            return pb.Antwort(200, {"result": "OK"})
        raise AssertionError(f"Unerwartet: {methode} {url}")


class Leitung(pb.Http):
    """Paperless an den Nachbau, fibuklar an die echte Anwendung."""

    def __init__(self, paperless: NachgebautesPaperless, klient):
        self.paperless = paperless
        self.klient = klient

    def anfrage(self, methode, url, *, kopf=None, rumpf=None):
        if url.startswith(PAPERLESS):
            return self.paperless.antworte(methode, url, rumpf)
        pfad = url[len(FIBUKLAR):]
        a = self.klient.request(methode, pfad, headers=kopf or {}, content=rumpf)
        try:
            daten = a.json()
        except ValueError:
            daten = None
        return pb.Antwort(a.status_code, daten, a.content)


@pytest.fixture()
def bot(db, archiv):
    return Bot(db, rechte=("BELEG_ANLEGEN",))


@pytest.fixture()
def paperless():
    return NachgebautesPaperless()


@pytest.fixture()
def bruecke(bot, paperless, klient):
    return pb.Bruecke(
        paperless_url=PAPERLESS,
        paperless_token="paperless-test",
        fibuklar_url=FIBUKLAR,
        agent_token=bot.token,
        http=Leitung(paperless, klient),
    )


def _herkunft(db, bot, paperless_id: int) -> list[tuple]:
    # Je Mandant: Die Testdatenbank behält Zeilen früherer Läufe.
    return db.execute(
        text(
            "SELECT quelle, quelle_ref, beleg_id FROM beleg_herkunft"
            " WHERE paperless_id = :p AND mandant_id = :m ORDER BY quelle"
        ),
        {"p": paperless_id, "m": bot.mandant_id},
    ).all()


def test_neue_dokumente_werden_belege_mit_quelle(db, bot, paperless, bruecke):
    paperless.dokument(101, _rechnung("119,00"))
    paperless.dokument(102, _rechnung("59,50"), tags=["eingang-gmail"])

    z = bruecke.runde()
    assert z["neu"] == 2 and z["fehler"] == 0
    assert "fibuklar" in paperless.tags_von(101) and "fibuklar" in paperless.tags_von(102)
    db.rollback()
    # Im Feld steht die Beleg-ID aus fibuklar.
    assert paperless.feldwert(101) == str(_herkunft(db, bot, 101)[0][2])
    assert [r[:2] for r in _herkunft(db, bot, 101)] == [("SCAN", "paperless:101")]
    assert [r[:2] for r in _herkunft(db, bot, 102)] == [("GMAIL", "paperless:102")]
    # Nächste Runde: nichts mehr offen.
    assert sum(bruecke.runde().values()) == 0


def test_dieselbe_datei_zweimal_ist_ein_beleg(db, bot, paperless, bruecke):
    datei = _rechnung()
    paperless.dokument(201, datei)
    paperless.dokument(202, datei)
    z = bruecke.runde()
    assert (z["neu"], z["vorhanden"]) == (1, 1)
    db.rollback()
    assert _herkunft(db, bot, 201)[0][2] == _herkunft(db, bot, 202)[0][2]


def test_abgelehnte_datei_wird_markiert_und_nicht_wiederholt(paperless, bruecke):
    paperless.dokument(301, b"Nur Text, keine Rechnung.")
    assert bruecke.runde()["abgelehnt"] == 1
    assert "fibuklar-abgelehnt" in paperless.tags_von(301)
    assert paperless.feldwert(301) == "abgelehnt"
    assert sum(bruecke.runde().values()) == 0


def test_konflikt_wird_markiert(paperless, bruecke):
    paperless.dokument(401, _rechnung())
    bruecke.runde()
    # In Paperless bearbeitet: dieselbe ID, andere Datei, Feld entfernt.
    paperless.dokumente[401]["inhalt"] = _rechnung("1,00")
    paperless.dokumente[401]["custom_fields"] = []
    assert bruecke.runde()["konflikt"] == 1
    assert "fibuklar-konflikt" in paperless.tags_von(401)
    assert paperless.feldwert(401) == "konflikt"


def test_netzfehler_markiert_nichts(paperless, bruecke):
    paperless.dokument(501, _rechnung())
    paperless.download_kaputt.add(501)
    assert bruecke.runde()["fehler"] == 1
    assert paperless.tags_von(501) == set() and paperless.feldwert(501) is None
    paperless.download_kaputt.clear()
    assert bruecke.runde()["neu"] == 1


def test_ungueltiger_zugang_haelt_an(paperless, bruecke):
    bruecke.agent_token = "fka_gibt_es_nicht"
    paperless.dokument(601, _rechnung())
    with pytest.raises(SystemExit, match="401"):
        bruecke.runde()
    assert paperless.tags_von(601) == set()


def test_tag_der_ki_haelt_den_beleg_nicht_auf(db, bot, paperless, bruecke):
    """20.10.2026: Paperless-AI gab dem ersten Testdokument den Tag „fibuklar“,
    bevor die Brücke es angefasst hatte. Entscheidend ist das Feld, nicht der Tag."""
    paperless.dokument(701, _rechnung(), tags=["fibuklar"])
    assert bruecke.runde()["neu"] == 1
    db.rollback()
    assert paperless.feldwert(701) == str(_herkunft(db, bot, 701)[0][2])


def _name(db, bot, paperless_id: int) -> str:
    db.rollback()
    beleg_id = _herkunft(db, bot, paperless_id)[0][2]
    return bv.einzeln(db, bot.mandant_id, beleg_id)["dateiname"]


def test_beleg_heisst_wie_die_datei_in_paperless(db, bot, paperless, bruecke):
    """20.10.2026: Bis dahin hieß jeder Beleg „paperless-<Nummer>“."""
    paperless.dokument(801, _rechnung(), name="Notar Kosten Eintragung der UG.pdf")
    bruecke.runde()
    assert _name(db, bot, 801) == "Notar Kosten Eintragung der UG.pdf"


def test_alte_namen_werden_nachgetragen(db, bot, paperless, bruecke):
    paperless.dokument(802, _rechnung())  # ohne Namen: wie vor dem 20.10.2026
    bruecke.runde()
    assert _name(db, bot, 802) == "paperless-802"

    dateinamen_nachtragen.nachtragen(db, {802: "Rechnung März.pdf"})
    assert _name(db, bot, 802) == "Rechnung März.pdf"
    # Ein zweiter Lauf lässt den umbenannten Beleg in Ruhe.
    laeufe = lambda: db.execute(  # noqa: E731
        text("SELECT count(*) FROM beleg_extraktion WHERE beleg_id = :b"),
        {"b": _herkunft(db, bot, 802)[0][2]},
    ).scalar()
    vorher = laeufe()
    dateinamen_nachtragen.nachtragen(db, {802: "Rechnung März.pdf"})
    assert laeufe() == vorher

"""Belegbrücke: neue Dokumente aus Paperless in den fibuklar-Belegeingang.

Block D des Belegwegs Gmail → Paperless → fibuklar, erster Teil: nur der
Transport. Buchungsvorschläge macht die Brücke nicht.

DER ABLAUF JE RUNDE

1. Was übergeben ist, steht im benutzerdefinierten Feld ``FibuKlar-Beleg``
   des Dokuments: die Beleg-ID, ``konflikt`` (Paperless-ID gehört in
   fibuklar schon zu einer anderen Datei, HTTP 409) oder ``abgelehnt``
   (fibuklar nimmt die Datei nicht, HTTP 422 — etwa ein Dateityp außer PDF,
   JPEG, PNG). Feld und drei Tags legt die Brücke selbst an.
2. Geholt werden alle Dokumente ohne dieses Feld, älteste zuerst.
3. Je Dokument die ORIGINALDATEI laden (``?original=true``) — nicht die
   Archivfassung mit OCR-Ebene; deren Prüfsumme wäre eine andere.
4. An ``POST /api/agent/belege``: Quelle ``GMAIL``, wenn das Dokument den
   Tag ``eingang-gmail`` trägt, sonst ``SCAN``; ``quelle_ref``
   ``paperless:<id>``, dazu Paperless-ID, Eingangszeit und SHA-256. Als
   Dateiname geht der ursprüngliche Name aus Paperless mit — so heißt der
   Beleg im Belegeingang wie die Datei, die Hakan hochgeladen hat.
5. Antwort 201 oder 200: Tag ``fibuklar``, Feld = Beleg-ID. 409: Tag
   ``fibuklar-konflikt``, Feld ``konflikt``. 422: Tag ``fibuklar-abgelehnt``,
   Feld ``abgelehnt``. Alles andere (Netz, 5xx, 401): nichts markieren,
   nächste Runde noch einmal.

WARUM EIN FELD UND NICHT DER TAG

Bis 20.10.2026 entschied der Tag ``fibuklar``, was erledigt ist. Paperless-AI
vergibt aber vorhandene Tags selbst — und gab dem ersten Testdokument genau
diesen Tag, bevor die Brücke es angefasst hatte. Ein echter Beleg wäre so nie
in fibuklar angekommen. Das Feld ``FibuKlar-Beleg`` beschreibt nur die
Brücke; die Tags bleiben als Anzeige in der Dokumentliste.

Doppelt einliefern ist harmlos: fibuklar erkennt dieselbe Datei an ihrer
Prüfsumme und antwortet 200 mit derselben Beleg-ID (AGENT-01).

GEHEIMNISSE

Beide Zugänge liegen als Dateien auf dem Server (``/etc/fibuklar``, nur root
lesbar) und werden schreibgeschützt in den Container gehängt. Sie stehen
nicht in Umgebungsvariablen, nicht im Code und nie im Protokoll. Das
Protokoll nennt Paperless-ID, Beleg-ID und Ergebnis — keine Dateinamen,
Titel, Beträge oder Absender.

Aufruf:
    python app/wartung/paperless_bruecke.py            # eine Runde
    python app/wartung/paperless_bruecke.py --schleife 120
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime

TAG_UEBERGEBEN = "fibuklar"
TAG_KONFLIKT = "fibuklar-konflikt"
TAG_ABGELEHNT = "fibuklar-abgelehnt"
TAG_GMAIL = "eingang-gmail"
FELD = "FibuKlar-Beleg"


def _protokoll(text: str) -> None:
    print(f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S} {text}", flush=True)


def _geheimnis(pfad: str) -> str:
    with open(pfad, encoding="utf-8") as f:
        wert = f.read().strip()
    if not wert:
        raise SystemExit(f"Die Datei {pfad} ist leer.")
    return wert


@dataclass
class Antwort:
    status: int
    daten: object = None
    roh: bytes = b""


class Http:
    """Dünne Hülle um urllib — eigene Klasse, damit Tests sie ersetzen können."""

    def __init__(self, zeitlimit: float = 120):
        self.zeitlimit = zeitlimit

    def anfrage(
        self,
        methode: str,
        url: str,
        *,
        kopf: dict[str, str] | None = None,
        rumpf: bytes | None = None,
    ) -> Antwort:
        req = urllib.request.Request(url, data=rumpf, method=methode, headers=kopf or {})
        try:
            with urllib.request.urlopen(req, timeout=self.zeitlimit) as a:  # noqa: S310
                roh = a.read()
                status = a.status
        except urllib.error.HTTPError as e:
            roh, status = e.read(), e.code
        daten = None
        if roh[:1] in (b"{", b"["):
            try:
                daten = json.loads(roh)
            except ValueError:
                daten = None
        return Antwort(status=status, daten=daten, roh=roh)


def dateiname(dokument: dict) -> str:
    """Der Name, unter dem der Beleg in fibuklar erscheint.

    Bis 20.10.2026 ging ``paperless-<id>`` mit; im Belegeingang hieß dann
    jeder Beleg gleich, und erkannt wurde er erst nach dem Öffnen. Jetzt der
    ursprüngliche Dateiname, sonst der Titel, erst zuletzt die Nummer.
    """
    roh = (dokument.get("original_file_name") or dokument.get("title") or "").strip()
    sauber = "".join(z for z in roh if z not in '"\\/\r\n\t').strip()
    return sauber[:200] or f"paperless-{dokument['id']}"


def _multipart(felder: dict[str, str], datei: bytes, dateiname: str) -> tuple[bytes, str]:
    grenze = f"----fibuklar{uuid.uuid4().hex}"
    teile: list[bytes] = []
    for name, wert in felder.items():
        teile.append(
            f'--{grenze}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{wert}\r\n'.encode()
        )
    teile.append(
        f'--{grenze}\r\nContent-Disposition: form-data; name="datei"; filename="{dateiname}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n".encode()
        + datei
        + b"\r\n"
    )
    teile.append(f"--{grenze}--\r\n".encode())
    return b"".join(teile), f"multipart/form-data; boundary={grenze}"


@dataclass
class Bruecke:
    paperless_url: str
    paperless_token: str
    fibuklar_url: str
    agent_token: str
    http: Http = field(default_factory=Http)
    _tags: dict[str, int] = field(default_factory=dict)
    _feld: int | None = None

    # -- Paperless ---------------------------------------------------------
    def _p(self, methode: str, pfad: str, nutzlast: dict | None = None) -> Antwort:
        kopf = {"Authorization": f"Token {self.paperless_token}", "Accept": "application/json"}
        rumpf = None
        if nutzlast is not None:
            kopf["Content-Type"] = "application/json"
            rumpf = json.dumps(nutzlast).encode()
        return self.http.anfrage(methode, self.paperless_url.rstrip("/") + pfad, kopf=kopf, rumpf=rumpf)

    def tag_id(self, name: str) -> int:
        if name in self._tags:
            return self._tags[name]
        a = self._p("GET", "/api/tags/?name__iexact=" + urllib.parse.quote(name))
        if a.status != 200 or not isinstance(a.daten, dict):
            raise RuntimeError(f"Paperless: Tags nicht lesbar (HTTP {a.status}).")
        treffer = a.daten.get("results") or []
        if treffer:
            self._tags[name] = int(treffer[0]["id"])
        else:
            neu = self._p("POST", "/api/tags/", {"name": name, "matching_algorithm": 0})
            if neu.status not in (200, 201) or not isinstance(neu.daten, dict):
                raise RuntimeError(f"Paperless: Tag {name} nicht anlegbar (HTTP {neu.status}).")
            self._tags[name] = int(neu.daten["id"])
            _protokoll(f"Paperless: Tag {name} angelegt.")
        return self._tags[name]

    def feld_id(self) -> int:
        """Das benutzerdefinierte Feld, in dem die Brücke das Ergebnis vermerkt."""
        if self._feld is not None:
            return self._feld
        a = self._p("GET", "/api/custom_fields/?name__iexact=" + urllib.parse.quote(FELD))
        if a.status != 200 or not isinstance(a.daten, dict):
            raise RuntimeError(f"Paperless: Felder nicht lesbar (HTTP {a.status}).")
        treffer = a.daten.get("results") or []
        if treffer:
            self._feld = int(treffer[0]["id"])
        else:
            neu = self._p("POST", "/api/custom_fields/", {"name": FELD, "data_type": "string"})
            if neu.status not in (200, 201) or not isinstance(neu.daten, dict):
                raise RuntimeError(f"Paperless: Feld {FELD} nicht anlegbar (HTTP {neu.status}).")
            self._feld = int(neu.daten["id"])
            _protokoll(f"Paperless: Feld {FELD} angelegt.")
        return self._feld

    def offene_dokumente(self) -> list[dict]:
        pfad = (
            f"/api/documents/?custom_fields__id__none={self.feld_id()}"
            "&ordering=added&page_size=50"
        )
        dokumente: list[dict] = []
        while pfad:
            a = self._p("GET", pfad)
            if a.status != 200 or not isinstance(a.daten, dict):
                raise RuntimeError(f"Paperless: Dokumente nicht lesbar (HTTP {a.status}).")
            dokumente += a.daten.get("results") or []
            weiter = a.daten.get("next")
            pfad = urllib.parse.urlsplit(weiter)._replace(scheme="", netloc="").geturl() if weiter else ""
        return dokumente

    def markieren(self, dokument_id: int, tag: str, wert: str) -> None:
        """Erst der Tag (Anzeige), dann das Feld (das Ergebnis). Scheitert das
        Feld, liefert die nächste Runde noch einmal — fibuklar antwortet 200."""
        for nutzlast in (
            {"documents": [dokument_id], "method": "add_tag", "parameters": {"tag": self.tag_id(tag)}},
            {
                "documents": [dokument_id],
                "method": "modify_custom_fields",
                "parameters": {
                    "add_custom_fields": {str(self.feld_id()): wert[:128]},
                    "remove_custom_fields": [],
                },
            },
        ):
            a = self._p("POST", "/api/documents/bulk_edit/", nutzlast)
            if a.status not in (200, 201):
                raise RuntimeError(
                    f"Paperless: Dokument {dokument_id} nicht markierbar (HTTP {a.status})."
                )

    def original(self, dokument_id: int) -> bytes:
        a = self.http.anfrage(
            "GET",
            f"{self.paperless_url.rstrip('/')}/api/documents/{dokument_id}/download/?original=true",
            kopf={"Authorization": f"Token {self.paperless_token}"},
        )
        if a.status != 200 or not a.roh:
            raise RuntimeError(f"Paperless: Original {dokument_id} nicht ladbar (HTTP {a.status}).")
        return a.roh

    # -- fibuklar ----------------------------------------------------------
    def einliefern(self, dokument: dict, inhalt: bytes) -> Antwort:
        gmail = self.tag_id_falls_vorhanden(TAG_GMAIL)
        quelle = "GMAIL" if gmail is not None and gmail in (dokument.get("tags") or []) else "SCAN"
        felder = {
            "quelle": quelle,
            "quelle_ref": f"paperless:{dokument['id']}",
            "paperless_id": str(dokument["id"]),
            "datei_hash": hashlib.sha256(inhalt).hexdigest(),
        }
        if dokument.get("added"):
            felder["empfangen_am"] = dokument["added"]
        rumpf, art = _multipart(felder, inhalt, dateiname(dokument))
        return self.http.anfrage(
            "POST",
            self.fibuklar_url.rstrip("/") + "/api/agent/belege",
            kopf={"Authorization": f"Bearer {self.agent_token}", "Content-Type": art},
            rumpf=rumpf,
        )

    def tag_id_falls_vorhanden(self, name: str) -> int | None:
        if name in self._tags:
            return self._tags[name]
        a = self._p("GET", "/api/tags/?name__iexact=" + urllib.parse.quote(name))
        if a.status != 200 or not isinstance(a.daten, dict):
            raise RuntimeError(f"Paperless: Tags nicht lesbar (HTTP {a.status}).")
        treffer = a.daten.get("results") or []
        if treffer:
            self._tags[name] = int(treffer[0]["id"])
            return self._tags[name]
        return None

    # -- eine Runde --------------------------------------------------------
    def runde(self) -> dict[str, int]:
        zaehler = {"neu": 0, "vorhanden": 0, "konflikt": 0, "abgelehnt": 0, "fehler": 0}
        for dokument in self.offene_dokumente():
            did = int(dokument["id"])
            try:
                antwort = self.einliefern(dokument, self.original(did))
            except (RuntimeError, OSError, urllib.error.URLError) as e:
                zaehler["fehler"] += 1
                _protokoll(f"Paperless {did}: nicht übergeben, nächste Runde erneut ({e}).")
                continue
            daten = antwort.daten if isinstance(antwort.daten, dict) else {}
            if antwort.status == 401:
                raise SystemExit(
                    "fibuklar lehnt den Agent-Zugang ab (401): abgelaufen oder widerrufen. "
                    "Neuen Zugang ausstellen (docs/AGENT_API.md)."
                )
            try:
                self._ergebnis_markieren(did, antwort.status, daten, zaehler)
            except RuntimeError as e:
                # Übergeben, aber nicht markiert: Die nächste Runde liefert
                # dieselbe Datei noch einmal, fibuklar antwortet 200.
                zaehler["fehler"] += 1
                _protokoll(f"Paperless {did}: {e}")
        return zaehler

    def _ergebnis_markieren(
        self, did: int, status: int, daten: dict, zaehler: dict[str, int]
    ) -> None:
        if status in (200, 201):
            self.markieren(did, TAG_UEBERGEBEN, str(daten.get("beleg_id") or "übergeben"))
            art = "neu" if status == 201 else "vorhanden"
            zaehler[art] += 1
            zusatz = " (in fibuklar aussortiert)" if daten.get("verworfen") else ""
            _protokoll(f"Paperless {did} → Beleg {daten.get('beleg_id')} ({art}){zusatz}.")
        elif status == 409:
            self.markieren(did, TAG_KONFLIKT, "konflikt")
            zaehler["konflikt"] += 1
            _protokoll(f"Paperless {did}: Konflikt, von Hand klären ({daten.get('detail')}).")
        elif status == 422:
            self.markieren(did, TAG_ABGELEHNT, "abgelehnt")
            zaehler["abgelehnt"] += 1
            _protokoll(f"Paperless {did}: von fibuklar abgelehnt ({daten.get('detail')}).")
        else:
            zaehler["fehler"] += 1
            _protokoll(f"Paperless {did}: fibuklar antwortet {status}, nächste Runde erneut.")


def aus_umgebung() -> Bruecke:
    return Bruecke(
        paperless_url=os.environ.get("PAPERLESS_URL", "http://host.docker.internal:8000"),
        paperless_token=_geheimnis(
            os.environ.get("PAPERLESS_TOKEN_DATEI", "/run/geheim/paperless-api-token")
        ),
        fibuklar_url=os.environ.get("FIBUKLAR_URL", "http://fibuklar-backend:8400"),
        agent_token=_geheimnis(
            os.environ.get("AGENT_TOKEN_DATEI", "/run/geheim/fibuklar-agent-token")
        ),
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--schleife", type=int, default=0, metavar="SEKUNDEN",
        help="immer wieder laufen, mit dieser Pause dazwischen (mindestens 30)",
    )
    args = parser.parse_args(argv)
    bruecke = aus_umgebung()
    while True:
        try:
            z = bruecke.runde()
            if any(z.values()):
                _protokoll("Runde: " + ", ".join(f"{k} {v}" for k, v in z.items() if v))
        except RuntimeError as e:
            _protokoll(f"Runde abgebrochen: {e}")
        if not args.schleife:
            return
        time.sleep(max(args.schleife, 30))


if __name__ == "__main__":
    sys.exit(main())

"""Ein Belegarchiv im Speicher — fuer Tests, die Belege ablegen.

Ersetzt `belege._minio`, damit Tests, die einen Eigenbeleg erzeugen, auch dort
laufen, wo kein MinIO erreichbar ist. Geprueft wird damit die Fachlogik, nicht
das Archiv; die Archiv-Anbindung selbst testen test_belege*.

Verwendung:

    from speicherarchiv import archiv  # noqa: F401 — Fixture
"""
from __future__ import annotations

import io

import pytest


class SpeicherArchiv:
    def __init__(self):
        self.objekte: dict[str, bytes] = {}

    def head_bucket(self, **_):
        return {}

    def create_bucket(self, **_):
        return {}

    def put_object(self, *, Key, Body, **_):
        self.objekte[Key] = Body if isinstance(Body, bytes) else Body.read()
        return {}

    def get_object(self, *, Key, **_):
        return {"Body": io.BytesIO(self.objekte[Key])}

    def delete_object(self, *, Key, **_):
        # Fuer `belege.endgueltig_loeschen` (Fehlupload, Migration 0029).
        self.objekte.pop(Key, None)
        return {}


@pytest.fixture()
def archiv(monkeypatch):
    from app.services import belege

    a = SpeicherArchiv()
    monkeypatch.setattr(belege, "_minio", lambda: a)
    monkeypatch.setattr(belege, "_bucket_geprueft", set())
    return a

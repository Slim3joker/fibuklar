"""Der Direkteinstieg fuer die Entwicklung — und dass es ihn in Produktion nicht gibt.

Die Anmeldung hat zwei Schritte und verlangt einen Einmalcode. Beim
Ausprobieren steht das im Weg, und wer sich deshalb eine eigene Abkuerzung
baut, baut sie nicht zurueck. Also gibt es eine — aber eine, die nicht
mitreisen kann.

Diese Datei prueft fast nur die Riegel. Dass der Knopf funktioniert, ist der
kleinere Teil; der groessere ist, dass er in einem Produktionsbetrieb nicht
existiert. Ein Schalter, der Sicherheit abschaltet, ist genau so lange
harmlos, wie das nachweisbar bleibt.

Geprueft werden alle vier Riegel aus `api/entwicklung.py`:

1. Der Router wird in Produktion nicht eingehaengt — 404, nicht 403.
2. Der Start bricht ab, wenn die Variable in Produktion gesetzt ist.
3. `auth.direkt_anmelden` weist in Produktion ab, auch direkt aufgerufen.
4. Ohne gesetzte Variable gibt es nichts.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.core.config import Einstellungen  # noqa: E402
from app.services import auth  # noqa: E402


class _Einstellungen:
    """Ersatz fuer `einstellungen()`, nicht fuer ihren Rueckgabewert —
    `einstellungen()` ist `lru_cache`d, und ein hineingeschriebener Wert
    bliebe fuer den Rest des Laufs stehen."""

    def __init__(self, *, umgebung="entwicklung", direkt=""):
        self.umgebung = umgebung
        self.entwicklung_direktanmeldung = direkt
        self.feld_encryption_key = os.environ["FELD_ENCRYPTION_KEY"]
        self.feld_encryption_key_alt = ""
        self.feld_schluessel = [self.feld_encryption_key]
        self.session_absolut_stunden = 12
        self.session_idle_minuten = 30

    @property
    def ist_produktion(self) -> bool:
        return self.umgebung.lower() in {"produktion", "production", "prod"}

    @property
    def ist_demo(self) -> bool:
        return self.umgebung.lower() == "demo"

    def __call__(self):
        return self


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


@pytest.fixture()
def benutzer(db):
    email = f"direkt-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    db.commit()
    return benutzer_id, email


# ---------------------------------------------------------------------------
# Riegel 2 — der Start
# ---------------------------------------------------------------------------
def test_produktion_startet_nicht_mit_gesetztem_direkteinstieg():
    """Der wichtigste Test der Datei. Eine Umgebung, die produktiv ist und
    trotzdem eine Hintertuer traegt, darf nicht anlaufen — nicht warnen,
    nicht ueberlesen."""
    e = Einstellungen(
        DATABASE_URL="postgresql+psycopg://x/y",
        FELD_ENCRYPTION_KEY="k",
        SESSION_SECRET="s",
        UMGEBUNG="produktion",
        ENTWICKLUNG_DIREKTANMELDUNG="wer@auch.immer",
    )
    with pytest.raises(RuntimeError, match="ENTWICKLUNG_DIREKTANMELDUNG"):
        e.geheimnisse_pruefen()


def test_entwicklung_startet_damit():
    """Die Gegenprobe — sonst waere der Test darueber auch dann gruen, wenn
    `geheimnisse_pruefen` grundsaetzlich wirft."""
    e = Einstellungen(
        DATABASE_URL="postgresql+psycopg://x/y",
        FELD_ENCRYPTION_KEY="k",
        SESSION_SECRET="s",
        UMGEBUNG="entwicklung",
        ENTWICKLUNG_DIREKTANMELDUNG="wer@auch.immer",
    )
    e.geheimnisse_pruefen()  # wirft nicht


@pytest.mark.parametrize("umgebung", ["produktion", "production", "prod", "PRODUKTION"])
def test_jede_schreibweise_von_produktion_greift(umgebung):
    """`ist_produktion` kennt vier Schreibweisen. Wuerde eine davon
    durchrutschen, waere der Riegel in genau der Installation offen, die ihn
    am noetigsten hat."""
    e = Einstellungen(
        DATABASE_URL="postgresql+psycopg://x/y",
        FELD_ENCRYPTION_KEY="k",
        SESSION_SECRET="s",
        UMGEBUNG=umgebung,
        ENTWICKLUNG_DIREKTANMELDUNG="wer@auch.immer",
    )
    with pytest.raises(RuntimeError, match="ENTWICKLUNG_DIREKTANMELDUNG"):
        e.geheimnisse_pruefen()


# ---------------------------------------------------------------------------
# Riegel 3 — der Dienst
# ---------------------------------------------------------------------------
def test_der_dienst_weist_in_produktion_ab(db, benutzer, monkeypatch):
    """Auch direkt aufgerufen, am Router vorbei. Die Pruefung im Dienst ist
    die, die noch greift, wenn jemand den Router anders einhaengt."""
    _, email = benutzer
    monkeypatch.setattr(auth, "einstellungen", _Einstellungen(umgebung="produktion"))
    with pytest.raises(auth.AnmeldeFehler):
        auth.direkt_anmelden(db, email, None, None)


def test_der_dienst_legt_in_der_entwicklung_eine_sitzung_an(db, benutzer, monkeypatch):
    benutzer_id, email = benutzer
    monkeypatch.setattr(auth, "einstellungen", _Einstellungen())
    token = auth.direkt_anmelden(db, email, "127.0.0.1", "Test")
    db.commit()

    # Ueber dieselbe Aufloesung wie jede andere Sitzung — eine Sonderbehandlung
    # waere die zweite Kopie, die auseinanderlaeuft.
    angemeldet = auth.sitzung_aufloesen(db, token)
    assert angemeldet is not None
    assert angemeldet.id == benutzer_id


def test_unbekannte_adresse_gibt_keine_sitzung(db, monkeypatch):
    monkeypatch.setattr(auth, "einstellungen", _Einstellungen())
    with pytest.raises(auth.AnmeldeFehler):
        auth.direkt_anmelden(db, "gibtesnicht@example.de", None, None)


def test_der_direkteinstieg_ist_im_protokoll_erkennbar(db, benutzer, monkeypatch):
    """Sonst sieht diese Sitzung spaeter aus wie eine regulaere — und die
    Frage „ist hier jemand ohne zweiten Faktor hereingekommen?" waere nicht
    mehr zu beantworten."""
    benutzer_id, email = benutzer
    monkeypatch.setattr(auth, "einstellungen", _Einstellungen())
    auth.direkt_anmelden(db, email, "127.0.0.1", "Test")
    db.commit()

    eintraege = db.execute(
        text(
            "SELECT aktion FROM audit_log WHERE objekt_id = :b"
            " ORDER BY zeitstempel"
        ),
        {"b": benutzer_id},
    ).scalars().all()
    assert "LOGIN_DIREKT_ENTWICKLUNG" in eintraege


# ---------------------------------------------------------------------------
# Riegel 1 und 4 — der Router
# ---------------------------------------------------------------------------
def test_der_router_haengt_in_produktion_nicht_im_bauplan():
    """Geprueft wird die Bedingung in `main.py`, nicht ein laufender Server:
    Der Router wird beim Import eingehaengt, und in einem Testlauf steht die
    Umgebung nun einmal auf Entwicklung.

    Die Aussage ist trotzdem hart — `main.py` darf den Router nur unter
    `if not einstellungen().ist_produktion` einhaengen. Ein `include_router`
    ausserhalb dieser Bedingung waere der Fehler, den niemand bemerkt.
    """
    from pathlib import Path

    quelle = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(
        encoding="utf-8"
    )
    assert "entwicklung_api.router" in quelle, (
        "Der Entwicklungs-Router wird gar nicht mehr eingehaengt — dann ist "
        "dieser Test wertlos geworden."
    )
    vor_dem_einhaengen = quelle.split("entwicklung_api.router")[0]
    assert "if not einstellungen().ist_produktion:" in vor_dem_einhaengen, (
        "Der Entwicklungs-Router wird eingehaengt, ohne dass davor auf eine "
        "nicht-produktive Umgebung geprueft wird."
    )


def test_ohne_eingestellte_adresse_gibt_es_nichts(monkeypatch):
    """Riegel 4: Der Router allein reicht nicht. Ohne Adresse antwortet er mit
    404 — und die Anmeldeseite blendet den Knopf genau daran aus."""
    from fastapi import HTTPException

    from app.api import entwicklung

    monkeypatch.setattr(entwicklung, "einstellungen", _Einstellungen(direkt="  "))
    with pytest.raises(HTTPException) as fehler:
        entwicklung.anmeldung_moeglich()
    assert fehler.value.status_code == 404


def test_mit_eingestellter_adresse_nennt_er_sie(monkeypatch):
    """Die Adresse steht auf dem Knopf. Bei mehreren Konten in derselben
    Datenbank ist das der Unterschied zwischen „angemeldet" und „als wer?"."""
    from app.api import entwicklung

    monkeypatch.setattr(
        entwicklung, "einstellungen", _Einstellungen(direkt="wer@auch.immer")
    )
    assert entwicklung.anmeldung_moeglich() == {
        "verfuegbar": True,
        "email": "wer@auch.immer",
        "demo": False,  # nur UMGEBUNG=demo meldet sich der Oberflaeche als Demo
    }


def test_in_der_demo_sagt_er_es_der_oberflaeche(monkeypatch):
    from app.api import entwicklung

    monkeypatch.setattr(
        entwicklung,
        "einstellungen",
        _Einstellungen(umgebung="demo", direkt="demo-oeffentlich@example.de"),
    )
    assert entwicklung.anmeldung_moeglich()["demo"] is True

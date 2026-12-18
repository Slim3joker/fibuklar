"""Der Agent-Zugang selbst: Token, Rechte, Ablauf, Widerruf (Migration 0041).

Gesichert wird, was ein Datenbankleck oder ein Fehlgriff anrichten koennte:
In der Datenbank steht nur der Hash. Ein widerrufener oder abgelaufener
Zugang kommt nicht mehr herein — mit derselben Antwort wie ein falsches
Token. Rechte ausserhalb der Liste lehnt schon die Datenbank ab. Und ein
Zugang laesst sich nicht loeschen und nach dem Widerruf nicht wiederbeleben.
"""
from __future__ import annotations

import hashlib
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.main import app  # noqa: E402
from app.services import agent_zugang as dienst  # noqa: E402
from app.services import buchen as buch_dienst  # noqa: E402
from app.wartung import agent_zugang as wartung  # noqa: E402

BEIDE = ["BELEG_ANLEGEN", "VORSCHLAG_SCHREIBEN"]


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
    """Ein Benutzer MIT Mandant. Gibt (email, benutzer_id, mandant_id)."""
    email = f"agent-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch_dienst.mandant_anlegen(db, benutzer_id, "Agent-Test", None, 2026)
    db.commit()
    return email, benutzer_id, mandant_id


def _anlegen(db, email, rechte=BEIDE, tage=90):
    zugang_id, roh = dienst.anlegen(
        db, benutzer_email=email, bezeichnung="Beleg-Bot", rechte=rechte, tage=tage
    )
    db.commit()
    return zugang_id, roh


def _suche(roh: str):
    """Eine harmlose Agent-Anfrage. Ohne gueltiges Token 401, mit 404
    (es gibt den Hash nicht) — der Unterschied ist hier die Aussage."""
    with TestClient(app) as c:
        return c.get(
            "/api/agent/belege",
            params={"datei_hash": "0" * 64},
            headers={"Authorization": f"Bearer {roh}"},
        )


# ---------------------------------------------------------------------------
# Was gespeichert wird
# ---------------------------------------------------------------------------
def test_in_der_datenbank_steht_nur_der_hash(db, benutzer):
    email, _, _ = benutzer
    zugang_id, roh = _anlegen(db, email)

    assert roh.startswith("fka_") and len(roh) > 40
    zeile = db.execute(
        text("SELECT token_hash, row_to_json(z)::text AS alles FROM agent_zugang z WHERE id = :i"),
        {"i": zugang_id},
    ).one()
    assert zeile.token_hash == hashlib.sha256(roh.encode()).hexdigest()
    assert roh not in zeile.alles
    # Auch das Protokoll kennt weder Token noch Hash.
    protokoll = db.execute(
        text("SELECT payload::text FROM audit_log WHERE objekt_id = :i"), {"i": zugang_id}
    ).scalars().all()
    assert protokoll and all(roh not in p and zeile.token_hash not in p for p in protokoll)


def test_zwei_zugaenge_haben_verschiedene_tokens(db, benutzer):
    email, _, _ = benutzer
    _, a = _anlegen(db, email)
    _, b = _anlegen(db, email)
    assert a != b


def test_der_mandant_kommt_vom_benutzer(db, benutzer):
    email, benutzer_id, mandant_id = benutzer
    _, roh = _anlegen(db, email)
    zugang = dienst.aufloesen(db, roh)
    assert zugang is not None
    assert zugang.mandant_id == mandant_id
    assert zugang.angelegt_von == benutzer_id
    assert zugang.rechte == tuple(BEIDE)


def test_benutzung_wird_vermerkt(db, benutzer):
    email, _, _ = benutzer
    zugang_id, roh = _anlegen(db, email)
    assert dienst.aufloesen(db, roh) is not None
    # In eigener Transaktion geschrieben — also schon jetzt sichtbar.
    db.rollback()
    assert db.execute(
        text("SELECT zuletzt_benutzt_am IS NOT NULL FROM agent_zugang WHERE id = :i"),
        {"i": zugang_id},
    ).scalar()


# ---------------------------------------------------------------------------
# Wer nicht hereinkommt
# ---------------------------------------------------------------------------
def test_gueltiges_token_kommt_herein(db, benutzer):
    email, _, _ = benutzer
    _, roh = _anlegen(db, email)
    assert _suche(roh).status_code == 404  # angemeldet, nur nichts gefunden


def test_widerrufenes_token_bekommt_401(db, benutzer):
    email, _, _ = benutzer
    zugang_id, roh = _anlegen(db, email)
    dienst.widerrufen(db, zugang_id, "Token verloren")
    db.commit()

    assert dienst.aufloesen(db, roh) is None
    antwort = _suche(roh)
    assert antwort.status_code == 401
    assert antwort.headers["www-authenticate"] == "Bearer"


def test_abgelaufenes_token_bekommt_401(db, benutzer):
    _, benutzer_id, mandant_id = benutzer
    roh, token_hash = sec.agenttoken_erzeugen()
    db.execute(
        text(
            "INSERT INTO agent_zugang (mandant_id, angelegt_von, bezeichnung, token_hash,"
            " rechte, erstellt_am, laeuft_ab_am)"
            " VALUES (:m, :b, 'Alt', :h, ARRAY['BELEG_ANLEGEN'],"
            " now() - interval '91 days', now() - interval '1 day')"
        ),
        {"m": mandant_id, "b": benutzer_id, "h": token_hash},
    )
    db.commit()

    assert dienst.aufloesen(db, roh) is None
    assert _suche(roh).status_code == 401


def test_gesperrter_aussteller_sperrt_seinen_bot(db, benutzer):
    email, benutzer_id, _ = benutzer
    _, roh = _anlegen(db, email)
    db.execute(text("UPDATE benutzer SET aktiv = false WHERE id = :b"), {"b": benutzer_id})
    db.commit()
    assert dienst.aufloesen(db, roh) is None


def test_jede_abweisung_sieht_gleich_aus(db, benutzer):
    """Fehlt, falsch, fremdes Schema, widerrufen — von aussen nicht zu
    unterscheiden (wie bei der Anmeldung, LECKS-01/-02)."""
    email, _, _ = benutzer
    zugang_id, widerrufen = _anlegen(db, email)
    dienst.widerrufen(db, zugang_id, "Test")
    db.commit()

    with TestClient(app) as c:
        antworten = [
            c.get("/api/agent/belege", params={"datei_hash": "0" * 64}),
            c.get(
                "/api/agent/belege",
                params={"datei_hash": "0" * 64},
                headers={"Authorization": "Bearer fka_gibtesnicht"},
            ),
            c.get(
                "/api/agent/belege",
                params={"datei_hash": "0" * 64},
                headers={"Authorization": "Basic YWJjOmRlZg=="},
            ),
            c.get(
                "/api/agent/belege",
                params={"datei_hash": "0" * 64},
                headers={"Authorization": f"Bearer {widerrufen}"},
            ),
        ]
    assert {a.status_code for a in antworten} == {401}
    assert len({a.json()["detail"] for a in antworten}) == 1
    assert all(a.headers.get("www-authenticate") == "Bearer" for a in antworten)


# ---------------------------------------------------------------------------
# Rechte
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "rechte", [["FREIGEBEN"], [], ["BELEG_ANLEGEN", "LOESCHEN"], ["BUCHEN", "ABSCHLUSS"]]
)
def test_die_datenbank_kennt_nur_die_liste(db, benutzer, rechte):
    _, benutzer_id, mandant_id = benutzer
    _, token_hash = sec.agenttoken_erzeugen()
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO agent_zugang (mandant_id, angelegt_von, bezeichnung,"
                " token_hash, rechte, laeuft_ab_am)"
                " VALUES (:m, :b, 'x', :h, CAST(:r AS text[]), now() + interval '1 day')"
            ),
            {"m": mandant_id, "b": benutzer_id, "h": token_hash, "r": rechte},
        )
    db.rollback()


def test_der_dienst_lehnt_unbekannte_rechte_vor_der_datenbank_ab(db, benutzer):
    email, _, _ = benutzer
    with pytest.raises(dienst.AgentZugangFehler, match="FREIGEBEN"):
        dienst.anlegen(db, benutzer_email=email, bezeichnung="x", rechte=["FREIGEBEN"])


def test_lesen_buchen_stornieren_gibt_es_seit_0044(db, benutzer):
    """AGENT-02: Die drei Rechte nimmt die Datenbank an — aber nur, wenn
    jemand sie beim Ausstellen ausdruecklich nennt."""
    email, _, _ = benutzer
    zugang_id, roh = dienst.anlegen(
        db, benutzer_email=email, bezeichnung="Buchhaltungs-Agent",
        rechte=["LESEN", "BUCHEN", "STORNIEREN"],
    )
    db.commit()
    assert dienst.aufloesen(db, roh).rechte == ("LESEN", "BUCHEN", "STORNIEREN")


def test_benutzer_ohne_mandant_bekommt_keinen_zugang(db):
    email = f"ohne-mandant-{sec.secrets.token_hex(6)}@example.de"
    db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x')"), {"e": email}
    )
    db.commit()
    with pytest.raises(dienst.AgentZugangFehler, match="Mandanten"):
        dienst.anlegen(db, benutzer_email=email, bezeichnung="Bot", rechte=BEIDE)


def test_unbekannter_benutzer_bekommt_keinen_zugang(db):
    with pytest.raises(dienst.AgentZugangFehler):
        dienst.anlegen(
            db, benutzer_email="niemand@example.invalid", bezeichnung="Bot", rechte=BEIDE
        )


@pytest.mark.parametrize("tage", [0, 366])
def test_laufzeit_hat_grenzen(db, benutzer, tage):
    email, _, _ = benutzer
    with pytest.raises(dienst.AgentZugangFehler, match="Laufzeit"):
        dienst.anlegen(db, benutzer_email=email, bezeichnung="Bot", rechte=BEIDE, tage=tage)


# ---------------------------------------------------------------------------
# Widerrufen statt loeschen
# ---------------------------------------------------------------------------
def test_ein_zugang_laesst_sich_nicht_loeschen(db, benutzer):
    email, _, _ = benutzer
    zugang_id, _ = _anlegen(db, email)
    with pytest.raises(IntegrityError, match="widerrufen, nicht geloescht"):
        db.execute(text("DELETE FROM agent_zugang WHERE id = :i"), {"i": zugang_id})
    db.rollback()


@pytest.mark.parametrize(
    "aenderung",
    [
        "token_hash = repeat('a', 64)",
        "rechte = ARRAY['BELEG_ANLEGEN']",
        "laeuft_ab_am = laeuft_ab_am + interval '1 year'",
    ],
)
def test_nur_benutzung_und_widerruf_aendern_sich(db, benutzer, aenderung):
    email, _, _ = benutzer
    zugang_id, _ = _anlegen(db, email)
    with pytest.raises(IntegrityError, match="nur die letzte Benutzung"):
        db.execute(
            text(f"UPDATE agent_zugang SET {aenderung} WHERE id = :i"), {"i": zugang_id}
        )
    db.rollback()


def test_ein_widerruf_ist_endgueltig(db, benutzer):
    email, _, _ = benutzer
    zugang_id, _ = _anlegen(db, email)
    dienst.widerrufen(db, zugang_id, "Bot abgeschaltet")
    db.commit()

    with pytest.raises(IntegrityError, match="bleibt es"):
        db.execute(
            text("UPDATE agent_zugang SET widerrufen_am = NULL, widerrufen_grund = NULL"
                 " WHERE id = :i"),
            {"i": zugang_id},
        )
    db.rollback()
    with pytest.raises(dienst.AgentZugangFehler, match="schon widerrufen"):
        dienst.widerrufen(db, zugang_id, "noch einmal")


def test_widerruf_braucht_einen_grund(db, benutzer):
    email, _, _ = benutzer
    zugang_id, _ = _anlegen(db, email)
    with pytest.raises(dienst.AgentZugangFehler, match="Grund"):
        dienst.widerrufen(db, zugang_id, "  ")
    # Auch die Datenbank verlangt ihn.
    with pytest.raises(IntegrityError):
        db.execute(
            text("UPDATE agent_zugang SET widerrufen_am = now() WHERE id = :i"),
            {"i": zugang_id},
        )
    db.rollback()


def test_der_schutz_steht_auf_always(db):
    """Fallstrick aus S0.3: ENABLE statt ENABLE ALWAYS waere per
    session_replication_role umgehbar."""
    stand = db.execute(
        text(
            "SELECT t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
            " WHERE c.relname = 'agent_zugang' AND t.tgname = 'trg_agent_zugang_schuetzen'"
        )
    ).scalar()
    assert stand == "A"


# ---------------------------------------------------------------------------
# Wartungsbefehl
# ---------------------------------------------------------------------------
@pytest.fixture()
def eigentuemer_url(monkeypatch):
    """Der Wartungsbefehl verbindet ueber DATABASE_URL_EIGENTUEMER. In der
    lokalen .env zeigt die auf die ENTWICKLUNGSdatenbank — hier muss sie auf
    die Testdatenbank zeigen, sonst schriebe der Test dorthin."""
    url = sqlalchemy_url()
    assert url.rstrip("/").endswith("_test")
    monkeypatch.setenv("DATABASE_URL_EIGENTUEMER", url)
    monkeypatch.setenv("DATABASE_URL", url)
    return url


def test_wartung_gibt_das_token_genau_einmal_auf_stdout(db, benutzer, eigentuemer_url, capsys):
    email, _, mandant_id = benutzer
    wartung.main(
        ["anlegen", "--benutzer", email, "--bezeichnung", "Beleg-Bot",
         "--rechte", "BELEG_ANLEGEN,VORSCHLAG_SCHREIBEN", "--tage", "90"]
    )
    ausgabe = capsys.readouterr()
    zeilen = ausgabe.out.splitlines()
    assert len(zeilen) == 1 and zeilen[0].startswith("fka_")
    roh = zeilen[0]
    assert roh not in ausgabe.err
    assert str(mandant_id) in ausgabe.err

    db.rollback()
    zugang = dienst.aufloesen(db, roh)
    assert zugang is not None and zugang.mandant_id == mandant_id

    wartung.main(["liste"])
    liste = capsys.readouterr().out
    assert str(zugang.id) in liste
    assert roh not in liste
    assert hashlib.sha256(roh.encode()).hexdigest() not in liste

    wartung.main(["widerrufen", "--id", str(zugang.id), "--grund", "Test"])
    capsys.readouterr()
    assert dienst.aufloesen(db, roh) is None


def test_wartung_bricht_mit_klarer_meldung_ab(benutzer, eigentuemer_url, capsys):
    email, _, _ = benutzer
    with pytest.raises(SystemExit) as ende:
        wartung.main(
            ["anlegen", "--benutzer", email, "--bezeichnung", "Bot", "--rechte", "FREIGEBEN"]
        )
    assert ende.value.code == 1
    ausgabe = capsys.readouterr()
    assert ausgabe.out == ""
    assert "Unbekanntes Recht" in ausgabe.err

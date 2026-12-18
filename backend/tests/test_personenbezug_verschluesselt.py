"""Personenbezogene Daten Dritter liegen verschluesselt (Migration 0026).

Diese Tests fragen bewusst die **Bytes in der Datenbank** ab und nicht die
Absicht im Quelltext. Ein Test, der `bewirtung_buchen` aufruft und hinterher
ueber `bewirtungen()` denselben Namen zurueckbekommt, ist gruen — auch wenn
zwischendurch nichts verschluesselt wurde. Er prueft die Schleife, nicht die
Massnahme.

Was hier geprueft wird, ist deshalb dreierlei:

1. Der Klartext steht **nicht** in der Spalte. Gesucht wird in den rohen
   Bytes, in der Kodierung, in der der Name gespeichert waere.
2. Der Weg durch den Dienst gibt ihn trotzdem zurueck — sonst waere die
   Aufzeichnungspflicht des § 4 Abs. 7 EStG verletzt statt erfuellt.
3. Die alten Klartextspalten sind **weg**, nicht bloss unbenutzt. Eine
   verwaiste Spalte mit Altdaten waere genau der Zustand, den diese Migration
   beseitigen soll.

Die Kumulierung ueber verschiedene Schreibweisen desselben Empfaengers — der
Beweis, dass der Blindindex die Freigrenze traegt — steht dort, wo sie
fachlich hingehoert: `test_abzug.test_zweites_geschenk_reisst_die_grenze_und_
nennt_das_erste` bucht an „Müller GmbH" und dann an „  müller   gmbh ". Faellt
der Blindindex aus, wird dieser Test rot.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.ki import vorschlaege  # noqa: E402
from app.services import abzug  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import mandant as mandant_dienst  # noqa: E402

TAG = date(2026, 3, 15)

# Namen, die in keiner Spalte auftauchen duerfen. Bewusst ungewoehnlich, damit
# ein Treffer nicht zufaellig aus einer anderen Zeile stammen kann.
TEILNEHMER = "Zsófia Brennecke-Oyelaran (Nordwind Handels GmbH)"
ANLASS = "Abstimmung Rahmenvertrag Zsófia Brennecke-Oyelaran"
EMPFAENGER = "Brennecke-Oyelaran Vertriebs KG"
EINGABE = "Ich war gestern mit Zsófia Brennecke-Oyelaran essen, 119 Euro"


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
def regel(db):
    email = f"krypto-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Krypto-Test", None, 2026)
    mandant_dienst.setzen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        kleinunternehmer=False,
        ust_verfahren="IST",
        gueltig_ab=date(2026, 1, 1),
        grund="Testaufbau",
        ip=None,
    )
    db.commit()
    return benutzer_id, mandant_id


def _roh(db, spalte: str, tabelle: str, id_: str) -> bytes | None:
    """Die Bytes, wie sie in der Spalte stehen — ohne jede Umdeutung."""
    wert = db.execute(
        text(f"SELECT {spalte} FROM {tabelle} WHERE id = :id"), {"id": id_}
    ).scalar()
    return None if wert is None else bytes(wert)


def _steckt_drin(klartext: str, roh: bytes | None) -> bool:
    """Taucht der Name in den gespeicherten Bytes auf?

    Geprueft werden UTF-8 und Latin-1: Ein Treffer soll auch dann auffallen,
    wenn der Klartext ueber eine andere Kodierung in die Spalte gekommen waere.
    """
    if roh is None:
        return False
    for kodierung in ("utf-8", "latin-1"):
        try:
            if klartext.encode(kodierung) in roh:
                return True
        except UnicodeEncodeError:
            continue
    return False


# ---------------------------------------------------------------------------
# Der Blindindex
# ---------------------------------------------------------------------------
def test_blindindex_ist_deterministisch():
    """Ohne diese Eigenschaft traegt er die Freigrenze nicht."""
    a = sec.feld_blindindex("müller gmbh", "geschenk.empfaenger")
    b = sec.feld_blindindex("müller gmbh", "geschenk.empfaenger")
    assert a == b and a is not None


def test_blindindex_trennt_nach_zweck():
    """Zwei Blindindizes ueber verschiedene Felder duerfen sich nicht
    gegenseitig verraten: gleicher Wert, verschiedener Zweck, anderer Index."""
    a = sec.feld_blindindex("müller gmbh", "geschenk.empfaenger")
    b = sec.feld_blindindex("müller gmbh", "irgendwas.anderes")
    assert a != b


def test_blindindex_gibt_den_namen_nicht_preis():
    index = sec.feld_blindindex("müller gmbh", "geschenk.empfaenger")
    assert not _steckt_drin("müller gmbh", index)
    assert len(index) == 32  # HMAC-SHA256


def test_blindindex_ohne_wert_ist_none():
    assert sec.feld_blindindex(None, "geschenk.empfaenger") is None
    assert sec.feld_blindindex("", "geschenk.empfaenger") is None


def test_blindindex_ohne_schluessel_bricht_ab(monkeypatch):
    """Still einen unverschluesselten Index zu bilden waere schlimmer als ein
    Fehler: Er saehe richtig aus und waere per Woerterbuch aufzudecken."""
    # Ersetzt wird der Zugriff, nicht der Wert: `einstellungen()` ist
    # lru_cached, und eine dort hineingeschriebene Luecke bliebe fuer den
    # Rest des Testlaufs stehen.
    class OhneSchluessel:
        feld_encryption_key = ""

    monkeypatch.setattr(sec, "einstellungen", OhneSchluessel)
    with pytest.raises(RuntimeError, match="FELD_ENCRYPTION_KEY"):
        sec.feld_blindindex("müller gmbh", "geschenk.empfaenger")


# ---------------------------------------------------------------------------
# Bewirtung: Teilnehmer und Anlass
# ---------------------------------------------------------------------------
def test_bewirtungsnachweis_liegt_verschluesselt_und_bleibt_lesbar(db, regel):
    benutzer_id, mandant_id = regel
    e = abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("119.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
        zahlungsweg="1200",
        nachweis=abzug.Nachweis(ort="Ratskeller Musterstadt", teilnehmer=TEILNEHMER,
                                anlass=ANLASS),
    )
    db.commit()
    bewirtung_id = db.execute(
        text("SELECT id FROM bewirtung WHERE buchung_id = :b"),
        {"b": e["buchung_id"]},
    ).scalar_one()

    # 1. In der Datenbank steht kein Name.
    assert not _steckt_drin(
        TEILNEHMER, _roh(db, "teilnehmer_enc", "bewirtung", bewirtung_id)
    )
    assert not _steckt_drin(ANLASS, _roh(db, "anlass_enc", "bewirtung", bewirtung_id))

    # 2. Der Dienst gibt ihn trotzdem heraus — § 4 Abs. 7 EStG verlangt die
    #    Aufzeichnung, nicht ihre Unlesbarkeit.
    (b,) = [x for x in abzug.bewirtungen(db, mandant_id, 2026)
            if x["buchung_id"] == str(e["buchung_id"])]
    assert b["teilnehmer"] == TEILNEHMER
    assert b["anlass"] == ANLASS
    # Der Ort bleibt bewusst Klartext: kein Personenbezug.
    assert b["ort"] == "Ratskeller Musterstadt"


def test_der_ort_bleibt_im_klartext(db, regel):
    """Die Grenze der Massnahme ist selbst eine Aussage und wird festgehalten:
    Wer `ort` spaeter mitverschluesselt, soll das bewusst tun."""
    benutzer_id, mandant_id = regel
    e = abzug.bewirtung_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        brutto=Decimal("119.00"), datum=TAG, anlass_art="GESCHAEFTLICH",
        zahlungsweg="1200",
        nachweis=abzug.Nachweis(ort="Ratskeller Musterstadt", teilnehmer=TEILNEHMER,
                                anlass=ANLASS),
    )
    db.commit()
    ort = db.execute(
        text("SELECT ort FROM bewirtung WHERE buchung_id = :b"),
        {"b": e["buchung_id"]},
    ).scalar_one()
    assert ort == "Ratskeller Musterstadt"


# ---------------------------------------------------------------------------
# Geschenke: Empfaenger
# ---------------------------------------------------------------------------
def test_geschenkempfaenger_liegt_verschluesselt_und_bleibt_lesbar(db, regel):
    benutzer_id, mandant_id = regel
    e = abzug.geschenk_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        empfaenger=EMPFAENGER, brutto=Decimal("47.60"), datum=TAG,
        zahlungsweg="1200",
    )
    db.commit()
    geschenk_id = db.execute(
        text("SELECT id FROM geschenk WHERE buchung_id = :b"),
        {"b": e["buchung_id"]},
    ).scalar_one()

    assert not _steckt_drin(
        EMPFAENGER, _roh(db, "empfaenger_enc", "geschenk", geschenk_id)
    )
    # Auch der Index darf den Namen nicht tragen — weder roh noch normiert.
    hmac_roh = _roh(db, "empfaenger_hmac", "geschenk", geschenk_id)
    assert not _steckt_drin(EMPFAENGER, hmac_roh)
    assert not _steckt_drin(EMPFAENGER.casefold(), hmac_roh)
    assert hmac_roh == abzug.empfaenger_index(EMPFAENGER)

    assert [g["empfaenger"] for g in abzug.geschenke(db, mandant_id, 2026)] == [
        EMPFAENGER
    ]
    (u,) = abzug.geschenke_uebersicht(db, mandant_id, 2026)["empfaenger"]
    assert u["empfaenger"] == EMPFAENGER and u["anzahl"] == 1


def test_uebersicht_nennt_die_zuerst_erfasste_schreibweise(db, regel):
    """Frueher war es die alphabetisch kleinste (`min(empfaenger)`); ueber
    Schluesseltexten ergibt ein Minimum keinen Sinn. Die Gruppe bleibt
    dieselbe — das ist der Teil, der zaehlt."""
    benutzer_id, mandant_id = regel
    for schreibweise, brutto in ((EMPFAENGER, "11.90"), (EMPFAENGER.upper(), "11.90")):
        abzug.geschenk_buchen(
            db, mandant_id=mandant_id, benutzer_id=benutzer_id,
            empfaenger=schreibweise, brutto=Decimal(brutto), datum=TAG,
            zahlungsweg="1200",
        )
        # Nach jedem Geschenk festschreiben: `created_at` ist der
        # Transaktionszeitpunkt. In einer gemeinsamen Transaktion traegen
        # beide denselben, und „zuerst erfasst" waere nicht entscheidbar.
        db.commit()
    (u,) = abzug.geschenke_uebersicht(db, mandant_id, 2026)["empfaenger"]
    assert u["anzahl"] == 2          # eine Gruppe, nicht zwei
    assert u["empfaenger"] == EMPFAENGER


# ---------------------------------------------------------------------------
# KI-Vorschlag: der Satz des Nutzers
# ---------------------------------------------------------------------------
def test_ki_eingabetext_liegt_verschluesselt_und_bleibt_lesbar(db, regel):
    _, mandant_id = regel
    vid = vorschlaege.anlegen(
        db,
        mandant_id=mandant_id,
        datum=TAG,
        buchungstext="Bewirtung Kundengespräch",
        zeilen=[{"konto": "4650", "soll_haben": "S", "betrag": "83.30"}],
        vorschau={},
        vorbehalte=[],
        warnungen=[],
        ausgeglichen=False,
        eingabe_text=EINGABE,
    )
    db.commit()
    assert not _steckt_drin(
        EINGABE, _roh(db, "eingabe_text_enc", "ki_vorschlag", vid)
    )
    (v,) = [x for x in vorschlaege.liste(db, mandant_id, "OFFEN") if x["id"] == str(vid)]
    assert v["eingabe_text"] == EINGABE


# ---------------------------------------------------------------------------
# Die Spalten selbst — gelesen aus dem Katalog, nicht aus einer Liste
# ---------------------------------------------------------------------------
# Migration 0025 hat gezeigt, wohin eine handgepflegte Erwartungsliste fuehrt:
# Sie stand auf dem Stand von 0013 und hat drei neue Tabellen nie angesehen.
# Deshalb fragen diese beiden Tests den Katalog.
VERSCHWUNDEN = [
    ("bewirtung", "teilnehmer"),
    ("bewirtung", "anlass"),
    ("geschenk", "empfaenger"),
    ("geschenk", "empfaenger_norm"),
    ("ki_vorschlag", "eingabe_text"),
]


@pytest.mark.parametrize("tabelle,spalte", VERSCHWUNDEN)
def test_die_klartextspalte_existiert_nicht_mehr(db, tabelle, spalte):
    """Nicht bloss unbenutzt — weg. Eine verwaiste Spalte mit Altdaten waere
    genau der Zustand, den Migration 0026 beseitigen soll."""
    da = db.execute(
        text(
            "SELECT 1 FROM information_schema.columns"
            " WHERE table_name = :t AND column_name = :s"
        ),
        {"t": tabelle, "s": spalte},
    ).scalar()
    assert da is None, f"{tabelle}.{spalte} steht noch im Schema"


def test_jede_enc_und_hmac_spalte_ist_bytea(db):
    """Ein `_enc` vom Typ TEXT waere ein Feld, das nach Verschluesselung
    aussieht und keine ist. Der Test kennt keine Liste — er nimmt, was der
    Katalog hergibt, und faengt damit auch die naechste neue Spalte."""
    falsch = db.execute(
        text(
            """
            SELECT table_name || '.' || column_name || ' ist ' || data_type
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND (column_name LIKE '%\\_enc' OR column_name LIKE '%\\_hmac')
               AND data_type <> 'bytea'
             ORDER BY table_name, column_name
            """
        )
    ).scalars().all()
    assert falsch == [], "Diese Spalten tragen keinen Ciphertext: " + ", ".join(falsch)

"""Tests der Hash-Verkettung.

ZWEI HÄLFTEN, UND DIE ERSTE IST DIE WICHTIGERE.

Die erste friert die Kanonisierung ein. Der Testvektor steht als **Literal**
in dieser Datei — nicht importiert, nicht erzeugt. Er ist der einzige Schutz
davor, dass jemand die Serialisierung „aufräumt": Bereits geschriebene
Buchungen sind unveränderbar, ein nachträglich korrigiertes Format machte sie
dauerhaft nicht mehr nachrechenbar, und der Prüfbericht meldete für immer eine
Manipulation, die nie stattgefunden hat.

Wer diesen Test rot sieht, hat NICHT den Test kaputt gemacht — er hat das
Format geändert. Dann braucht die Änderung eine neue Fassung (`FIBU-KETTE-2`)
neben der alten, keine neue Erwartung im Test.

Die zweite Hälfte prüft, dass Schreiber und Leser dasselbe tun: Eine Buchung
wird über den echten Dienst angelegt, aus der Datenbank ZURÜCKGELESEN, neu
serialisiert und mit dem gespeicherten Hash verglichen.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import kette as k  # noqa: E402
from app.services import storno as storno_dienst  # noqa: E402


# ---------------------------------------------------------------------------
# Der eingefrorene Testvektor
# ---------------------------------------------------------------------------
VEKTOR_MANDANT = "11111111-1111-4111-8111-111111111111"
VEKTOR_WJ = "22222222-2222-4222-8222-222222222222"
VEKTOR_STARTWERT = "08e521e1fe9823335353d3117a7f00e351e4ad4a824deb3fed2dee2cd4ef9072"
VEKTOR_HASH = "0c60e96c5798b01b948154454db1c46e29ce30d8eafd5b08416c79b47a7a3599"
VEKTOR_LAENGE = 529


def _vektor_kopf() -> dict:
    t = datetime(2026, 9, 10, 8, 15, 30, 123456, tzinfo=timezone.utc)
    return {
        "mandant_id": VEKTOR_MANDANT,
        "wj_id": VEKTOR_WJ,
        "beleg_nr": 97,
        "buchungsdatum": date(2026, 9, 10),
        "belegdatum": date(2026, 9, 1),
        "leistungsdatum": None,
        "ust_periode": "2026-09",
        "wirtschaftliche_zuordnung_wj_id": None,
        # Vier Fallen in einem Feld: ein Zeichen mit zwei Bytes, ein
        # Trennzeichen und ein vorgetäuschtes Feld "s4:9999".
        "buchungstext": "Bewirtung Café | s4:9999",
        "waehrung": "EUR",
        "betrag_waehrung": None,
        "umrechnungskurs": Decimal("1.0"),
        "kursdatum": None,
        "kursquelle": None,
        "beleg_id": None,
        "stornobuchung_von_id": None,
        "erfasst_am": t,
        "created_at": t,
        "created_by": "ff97f2a7-1111-4222-8333-444455556666",
        "hash_algo": "SHA-256/kette-1",
        "kette_seq": 1,
    }


def _pos(nr, konto, sh, betrag, schl=None, satz=None, stb=None):
    return {
        "position_nr": nr,
        "konto_nr": konto,
        "soll_haben": sh,
        "betrag": Decimal(betrag),
        "steuerschluessel": schl,
        "steuersatz": Decimal(satz) if satz is not None else None,
        "steuerbetrag": Decimal(stb) if stb is not None else None,
        "oss_land_code": None,
        "hint_regel_id": None,
    }


def _vektor_positionen() -> list[dict]:
    # Absichtlich unsortiert übergeben: 10 vor 1 vor 2. Textuell stünde 10 vor
    # 2 — die Sortierung muss numerisch sein.
    return [
        _pos(10, "1200", "H", "119.00"),
        _pos(1, "4650", "S", "100.00", "9", "19.00", "0.00"),
        _pos(2, "1576", "S", "19.00", None, "19.00", None),
    ]


def test_startwert_ist_eingefroren():
    """Der Startwert bindet den Kettenanfang an Mandant und Wirtschaftsjahr.

    Er ist ausdrücklich nicht NULL und nicht der Leerstring: `hash_prev` ist
    CHAR(64) und blank-padded — wer '' schreibt, hasht '' und liest später 64
    Leerzeichen, während `length()` ihm 0 meldet.
    """
    assert k.startwert(VEKTOR_MANDANT, VEKTOR_WJ) == VEKTOR_STARTWERT


def test_testvektor_ist_eingefroren():
    """Das Herzstück. Ändert sich hier ein Byte, ist jede bereits geschriebene
    Kette nicht mehr nachrechenbar — und weil Buchungen unveränderbar sind,
    dauerhaft."""
    strom = k.serialisiere(VEKTOR_STARTWERT, _vektor_kopf(), _vektor_positionen())
    assert len(strom) == VEKTOR_LAENGE, (
        f"Der Strom ist {len(strom)} statt {VEKTOR_LAENGE} Bytes lang"
    )
    assert (
        k.buchung_hash(VEKTOR_STARTWERT, _vektor_kopf(), _vektor_positionen())
        == VEKTOR_HASH
    )


def test_positionsreihenfolge_ist_egal():
    """Numerisch nach position_nr sortiert, nicht in Übergabereihenfolge."""
    umgekehrt = list(reversed(_vektor_positionen()))
    assert (
        k.buchung_hash(VEKTOR_STARTWERT, _vektor_kopf(), umgekehrt) == VEKTOR_HASH
    )


@pytest.mark.parametrize(
    "was,aenderung",
    [
        ("Feldgrenze verschoben", lambda kopf, pos: kopf.update(
            {"buchungstext": kopf["buchungstext"][:-1]})),
        ("NULL statt 0.00", lambda kopf, pos: pos[1].update({"steuerbetrag": None})),
        ("Position angehängt", lambda kopf, pos: pos.append(
            _pos(11, "9999", "S", "0.00"))),
        ("Belegnummer geändert", lambda kopf, pos: kopf.update({"beleg_nr": 98})),
        ("Kettenplatz geändert", lambda kopf, pos: kopf.update({"kette_seq": 2})),
    ],
)
def test_jede_aenderung_ergibt_einen_anderen_hash(was, aenderung):
    """Fünf Mehrdeutigkeitsproben.

    Die erste ist die wichtigste: Wird der Buchungstext um ein Zeichen
    gekürzt, wandert dieses Zeichen bei einer naiven Verkettung mit
    Trennzeichen in das nächste Feld — und der Hash bliebe gleich. Mit dem
    Längenpräfix ist die Feldgrenze nicht verschiebbar.
    """
    kopf, pos = _vektor_kopf(), _vektor_positionen()
    aenderung(kopf, pos)
    assert k.buchung_hash(VEKTOR_STARTWERT, kopf, pos) != VEKTOR_HASH, was



def test_zwei_texte_lassen_sich_nicht_ineinander_schieben():
    """Die Kollisionsprobe — der eigentliche Grund für das Längenpräfix.

    Ohne Längenangabe ergäben ``buchungstext="AB"`` mit ``kursquelle="C"`` und
    ``buchungstext="A"`` mit ``kursquelle="BC"`` denselben Strom: Die Grenze
    zwischen den beiden Feldern wäre verschiebbar, und zwei verschiedene
    Buchungen bekämen denselben Hash. Ein Trennzeichen hilft nicht — beide
    Felder sind freier Text, ein Nutzer kann jedes Zeichen hineinschreiben.

    Mit dem Präfix heißt es ``s2:ABs1:C`` gegen ``s1:As2:BC``.
    """
    links, rechts = _vektor_kopf(), _vektor_kopf()
    links["buchungstext"], links["kursquelle"] = "AB", "C"
    rechts["buchungstext"], rechts["kursquelle"] = "A", "BC"
    assert k.buchung_hash(VEKTOR_STARTWERT, links, _vektor_positionen()) != k.buchung_hash(
        VEKTOR_STARTWERT, rechts, _vektor_positionen()
    ), "Zwei verschiedene Buchungen ergeben denselben Hash"

def test_null_und_leerstring_sind_verschieden():
    """Decimal("0.00") ist falsy. Wer mit `or ""` oder einer Wahrheitsprüfung
    auf NULL testet, macht drei verschiedene Werte ununterscheidbar."""
    assert k.kodiere("s", None) == b"n0:"
    assert k.kodiere("s", "") == b"s0:"
    assert k.kodiere("d2", Decimal("0.00")) == b"d4:0.00"
    assert len({k.kodiere("s", None), k.kodiere("s", ""), k.kodiere("d2", Decimal("0.00"))}) == 3


@pytest.mark.parametrize(
    "was,typ,wert",
    [
        # Der teuerste Fall: PostgreSQL speichert 11.91, Python formatiert
        # 11.90. Der Hash beschriebe einen Wert, den die Zeile nie trägt.
        ("mehr Nachkommastellen als die Spalte", "d2", Decimal("11.905")),
        ("NaN", "d2", Decimal("NaN")),
        ("Infinity", "d2", Decimal("Infinity")),
        # datetime ist Unterklasse von date und lieferte 19 statt 10 Bytes.
        ("datetime an einer Datumsspalte", "t", datetime(2026, 9, 4, tzinfo=timezone.utc)),
        # astimezone nähme für einen naiven Wert die Zeitzone des Prozesses —
        # derselbe Wert wäre auf einem anderen Rechner ein anderer Hash.
        ("naiver Zeitstempel", "z", datetime(2026, 9, 4, 8, 0, 0)),
        ("bool statt int", "i", True),
    ],
)
def test_was_nicht_verlustfrei_geht_wird_verweigert(was, typ, wert):
    """Der Serialisierer rundet nie und rät nie — er wirft.

    Aus einem stillen, unheilbaren Darstellungsfehler wird ein lauter
    Schreibfehler VOR dem INSERT.
    """
    with pytest.raises(k.NichtKodierbar):
        k.kodiere(typ, wert)


def test_negative_null_wird_wie_in_der_datenbank_geschrieben():
    """Python formatiert '-0.00', PostgreSQL speichert '0.00'.

    Ohne diese Normalisierung wären Schreiber und Prüfer sich uneins — der
    Schreiber hätte '-0.00' gehasht, der Prüfer läse '0.00' aus der Zeile.

    Der Weg dorthin ist übrigens verstellt: `-0.001` hat drei Nachkommastellen
    und wird verweigert, statt still auf `-0.00` gerundet zu werden. Die
    Normalisierung greift nur für ein `-0.00`, das schon so ankommt.
    """
    assert k.kodiere("d2", Decimal("-0.00")) == b"d4:0.00"
    assert k.kodiere("d2", Decimal("0.00")) == b"d4:0.00"
    with pytest.raises(k.NichtKodierbar):
        k.kodiere("d2", Decimal("-0.001"))


# ---------------------------------------------------------------------------
# Zweite Hälfte: Schreiber gegen Leser
# ---------------------------------------------------------------------------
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
    email = f"kette-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Kettentest", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _buche(db, benutzer_id, mandant_id, *, text_="Bürobedarf für das Büro", tag=15,
           jahr=2026, brutto="119.00"):
    return buch.buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        soll_konto="4930", haben_konto="1200", brutto=Decimal(brutto),
        steuerschluessel="9", datum=date(jahr, 3, tag), buchungstext=text_,
    ).buchung_id


def test_schreiber_und_leser_kommen_auf_denselben_hash(db, mandant):
    """Der eigentliche Beweis, dass die Kette trägt.

    Die Buchung geht über den echten Dienst hinein. Danach werden Kopf und
    Positionen aus der DATENBANK zurückgelesen, neu serialisiert und mit dem
    gespeicherten Hash verglichen. Stimmen die beiden nicht überein, hat der
    Schreiber etwas anderes gehasht, als die Zeile trägt — und weil Buchungen
    unveränderbar sind, wäre das nie mehr zu reparieren.

    Der Text enthält einen Umlaut: Ohne NFC im Schreibpfad ginge hier eine
    andere Bytefolge in die Zeile als in den Hash.
    """
    benutzer_id, mandant_id = mandant
    buchung_id = _buche(db, benutzer_id, mandant_id)
    db.commit()

    bericht = k.kette_pruefen(db, mandant_id)
    assert bericht["status"] == "in_ordnung", bericht["ketten"]
    assert bericht["ketten"][0]["geprueft"] == 1
    assert bericht["ketten"][0]["befunde"] == []

    # Und noch einmal von Hand, damit der Test nicht nur den Prüfer prüft.
    z = db.execute(
        text(
            "SELECT hash, hash_prev, hash_algo, kette_seq FROM buchung WHERE id = :b"
        ),
        {"b": buchung_id},
    ).one()
    assert z[2].strip() == k.FASSUNG
    assert z[3] == 1
    assert z[1].strip() == k.startwert(
        mandant_id,
        db.execute(
            text("SELECT wj_id FROM buchung WHERE id = :b"), {"b": buchung_id}
        ).scalar_one(),
    )


def test_die_kette_haengt_ueber_drei_buchungen_zusammen(db, mandant):
    """Jede Buchung trägt den Hash ihrer Vorgängerin."""
    benutzer_id, mandant_id = mandant
    for i in range(3):
        _buche(db, benutzer_id, mandant_id, tag=i + 1, text_=f"Vorgang {i + 1}")
    db.commit()

    zeilen = db.execute(
        text(
            "SELECT kette_seq, hash, hash_prev FROM buchung"
            " WHERE mandant_id = :m ORDER BY kette_seq"
        ),
        {"m": mandant_id},
    ).all()
    assert [z[0] for z in zeilen] == [1, 2, 3]
    for vorher, nachher in zip(zeilen, zeilen[1:]):
        assert nachher[2].strip() == vorher[1].strip(), (
            "Die Kette hängt an dieser Stelle nicht zusammen"
        )
    assert k.kette_pruefen(db, mandant_id)["status"] == "in_ordnung"


def test_jedes_wirtschaftsjahr_hat_seine_eigene_kette(db, mandant):
    """Die Kette läuft je (Mandant, Wirtschaftsjahr).

    Das ist keine Geschmacksfrage: Ein Storno erbt das Wirtschaftsjahr des
    Originals, bucht aber auf heute. Ein Mandant hat damit mehrere gleichzeitig
    offene Ketten. Liefe die Kette je Mandant, läsen zwei gleichzeitige
    Buchungen in verschiedenen Jahren denselben Kopf und erzeugten eine stille
    Gabelung.
    """
    benutzer_id, mandant_id = mandant
    _buche(db, benutzer_id, mandant_id, jahr=2026)
    _buche(db, benutzer_id, mandant_id, jahr=2027)
    db.commit()

    zeilen = db.execute(
        text(
            "SELECT w.jahr, b.kette_seq FROM buchung b"
            "  JOIN wirtschaftsjahr w ON w.id = b.wj_id"
            " WHERE b.mandant_id = :m ORDER BY w.jahr"
        ),
        {"m": mandant_id},
    ).all()
    assert [(z[0], z[1]) for z in zeilen] == [(2026, 1), (2027, 1)], (
        "Beide Jahre müssen bei 1 beginnen"
    )
    bericht = k.kette_pruefen(db, mandant_id)
    assert bericht["status"] == "in_ordnung"
    assert len(bericht["ketten"]) == 2


def test_storno_verlaengert_die_kette_des_originals(db, mandant):
    """Der einzige Korrekturweg darf die Kette nicht zerreißen."""
    benutzer_id, mandant_id = mandant
    buchung_id = _buche(db, benutzer_id, mandant_id)
    db.commit()
    storno_dienst.stornieren(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id,
        buchung_id=buchung_id, grund="Betrag war falsch",
    )
    db.commit()

    bericht = k.kette_pruefen(db, mandant_id)
    assert bericht["status"] == "in_ordnung", bericht["ketten"]
    assert bericht["ketten"][0]["geprueft"] == 2


def test_eine_veraenderte_zeile_faellt_auf(db, mandant):
    """Die Gegenprobe: Ohne sie prüfte der Bericht nichts.

    Verändert wird nicht die Zeile selbst — das lässt der Trigger nicht zu, und
    das ist der Punkt. Geprüft wird der Prüfer: Er bekommt einen Kopf, in dem
    ein Feld abweicht, und muss das melden.
    """
    benutzer_id, mandant_id = mandant
    _buche(db, benutzer_id, mandant_id, brutto="119.00")
    db.commit()

    wj_id = db.execute(
        text("SELECT wj_id FROM buchung WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar_one()
    z = db.execute(
        text(
            "SELECT " + ", ".join(n for n, _ in k.KOPF_FELDER) + ", hash, hash_prev"
            "  FROM buchung WHERE mandant_id = :m"
        ),
        {"m": mandant_id},
    ).mappings().one()
    positionen = db.execute(
        text(
            "SELECT " + ", ".join(n for n, _ in k.POSITION_FELDER)
            + " FROM buchungsposition WHERE buchung_id ="
            " (SELECT id FROM buchung WHERE mandant_id = :m) ORDER BY position_nr"
        ),
        {"m": mandant_id},
    ).mappings().all()

    kopf = {n: z[n] for n, _ in k.KOPF_FELDER}
    kopf["hash_algo"] = kopf["hash_algo"].strip()
    echt = k.buchung_hash(z["hash_prev"].strip(), kopf, [dict(p) for p in positionen])
    assert echt == z["hash"].strip(), "Der unveränderte Kopf muss nachrechenbar sein"

    kopf["buchungstext"] = kopf["buchungstext"] + " (nachträglich)"
    assert (
        k.buchung_hash(z["hash_prev"].strip(), kopf, [dict(p) for p in positionen])
        != echt
    ), "Ein geänderter Buchungstext ergibt denselben Hash — die Kette ist blind"


def test_bericht_weist_den_altbestand_auch_in_der_guten_antwort_aus(db, mandant):
    """Ein Bericht, der nur die verketteten Zeilen kennt und „in Ordnung"
    meldet, wäre wörtlich das Fehlermuster, das die Kette beseitigen soll."""
    benutzer_id, mandant_id = mandant
    _buche(db, benutzer_id, mandant_id)
    db.commit()
    bericht = k.kette_pruefen(db, mandant_id)
    assert bericht["status"] == "in_ordnung"
    assert "ohne_kette_vor_beginn" in bericht["ketten"][0]
    assert bericht["verankerung"]["extern"] is False
    assert "interne Konsistenz" in bericht["verankerung"]["hinweis"]


def test_mandant_ohne_kette_ist_nicht_rot(db, mandant):
    """Ein frisch angelegter Mandant hat noch keine Kette. Das ist ein
    gültiger Zustand, kein Befund."""
    _, mandant_id = mandant
    bericht = k.kette_pruefen(db, mandant_id)
    assert bericht["status"] == "nicht_begonnen"
    assert all(kette["befunde"] == [] for kette in bericht["ketten"])


def _zaehler(db, mandant_id, jahr, wert):
    db.execute(
        text(
            "UPDATE nummernkreis SET naechste_nr = :w WHERE art = 'KETTE' AND wj_id ="
            " (SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = :j)"
        ),
        {"w": wert, "m": mandant_id, "j": jahr},
    )


def test_ein_jahr_dessen_kette_ganz_fehlt_faellt_auf(db, mandant):
    """AUDIT-01: Der Zaehler bezeugt vergebene Plaetze, Zeilen gibt es keine —
    das Bild nach einer unvollstaendigen Wiederherstellung. Frueher hiess das
    „nicht begonnen", und ein zweites heiles Jahr machte den Bericht gruen."""
    benutzer_id, mandant_id = mandant
    _buche(db, benutzer_id, mandant_id)
    _buche(db, benutzer_id, mandant_id, jahr=2025)
    db.flush()
    assert k.kette_pruefen(db, mandant_id)["status"] == "in_ordnung"

    db.execute(
        text(
            "INSERT INTO wirtschaftsjahr (mandant_id, jahr, beginnt_am, endet_am)"
            " VALUES (:m, 2024, '2024-01-01', '2024-12-31')"
        ),
        {"m": mandant_id},
    )
    db.execute(
        text(
            "INSERT INTO nummernkreis (wj_id, art, naechste_nr)"
            " SELECT id, 'KETTE', 8 FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = 2024"
            " ON CONFLICT DO NOTHING"
        ),
        {"m": mandant_id},
    )
    _zaehler(db, mandant_id, 2024, 8)
    bericht = k.kette_pruefen(db, mandant_id)
    assert bericht["status"] == "unvollstaendig"
    weg = next(x for x in bericht["ketten"] if x["jahr"] == 2024)
    assert weg["befunde"] == [{"art": "abgeschnitten", "erwartet": 7, "vorgefunden": 0}]


def test_auch_als_einziges_jahr_ist_die_fehlende_kette_nicht_gruen(db, mandant):
    _, mandant_id = mandant
    _zaehler(db, mandant_id, 2026, 4)
    assert k.kette_pruefen(db, mandant_id)["status"] == "unvollstaendig"


def test_kettenlose_zeile_nach_dem_anfang_wird_gemeldet(db, mandant):
    """Der Rückfall-Detektor.

    Ein künftiger Schreibpfad, der den Hash vergisst, zieht seine Belegnummer
    aus dem Zähler und liegt damit zwangsläufig über dem Kettenanfang. Genau
    das wird hier nachgestellt — und muss auffallen.
    """
    benutzer_id, mandant_id = mandant
    _buche(db, benutzer_id, mandant_id)
    db.commit()
    wj_id = db.execute(
        text("SELECT wj_id FROM buchung WHERE mandant_id = :m"), {"m": mandant_id}
    ).scalar_one()
    nr = db.execute(
        text(
            "UPDATE nummernkreis SET naechste_nr = naechste_nr + 1"
            " WHERE wj_id = :wj AND art = 'BELEG' RETURNING naechste_nr - 1"
        ),
        {"wj": wj_id},
    ).scalar_one()
    b_id = db.execute(
        text(
            "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum,"
            " buchungstext, created_by) VALUES (:m, :wj, :nr, :d, 'Am Dienst vorbei',"
            " :u) RETURNING id"
        ),
        {"m": mandant_id, "wj": wj_id, "nr": nr, "d": date(2026, 4, 1), "u": benutzer_id},
    ).scalar_one()
    for p, konto, sh in ((1, "4930", "S"), (2, "1200", "H")):
        db.execute(
            text(
                "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr,"
                " soll_haben, betrag) VALUES (:b, :p, :k, :sh, '50.00')"
            ),
            {"b": b_id, "p": p, "k": konto, "sh": sh},
        )
    db.commit()

    bericht = k.kette_pruefen(db, mandant_id)
    arten = [b["art"] for kette in bericht["ketten"] for b in kette["befunde"]]
    assert "zeile_ohne_kette" in arten, bericht["ketten"]
    assert bericht["status"] == "unvollstaendig"


def test_halb_gefuellte_kettenfelder_sind_nicht_speicherbar(db, mandant):
    """Die Bedingung ck_buchung_kette_ganz macht genau den Zustand
    unspeicherbar, den die Befunde B-03 und B-05 beschreiben: eine Zeile, die
    so tut, als gehöre sie zur Kette, ohne es zu tun."""
    benutzer_id, mandant_id = mandant
    wj_id = buch.aktuelles_wirtschaftsjahr(db, mandant_id, 2026)
    db.commit()
    with pytest.raises(IntegrityError, match="ck_buchung_kette_ganz"):
        db.execute(
            text(
                "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum,"
                " buchungstext, created_by, hash)"
                " VALUES (:m, :wj, 9999, :d, 'halb', :u, :h)"
            ),
            {
                "m": mandant_id, "wj": wj_id, "d": date(2026, 5, 1),
                "u": benutzer_id, "h": "a" * 64,
            },
        )
    db.rollback()


def test_hash_muss_hexadezimal_sein(db, mandant):
    """CHAR(64) füllt einen zu kurzen Wert mit Leerzeichen auf — das Muster
    fängt das ab, `length()` allein täte es nicht."""
    benutzer_id, mandant_id = mandant
    wj_id = buch.aktuelles_wirtschaftsjahr(db, mandant_id, 2026)
    db.commit()
    with pytest.raises(IntegrityError, match="ck_buchung_hash"):
        db.execute(
            text(
                "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum,"
                " buchungstext, created_by, hash, hash_prev, hash_algo, kette_seq)"
                " VALUES (:m, :wj, 9998, :d, 'krumm', :u, 'zu kurz', :p,"
                " 'SHA-256/kette-1', 1)"
            ),
            {
                "m": mandant_id, "wj": wj_id, "d": date(2026, 5, 1),
                "u": benutzer_id, "p": "b" * 64,
            },
        )
    db.rollback()


def test_die_feldliste_passt_zum_schema(db):
    """Stolperdraht gegen Schema-Drift.

    Kommt eine Spalte zu `buchung` oder `buchungsposition` hinzu, ohne dass
    jemand entscheidet, ob sie in den Hash gehört, bricht dieser Test. Das ist
    Absicht: Eine neue Spalte still aus dem Hash zu lassen, hieße, sie
    unbemerkt änderbar zu machen.
    """
    bekannt_kopf = {n for n, _ in k.KOPF_FELDER} | {
        "id", "hash", "hash_prev", "created_ip"
    }
    im_schema = {
        r[0]
        for r in db.execute(
            text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'buchung'"
            )
        )
    }
    assert im_schema == bekannt_kopf, (
        "buchung hat Spalten, über die niemand entschieden hat: "
        f"{im_schema ^ bekannt_kopf}"
    )

    bekannt_pos = {n for n, _ in k.POSITION_FELDER} | {"id", "buchung_id"}
    im_schema_pos = {
        r[0]
        for r in db.execute(
            text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'buchungsposition'"
            )
        )
    }
    assert im_schema_pos == bekannt_pos, (
        f"buchungsposition hat unentschiedene Spalten: {im_schema_pos ^ bekannt_pos}"
    )

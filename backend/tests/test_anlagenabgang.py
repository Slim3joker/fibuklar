"""Der Anlagenabgang (Anlage EÜR Zeile 38, § 4 Abs. 3 Satz 4 EStG).

Bis hierher liess sich ein Abgang nicht erfassen: `abgang_datum` und
`abgang_grund` existierten seit Migration 0010, aber keine Codezeile schrieb
sie (gemessen: 0 von 5 bzw. 0 von 215 Anlageguetern). Wer seinen Laptop
verkaufte, schrieb ihn weiter ab, und der Restbuchwert wurde nie
Betriebsausgabe.

Geprueft wird:

1. Lineare AfA: im Abgangsjahr zeitanteilig bis zum Abgangsmonat, danach der
   Restbuchwert als Betriebsausgabe — und beides in der richtigen Zeile der
   Anlage EÜR (33 und 38).
2. Der Restbuchwert hat einen Eigenbeleg, und das Verzeichnis fuehrt das Gut
   mit Buchwert null.
3. Sammelposten: kein Restbuchwert, und die Aufloesung laeuft weiter
   (§ 6 Abs. 2a Satz 3 EStG) — auch auf das richtige Datum.
4. Was abgewiesen wird: doppelter Abgang, Abgang vor Anschaffung, Abgang
   nach bereits gebuchter Ganzjahres-AfA.
5. Ein Abgang laesst sich per Storno zuruecknehmen.
"""
from __future__ import annotations

import io
import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url
from speicherarchiv import archiv  # noqa: F401 — Fixture

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import anlage as anl  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import eur  # noqa: E402
from app.services import mandant as mandant_dienst  # noqa: E402
from app.services.buchen import BuchungsFehler  # noqa: E402

CENT = Decimal("0.01")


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
    email = f"abgang-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Abgang-Test", None, 2025)
    mandant_dienst.setzen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, kleinunternehmer=False,
        ust_verfahren="IST", gueltig_ab=date(2025, 1, 1), grund="Testaufbau", ip=None,
    )
    db.commit()
    return benutzer_id, mandant_id


def _gut(db, mandant, *, methode="LINEAR", ak="1200.00", nd=3, konto="0420",
         angeschafft=date(2025, 1, 10), bez="Laptop"):
    benutzer_id, mandant_id = mandant
    gut_id = anl.anlegen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, bezeichnung=bez,
        anschaffungsdatum=angeschafft, ak_netto=Decimal(ak), methode=methode,
        nutzungsdauer_jahre=nd, anlagekonto=konto,
    )
    db.commit()
    return gut_id


def _abgang(db, mandant, gut_id, datum=date(2025, 9, 30), grund="VERKAUF"):
    benutzer_id, mandant_id = mandant
    e = anl.abgang_erfassen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, anlagegut_id=gut_id,
        datum=datum, grund=grund,
    )
    db.commit()
    return e


def _eur_zeile(db, mandant_id, nummer):
    a = eur.berechnen(db, mandant_id=mandant_id, jahr=2025)
    return next(z.betrag for z in a.zeilen if z.zeile == nummer), a


# ---------------------------------------------------------------------------
# 1.–2. Lineare AfA
# ---------------------------------------------------------------------------
def test_lineare_afa_bis_zum_abgangsmonat_dann_restbuchwert(db, mandant, archiv):
    """1.200 € auf drei Jahre, angeschafft im Januar, verkauft Ende September:
    9/12 von 400 € = 300 € AfA, Restbuchwert 900 €."""
    _, mandant_id = mandant
    gut_id = _gut(db, mandant)
    e = _abgang(db, mandant, gut_id)

    assert e["afa_abgangsjahr"] == "300.00"
    assert e["restbuchwert"] == "900.00"
    p = anl.plan(db, mandant_id=mandant_id, anlagegut_id=gut_id)
    assert p["restbuchwert"] == Decimal("0.00")
    assert [a.jahr for a in p["plan"]] == [2025], "Nach dem Abgang kein Folgejahr"
    assert anl.offene_afa(db, mandant_id, 2026) == []


def test_die_euer_zeigt_afa_in_zeile_33_und_restbuchwert_in_zeile_38(db, mandant, archiv):
    _, mandant_id = mandant
    gut_id = _gut(db, mandant)
    _abgang(db, mandant, gut_id)

    z33, a = _eur_zeile(db, mandant_id, "33")
    z38, _ = _eur_zeile(db, mandant_id, "38")
    assert z33 == Decimal("300.00")
    assert z38 == Decimal("900.00")
    assert a.kontrolle["stimmt"] is True
    # Zusammen genau die Anschaffungskosten: Nichts geht verloren, nichts doppelt.
    assert z33 + z38 == Decimal("1200.00")


def test_restbuchwert_hat_einen_eigenbeleg(db, mandant, archiv):
    _, mandant_id = mandant
    gut_id = _gut(db, mandant)
    e = _abgang(db, mandant, gut_id)

    zeile = db.execute(
        text(
            "SELECT a.abgang_eigenbeleg_id, bu.beleg_id, b.typ"
            "  FROM anlagegut a JOIN buchung bu ON bu.id = a.abgang_buchung_id"
            "  JOIN beleg b ON b.id = bu.beleg_id WHERE a.id = :id"
        ),
        {"id": gut_id},
    ).one()
    assert zeile[0] == zeile[1]
    assert zeile[2] == "EIGENBELEG"
    pos = db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
            " WHERE buchung_id = :b ORDER BY soll_haben DESC"
        ),
        {"b": e["abgang_buchung_id"]},
    ).all()
    assert [(p[0], p[1], Decimal(p[2]).quantize(CENT)) for p in pos] == [
        ("2310", "S", Decimal("900.00")),
        ("0420", "H", Decimal("900.00")),
    ]

    from pypdf import PdfReader

    abgang_pdf = [
        inhalt for inhalt in archiv.objekte.values()
        if "Abgang aus dem Anlagevermögen" in "".join(
            s.extract_text() for s in PdfReader(io.BytesIO(inhalt)).pages
        )
    ]
    assert len(abgang_pdf) == 1
    text_ = "".join(s.extract_text() for s in PdfReader(io.BytesIO(abgang_pdf[0])).pages)
    assert "900,00" in text_ and "Verkauf" in text_ and "§ 4 Abs. 3 Satz 4 EStG" in text_


def test_verzeichnis_fuehrt_das_gut_mit_buchwert_null(db, mandant, archiv):
    _, mandant_id = mandant
    gut_id = _gut(db, mandant)
    _abgang(db, mandant, gut_id)
    (z,) = [v for v in anl.verzeichnis(db, mandant_id) if v["id"] == str(gut_id)]
    assert z["abgang_datum"] == "2025-09-30"
    assert z["abgang_grund"] == "VERKAUF"
    assert (z["kumulierte_afa"], z["abgang_restbuchwert"], z["restbuchwert"]) == (
        "300.00", "900.00", "0.00",
    )


def test_immaterielles_gut_geht_ueber_2311(db, mandant, archiv):
    gut_id = _gut(db, mandant, konto="0027", bez="Software")
    e = _abgang(db, mandant, gut_id, grund="VERSCHROTTUNG")
    konten = db.execute(
        text("SELECT konto_nr FROM buchungsposition WHERE buchung_id = :b AND soll_haben = 'S'"),
        {"b": e["abgang_buchung_id"]},
    ).scalars().all()
    assert konten == ["2311"]


def test_verkauf_nennt_den_erloes_in_zeile_19(db, mandant, archiv):
    gut_id = _gut(db, mandant)
    e = _abgang(db, mandant, gut_id)
    assert any("Zeile 19" in h for h in e["hinweise"])


# ---------------------------------------------------------------------------
# 3. Sammelposten
# ---------------------------------------------------------------------------
def test_sammelposten_wird_durch_den_abgang_nicht_vermindert(db, mandant, archiv):
    """§ 6 Abs. 2a Satz 3 EStG. Ohne diese Regel fehlten die Fuenftel der
    Folgejahre, und der Gewinn waere dort zu hoch."""
    benutzer_id, mandant_id = mandant
    gut_id = _gut(db, mandant, methode="SAMMELPOSTEN", ak="600.00", nd=None,
                  konto="0485", bez="Drucker")
    e = _abgang(db, mandant, gut_id, datum=date(2025, 5, 2))

    assert e["restbuchwert"] == "0.00" and e["abgang_buchung_id"] is None
    assert "nicht vermindert" in e["hinweise"][0]
    p = anl.plan(db, mandant_id=mandant_id, anlagegut_id=gut_id)
    assert [(a.jahr, a.betrag) for a in p["plan"]] == [
        (j, Decimal("120.00")) for j in range(2025, 2030)
    ]

    # Die Aufloesung 2025 gehoert auf den 31.12. — nicht auf den Abgangstag.
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2025)
    db.commit()
    datum = db.execute(
        text(
            "SELECT bu.buchungsdatum FROM afa_lauf l JOIN buchung bu ON bu.id = l.buchung_id"
            " WHERE l.anlagegut_id = :a AND l.jahr = 2025"
        ),
        {"a": gut_id},
    ).scalar_one()
    assert datum == date(2025, 12, 31)


# ---------------------------------------------------------------------------
# 4. Was abgewiesen wird
# ---------------------------------------------------------------------------
def test_zweiter_abgang_wird_abgewiesen(db, mandant, archiv):
    gut_id = _gut(db, mandant)
    _abgang(db, mandant, gut_id)
    with pytest.raises(BuchungsFehler, match="bereits"):
        _abgang(db, mandant, gut_id)


def test_abgang_vor_anschaffung_wird_abgewiesen(db, mandant):
    gut_id = _gut(db, mandant, angeschafft=date(2025, 6, 1))
    with pytest.raises(BuchungsFehler, match="vor der Anschaffung"):
        _abgang(db, mandant, gut_id, datum=date(2025, 5, 31))


def test_unbekannter_grund_wird_abgewiesen(db, mandant):
    gut_id = _gut(db, mandant)
    with pytest.raises(BuchungsFehler, match="Verkauf, Entnahme"):
        _abgang(db, mandant, gut_id, grund="VERLOREN")


def test_ganzjahres_afa_muss_erst_storniert_werden(db, mandant, archiv):
    """Ist die AfA des Abgangsjahres schon fuers ganze Jahr gebucht, waere sie
    zu hoch. Der Dienst korrigiert das nicht still, er verlangt das Storno."""
    benutzer_id, mandant_id = mandant
    gut_id = _gut(db, mandant)
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2025)
    db.commit()
    with pytest.raises(BuchungsFehler, match="ganze Jahr"):
        _abgang(db, mandant, gut_id)
    abgang = db.execute(
        text("SELECT abgang_datum FROM anlagegut WHERE id = :id"), {"id": gut_id}
    ).scalar()
    assert abgang is None, "Abgewiesen heißt: nichts geändert"


def test_voll_abgeschriebenes_gwg_hat_keinen_restbuchwert(db, mandant, archiv):
    gut_id = _gut(db, mandant, methode="GWG", ak="500.00", nd=None, konto="0480",
                  bez="Bürostuhl")
    e = _abgang(db, mandant, gut_id, datum=date(2025, 11, 3), grund="ENTNAHME")
    assert e["afa_abgangsjahr"] == "500.00"
    assert e["restbuchwert"] == "0.00" and e["abgang_buchung_id"] is None
    assert any("Zeile 19" in h for h in e["hinweise"]), "Entnahmewert gehört in Zeile 19"


def test_die_datenbank_kennt_nur_drei_gruende(db, mandant):
    """Das ungueltige UPDATE wird in JEDEM Fall zurueckgerollt.

    Ohne das `finally` blieb es einmal stehen: Die Testdatenbank lief ohne
    Migration 0033, der Test schlug fehl, und die Fixture committete beim
    Aufraeumen einen Abgang „GESTOHLEN" — der danach die Migration selbst
    blockierte. Ein Test, der absichtlich Unzulaessiges schreibt, darf es
    nicht liegen lassen.
    """
    gut_id = _gut(db, mandant)
    try:
        with pytest.raises(IntegrityError):
            db.execute(
                text(
                    "UPDATE anlagegut SET abgang_datum = '2025-05-01',"
                    " abgang_grund = 'GESTOHLEN' WHERE id = :id"
                ),
                {"id": gut_id},
            )
            db.flush()
    finally:
        db.rollback()


# ---------------------------------------------------------------------------
# 5. Zuruecknehmen
# ---------------------------------------------------------------------------
def test_abgang_laesst_sich_zuruecknehmen(db, mandant, archiv):
    benutzer_id, mandant_id = mandant
    gut_id = _gut(db, mandant)
    _abgang(db, mandant, gut_id)

    r = anl.abgang_zuruecknehmen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, anlagegut_id=gut_id,
        grund="Falsches Gerät",
    )
    db.commit()
    assert len(r["stornobuchungen"]) == 2, "Restbuchwert UND zeitanteilige AfA"

    p = anl.plan(db, mandant_id=mandant_id, anlagegut_id=gut_id)
    assert p["restbuchwert"] == Decimal("1200.00")
    offen = anl.offene_afa(db, mandant_id, 2025)
    assert [o["betrag"] for o in offen if o["anlagegut_id"] == str(gut_id)] == ["400.00"]
    z38, a = _eur_zeile(db, mandant_id, "38")
    assert z38 == Decimal("0.00") and a.kontrolle["stimmt"] is True

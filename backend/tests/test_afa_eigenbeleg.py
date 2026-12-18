"""Die Abschreibungsbuchung bringt ihren eigenen Beleg mit (S5.5.4).

S5.5.4 verlangt die Abschreibungsbuchung „mit generiertem Eigenbeleg".
Gebucht wurde stattdessen mit `beleg_id` des **Anlageguts** — der
Eingangsrechnung des Anschaffungsjahres. Die belegt die Anschaffung und nicht
den Aufwand des dritten Jahres, und bei einem ohne Beleg erfassten Anlagegut
ist sie `NULL`.

Wie haeufig das war, ist gemessen und nicht geschaetzt: Zum Zeitpunkt der
Migration 0028 trug **keine einzige** der 1.516 `afa_lauf`-Zeilen in
Entwicklungs- und Testdatenbank eine Buchung mit Beleg. Der Rueckfall auf den
Anlagegut-Beleg hat nie gegriffen.

Was hier geprueft wird:

1. Der Lauf legt je Abschreibung einen Beleg vom Typ `EIGENBELEG` an, und die
   Buchung zeigt darauf — nicht mehr auf den Beleg des Anlageguts.
2. `afa_lauf.eigenbeleg_id` fuehrt zu demselben Beleg. Die Spalte ist kein
   Beiwerk neben `buchung.beleg_id`: Sie sagt, dass es der selbst erzeugte
   Beleg zu genau diesem Lauf ist.
3. Auf dem Beleg steht, was ihn zum Beleg macht — der Betrag, die
   zeitanteiligen Monate und das Anlagegut. Ein PDF, das nur „AfA" sagt,
   belegt nichts.
4. Die Datenbank laesst einen Lauf ohne Beleg nicht mehr zu.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import anlage as anl  # noqa: E402
from app.services import berichte  # noqa: E402
from app.services import buchen as buch  # noqa: E402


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
    email = f"afabeleg-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "AfA-Beleg-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


@pytest.fixture()
def laptop(db, mandant):
    """Anschaffung im September: vier Monate im ersten Jahr.

    Bewusst unterjaehrig. Die zeitanteilige Kuerzung nach § 7 Abs. 1 S. 4
    EStG ist die Stelle, an der ein Pruefer nachrechnet — sie muss auf dem
    Beleg stehen.
    """
    benutzer_id, mandant_id = mandant
    gut_id = anl.anlegen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        bezeichnung="Laptop Dell Latitude",
        anschaffungsdatum=date(2026, 9, 15),
        ak_netto=Decimal("1200.00"),
        methode="LINEAR",
        nutzungsdauer_jahre=3,
        anlagekonto="0420",
    )
    db.commit()
    return gut_id


def _laeufe(db, mandant_id, jahr: int) -> list:
    return db.execute(
        text(
            "SELECT al.id, al.betrag, al.monate, al.buchung_id, al.eigenbeleg_id,"
            "       bu.beleg_id, b.typ, b.original_datei"
            "  FROM afa_lauf al"
            "  JOIN anlagegut a ON a.id = al.anlagegut_id"
            "  JOIN buchung bu ON bu.id = al.buchung_id"
            "  LEFT JOIN beleg b ON b.id = al.eigenbeleg_id"
            " WHERE a.mandant_id = :m AND al.jahr = :j"
        ),
        {"m": mandant_id, "j": jahr},
    ).all()


# ---------------------------------------------------------------------------
# Der Lauf legt den Beleg an
# ---------------------------------------------------------------------------
def test_der_afa_lauf_erzeugt_einen_eigenbeleg(db, mandant, laptop):
    benutzer_id, mandant_id = mandant
    ergebnis = anl.afa_buchen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026
    )
    db.commit()
    assert ergebnis["anzahl"] == 1

    (lauf,) = _laeufe(db, mandant_id, 2026)
    assert lauf.eigenbeleg_id is not None, "Der Lauf hat keinen Eigenbeleg"
    assert lauf.typ == "EIGENBELEG", (
        "Der Beleg muss als selbst erzeugt gekennzeichnet sein — ein Pruefer "
        "soll im Archiv sehen, was aus dem System stammt."
    )
    # `original_datei` ist der Objektschluessel im Archiv (Mandant/Jahr/Hash),
    # nicht der Dateiname. Aussagekraeftig daran ist das Wirtschaftsjahr: Der
    # Beleg gehoert in das Jahr der Abschreibung, nicht in das der Anschaffung
    # und nicht in das des Laufs.
    assert f"/{2026}/" in lauf.original_datei


def test_die_buchung_zeigt_auf_den_eigenbeleg_nicht_auf_das_anlagegut(db, mandant, laptop):
    """Der Kern des Befunds. Vorher stand hier `beleg_id` des Anlageguts —
    die Eingangsrechnung des Anschaffungsjahres, die den Aufwand dieses
    Jahres nicht belegt, oder NULL."""
    benutzer_id, mandant_id = mandant
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()

    (lauf,) = _laeufe(db, mandant_id, 2026)
    assert lauf.beleg_id is not None, "Buchung ohne Beleg — GoBD-Mangel (§ 146 AO)"
    assert lauf.beleg_id == lauf.eigenbeleg_id

    anlagegut_beleg = db.execute(
        text("SELECT beleg_id FROM anlagegut WHERE id = :id"), {"id": laptop}
    ).scalar()
    assert lauf.beleg_id != anlagegut_beleg


def test_jedes_jahr_bekommt_seinen_eigenen_beleg(db, mandant, laptop):
    """Ein Beleg fuer alle Jahre waere derselbe Fehler in klein: Das Dokument
    belegt einen Betrag, und der ist je Jahr ein anderer."""
    benutzer_id, mandant_id = mandant
    for jahr in (2026, 2027):
        anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=jahr)
        db.commit()

    (erst,) = _laeufe(db, mandant_id, 2026)
    (zweit,) = _laeufe(db, mandant_id, 2027)
    assert erst.eigenbeleg_id != zweit.eigenbeleg_id
    # Und die Betraege sind wirklich verschieden — vier Monate gegen zwoelf.
    assert (erst.monate, zweit.monate) == (4, 12)
    assert Decimal(erst.betrag) != Decimal(zweit.betrag)


# ---------------------------------------------------------------------------
# Was auf dem Beleg steht
# ---------------------------------------------------------------------------
def _beleg_pdf(**abweichend) -> bytes:
    daten = {
        "mandant_name": "Muster GmbH",
        "jahr": 2026,
        "buchungsdatum": "2026-12-31",
        "buchungstext": "AfA 2026 - Inv. 1 Laptop Dell Latitude",
        "inventarnummer": "1",
        "bezeichnung": "Laptop Dell Latitude",
        "anschaffungsdatum": "2026-09-15",
        "ak_netto": "1200.00",
        "nutzungsdauer_jahre": 3,
        "methode_bezeichnung": "Linear",
        "rechtsgrundlage": "§ 7 Abs. 1 EStG",
        "monate": 4,
        "betrag": "133.33",
        "restbuchwert_danach": "1066.67",
        "soll_konto": "4830",
        "soll_bezeichnung": "Abschreibungen auf Sachanlagen",
        "haben_konto": "0420",
        "haben_bezeichnung": "Büroeinrichtung",
        "methode_verifiziert": True,
    }
    daten.update(abweichend)
    return berichte.eigenbeleg_afa(berichte.EigenbelegAfaDaten(**daten))


def test_der_beleg_ist_ein_pdf():
    """`eigenbeleg_ablegen` weist alles ab, was nicht mit %PDF- beginnt —
    ein Eigenbeleg, den niemand oeffnen kann, ist kein Beleg."""
    pdf = _beleg_pdf()
    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 1000


def test_der_beleg_traegt_die_zeitanteilige_kuerzung():
    """Ohne die Monate ist der Betrag auf dem Beleg nicht nachrechenbar —
    und § 7 Abs. 1 S. 4 EStG ist genau die Stelle, an der nachgerechnet wird.
    """
    text_im_pdf = _pdf_text(_beleg_pdf())
    assert "4 von 12" in text_im_pdf
    assert "133,33" in text_im_pdf
    assert "Laptop Dell Latitude" in text_im_pdf
    assert "7" in text_im_pdf and "EStG" in text_im_pdf


def test_der_beleg_nennt_den_vorbehalt_bei_ungepruefter_methode():
    """Ein Beleg sieht amtlich aus. Genau das macht eine ungepruefte
    Nutzungsdauer darauf gefaehrlich."""
    mit = _pdf_text(_beleg_pdf(methode_verifiziert=False))
    ohne = _pdf_text(_beleg_pdf(methode_verifiziert=True))
    assert "AfA-Tabelle" in mit
    assert "AfA-Tabelle" not in ohne


def _pdf_text(roh: bytes) -> str:
    from pypdf import PdfReader
    from io import BytesIO

    return "\n".join(seite.extract_text() or "" for seite in PdfReader(BytesIO(roh)).pages)


# ---------------------------------------------------------------------------
# Die Datenbank laesst einen Lauf ohne Beleg nicht mehr zu
# ---------------------------------------------------------------------------
def test_ein_lauf_ohne_eigenbeleg_wird_abgewiesen(db, mandant, laptop):
    """`ck_afa_lauf_eigenbeleg` steht auf NOT VALID: Die Altzeilen bleiben,
    wie sie sind, aber jede neue muss ihren Beleg mitbringen. Ohne diese
    Pruefung waere der Zwang eine Verabredung im Dienst — und der naechste
    Aufrufer koennte daran vorbei."""
    benutzer_id, mandant_id = mandant
    anl.afa_buchen(db, mandant_id=mandant_id, benutzer_id=benutzer_id, jahr=2026)
    db.commit()
    (lauf,) = _laeufe(db, mandant_id, 2026)

    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO afa_lauf (anlagegut_id, jahr, betrag, monate, buchung_id)"
                " VALUES (:a, 2099, 1.00, 12, :bu)"
            ),
            {"a": laptop, "bu": lauf.buchung_id},
        )
    db.rollback()


def test_die_altzeilen_bleiben_unangetastet(db):
    """Die Gegenprobe zu NOT VALID: Haette die Migration die Bedingung scharf
    gestellt, waere sie an den Altzeilen gescheitert — oder haette sie
    stillschweigend mit einem heute erzeugten Beleg versehen, der eine
    Buchung von damals belegen soll."""
    ohne = db.execute(
        text("SELECT count(*) FROM afa_lauf WHERE eigenbeleg_id IS NULL")
    ).scalar()
    assert ohne > 0, (
        "Keine Altzeilen mehr vorhanden — dann kann ck_afa_lauf_eigenbeleg "
        "mit VALIDATE CONSTRAINT scharf gestellt werden, siehe Migration 0028."
    )
    nicht_validiert = db.execute(
        text(
            "SELECT NOT convalidated FROM pg_constraint"
            " WHERE conname = 'ck_afa_lauf_eigenbeleg'"
        )
    ).scalar()
    assert nicht_validiert is True

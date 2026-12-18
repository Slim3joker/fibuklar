"""Einblick-Seite (EINBLICK-01): dieselben Zahlen wie die Anlage EÜR,
aufgeteilt nach Einnahmeart, Kostenart, Umsatzsteuer-Strom und Monat.

Der wichtigste Test ist der erste: Eine Grafik, deren Summen von der Anlage
EÜR abweichen, waere schlimmer als keine Grafik.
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
from app.services import buchen as buch  # noqa: E402
from app.services import einblick  # noqa: E402
from app.services import eur  # noqa: E402
from app.services import storno  # noqa: E402

NULL = Decimal("0.00")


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
    email = f"einblick-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "Einblick-Test", None, 2025)
    db.commit()
    return benutzer_id, mandant_id


def _buche(db, mandant, *, soll, haben, brutto, schluessel="0", monat=6, tag=15,
           text_="Test"):
    benutzer_id, mandant_id = mandant
    return buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=soll,
        haben_konto=haben,
        brutto=Decimal(brutto),
        steuerschluessel=schluessel,
        datum=date(2025, monat, tag),
        buchungstext=text_,
    )


def _eur_summen(a):
    ein = sum((z.betrag for z in a.zeilen
               if z.block == "BETRIEBSEINNAHMEN" and not z.ist_summe), NULL)
    aus = sum((z.betrag for z in a.zeilen
               if z.block == "BETRIEBSAUSGABEN" and not z.ist_summe), NULL)
    return ein, aus


def _gemischtes_jahr(db, mandant):
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190.00", schluessel="3",
           monat=2, text_="Honorar")
    _buche(db, mandant, soll="1200", haben="8400", brutto="595.00", schluessel="3",
           monat=7, text_="Honorar")
    _buche(db, mandant, soll="4930", haben="1200", brutto="119.00", schluessel="9",
           monat=3, text_="Bürobedarf")
    _buche(db, mandant, soll="4210", haben="1200", brutto="400.00", monat=4,
           text_="Miete")
    _buche(db, mandant, soll="1780", haben="1200", brutto="100.00", monat=5,
           text_="USt-Vorauszahlung")
    db.commit()


def test_summen_gleich_anlage_eur(db, mandant):
    _, m = mandant
    _gemischtes_jahr(db, mandant)
    a = eur.berechnen(db, mandant_id=m, jahr=2025)
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    ein, aus = _eur_summen(a)
    assert e.einnahmen == ein
    assert e.ausgaben == aus
    assert e.ergebnis == a.gewinn


def test_stroeme_summieren_auf_eur(db, mandant):
    _, m = mandant
    _gemischtes_jahr(db, mandant)
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert sum((s.betrag for s in e.quellen), NULL) + e.umsatzsteuer_ein == e.einnahmen
    assert sum((s.betrag for s in e.kostenarten), NULL) + e.umsatzsteuer_aus == e.ausgaben


def test_monate_summieren_auf_jahr(db, mandant):
    _, m = mandant
    _gemischtes_jahr(db, mandant)
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert len(e.monate) == 12
    assert sum((x.einnahmen for x in e.monate), NULL) == e.einnahmen
    assert sum((x.ausgaben for x in e.monate), NULL) == e.ausgaben
    assert e.monate[-1].ergebnis_kumuliert == e.ergebnis
    assert e.monate[1].einnahmen == Decimal("1190.00")  # Februar inkl. USt


def test_storno_zaehlt_im_monat_der_originalbuchung(db, mandant):
    benutzer_id, m = mandant
    b = _buche(db, mandant, soll="4930", haben="1200", brutto="500.00", monat=3,
               text_="falsch")
    db.commit()
    buchung_id = getattr(b, "buchung_id", b)
    storno.stornieren(db, mandant_id=m, benutzer_id=benutzer_id,
                      buchung_id=buchung_id, grund="Test")
    db.commit()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert all(x.ausgaben == NULL for x in e.monate)
    assert e.ausgaben == NULL


def test_umsatzsteuer_ist_eigener_strom(db, mandant):
    _, m = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1190.00", schluessel="3",
           monat=2)
    db.commit()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert e.umsatzsteuer_ein == Decimal("190.00")
    assert not any("msatzsteuer" in s.bezeichnung for s in e.quellen)
    assert sum((s.betrag for s in e.quellen), NULL) == Decimal("1000.00")


def test_verlustjahr(db, mandant):
    _, m = mandant
    _buche(db, mandant, soll="4210", haben="1200", brutto="800.00", monat=1)
    db.commit()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert e.ergebnis == Decimal("-800.00")
    assert e.einnahmen == NULL


def test_nicht_abziehbar_nur_als_hinweis(db, mandant):
    _, m = mandant
    _buche(db, mandant, soll="4654", haben="1200", brutto="30.00", monat=6,
           text_="Bewirtung nicht abziehbar")
    _buche(db, mandant, soll="4650", haben="1200", brutto="70.00", monat=6,
           text_="Bewirtung abziehbar")
    db.commit()
    a = eur.berechnen(db, mandant_id=m, jahr=2025)
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    _, aus = _eur_summen(a)
    assert e.ausgaben == aus
    assert e.nicht_abziehbar == Decimal("30.00")
    assert any("nicht abziehbar" in h.lower() for h in e.hinweise)


def test_kleine_stroeme_in_sonstiges(db, mandant):
    _, m = mandant
    _buche(db, mandant, soll="4210", haben="1200", brutto="10000.00", monat=1)
    _buche(db, mandant, soll="4930", haben="1200", brutto="10.00", monat=1)
    db.commit()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    namen = [s.bezeichnung for s in e.kostenarten]
    assert "Sonstiges" in namen
    assert sum((s.betrag for s in e.kostenarten), NULL) == e.ausgaben


def test_ohne_wirtschaftsjahr_valueerror(db, mandant):
    _, m = mandant
    with pytest.raises(ValueError):
        einblick.berechnen(db, mandant_id=m, jahr=1999)


def test_nichts_bleibt_unaufgeteilt_mit_storno_und_afa(db, mandant):
    """Fable-Review: Weicht `_detail` von den Formularzeilen ab, darf die
    Differenz nicht still als „Nicht aufgeteilt“ verschwinden."""
    benutzer_id, m = mandant
    _gemischtes_jahr(db, mandant)
    falsch = _buche(db, mandant, soll="1200", haben="8400", brutto="238.00",
                    schluessel="3", monat=8, text_="Honorar doppelt")
    _buche(db, mandant, soll="4830", haben="0420", brutto="250.00", monat=12,
           text_="AfA Büroausstattung")
    db.commit()
    storno.stornieren(db, mandant_id=m, benutzer_id=benutzer_id,
                      buchung_id=getattr(falsch, "buchung_id", falsch), grund="doppelt")
    db.commit()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    namen = {s.bezeichnung for s in [*e.quellen, *e.kostenarten]}
    assert einblick.REST not in namen

    wj = eur._wj_id(db, m, 2025)
    art, _ = eur.besteuerungsart(db, m, 2025)
    zeilen = eur._salden(db, mandant_id=m, wj=wj, jahr=2025, art=art)
    zeilen.update(eur._zahlungsstroeme(db, mandant_id=m, wj=wj, jahr=2025, art=art))
    detail: dict[str, Decimal] = {}
    for d in eur._detail(db, mandant_id=m, wj=wj, jahr=2025, art=art):
        detail[d.zeile] = detail.get(d.zeile, NULL) + d.betrag
    assert {k: v for k, v in detail.items() if v != NULL} == {k: v for k, v in zeilen.items() if v != NULL}


def test_zeichenwerte_ohne_negative_stroeme(db, mandant):
    """Fable-Review: Eine negative Kostenart (Erstattung größer als Aufwand)
    darf das Flussdiagramm nicht aus dem Gleichgewicht bringen."""
    _, m = mandant
    _buche(db, mandant, soll="4210", haben="1200", brutto="400.00", monat=2, text_="Miete")
    _buche(db, mandant, soll="1200", haben="4930", brutto="50.00", monat=3, text_="Erstattung")
    db.commit()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert any(s.betrag < 0 for s in e.kostenarten)
    assert all(s.betrag > 0 for s in e.kostenarten_zeichnen)
    assert sum((s.betrag for s in e.kostenarten_zeichnen), NULL) == sum((s.betrag for s in e.kostenarten), NULL)


def test_anteil_bleibt_vom_server(db, mandant):
    _, m = mandant
    _buche(db, mandant, soll="1200", haben="8400", brutto="1000.00", monat=2)
    _buche(db, mandant, soll="4210", haben="1200", brutto="600.00", monat=2)
    db.commit()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert e.anteil_bleibt == Decimal("0.40")


def test_kostenarten_tragen_lesbare_namen(db, mandant):
    """Auf dem Server zeigte sich „WARENEINSATZ“ statt des Namens der BWA-Gruppe."""
    _, m = mandant
    _buche(db, mandant, soll="4210", haben="1200", brutto="400.00", monat=2, text_="Miete")
    db.commit()
    erwartet = db.execute(
        text(
            "SELECT g.bezeichnung FROM konto k JOIN bwa_gruppe g ON g.schluessel = k.bwa_position"
            " WHERE k.nummer = '4210' AND k.mandant_id IS NULL"
        )
    ).scalar_one()
    e = einblick.berechnen(db, mandant_id=m, jahr=2025)
    assert [s.bezeichnung for s in e.kostenarten] == [erwartet]

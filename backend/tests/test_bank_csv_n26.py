"""N26-Export wird ohne Handarbeit gelesen (Profil aus echter Datei, 05.11.2026).

Die Beispielzeilen stammen aus dem echten Export, Namen und IBAN sind
ersetzt. Geprueft wird vor allem das, was die allgemeine Erkennung falsch
gemacht haette: Betrag aus „Amount (EUR)“, Waehrung bleibt EUR.
"""
from decimal import Decimal

from app.services import bank_csv

KOPF = (
    '"Booking Date","Value Date","Partner Name","Partner Iban",Type,'
    '"Payment Reference","Account Name","Amount (EUR)","Original Amount",'
    '"Original Currency","Exchange Rate"\n'
)
DATEI = (
    KOPF
    + '2026-10-08,2026-10-07,P.KURSPORTAL.COM/XXXXX,,Presentment,,Hauptkonto,-89.40,100.00,USD,0.8940000000\n'
    + '2026-10-13,2026-10-13,P.KURSPORTAL.COM/XXXXX,,"Presentment Refund",,Hauptkonto,89.50,100.00,USD,0.8950000000\n'
    + '2026-10-07,2026-10-07,"Max Muster",DE00000000000000000000,"Credit Transfer",,Hauptkonto,600.00,,,\n'
    + '2026-10-01,2026-10-01,"Rundfunk",DE00000000000000000001,"Direct Debit","Beitragsnr. 1",Hauptkonto,-55.08,,,\n'
).encode("utf-8-sig")


def test_n26_wird_ohne_handarbeit_erkannt():
    a = bank_csv.analysieren(DATEI)
    assert a.fehler == []
    assert a.zuordnung["buchungstag"] == "Booking Date"
    assert a.zuordnung["betrag"] == "Amount (EUR)"
    assert a.zuordnung["waehrung"] is None


def test_auslandsumsatz_bleibt_euro_mit_euro_betrag():
    zeilen, fehler, _, _ = bank_csv.alle_zeilen(
        DATEI, bank_csv.analysieren(DATEI).zuordnung
    )
    assert fehler == []
    kurs = zeilen[0]
    assert kurs.waehrung == "EUR"          # nicht USD
    assert kurs.betrag == Decimal("-89.40")


def test_vorzeichen_und_gegenpartei():
    zeilen, _, _, _ = bank_csv.alle_zeilen(
        DATEI, bank_csv.analysieren(DATEI).zuordnung
    )
    assert [z.betrag for z in zeilen] == [
        Decimal("-89.40"), Decimal("89.50"), Decimal("600.00"), Decimal("-55.08"),
    ]
    assert zeilen[2].gegenpartei == "Max Muster"
    assert zeilen[3].verwendungszweck == "Beitragsnr. 1"


def test_fremde_kopfzeile_nutzt_weiter_die_allgemeine_erkennung():
    deutsch = "Buchungstag;Betrag;Verwendungszweck\n01.10.2026;1,00;x\n".encode()
    assert bank_csv.analysieren(deutsch).zuordnung["betrag"] == "Betrag"

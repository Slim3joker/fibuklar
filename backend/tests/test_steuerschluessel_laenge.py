"""SCHLUESSEL-LAENGE-01: /api/buchung nimmt auch die langen FK-Schluessel an.

Am 07.12.2026 scheiterte die Dreamina-Buchung, weil die Eingabe den
Steuerschluessel auf 5 Zeichen begrenzte. Die eigenen Schluessel fuer
Reverse Charge und Kleinunternehmer (z. B. ``FK-RC-AUSL-19``,
``FK-RC-KU-EU-19``) sind bis zu 14 Zeichen lang. Die Agent-Schnittstelle
erlaubte schon 20; Buchungsmaske und Kurzform ziehen jetzt gleich.
Die Spalte in der Datenbank ist TEXT, ob der Schluessel existiert,
prueft weiterhin der Buchungsdienst.
"""

import pytest
from pydantic import ValidationError

from app.api.buchen import BuchungsKopf, ZeilenEingabe

LANGE_SCHLUESSEL = ["FK-RC-AUSL-19", "FK-RC-KU-EU-19", "FK-RC-KU-EU-7"]


@pytest.mark.parametrize("schluessel", LANGE_SCHLUESSEL)
def test_zeile_nimmt_langen_schluessel_an(schluessel):
    zeile = ZeilenEingabe(
        konto="4806", soll_haben="S", betrag="309,99", steuerschluessel=schluessel
    )
    assert zeile.steuerschluessel == schluessel


@pytest.mark.parametrize("schluessel", LANGE_SCHLUESSEL)
def test_kurzform_nimmt_langen_schluessel_an(schluessel):
    kopf = BuchungsKopf(
        datum="2026-09-10",
        soll_konto="4806",
        haben_konto="1590",
        betrag="309,99",
        steuerschluessel=schluessel,
    )
    assert kopf.steuerschluessel == schluessel


def test_unsinnig_langer_schluessel_wird_weiter_abgelehnt():
    with pytest.raises(ValidationError):
        ZeilenEingabe(
            konto="4806", soll_haben="S", betrag="1,00", steuerschluessel="X" * 21
        )

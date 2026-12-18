"""Tests der Steueraufteilung.

Der wichtigste Test dieser Datei ist test_geht_bei_jedem_betrag_auf: Er prueft
mit hunderten zufaelligen Betraegen, dass Soll und Haben immer exakt gleich
sind. Genau dort entstehen Rundungsfehler, und ein Rundungsfehler in einer
Buchhaltung ist kein Schoenheitsfehler, sondern ein GoBD-Verstoss.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.services.steuerlogik import (
    Erfassungszeile,
    Position,
    SteuerFehler,
    Steuerschluessel,
    buchungssatz,
    positionen_aus_zeilen,
    pruefe_ausgeglichen,
    steuer_aus_brutto,
)

VST19 = Steuerschluessel(
    schluessel="9",
    bezeichnung="Abziehbare Vorsteuer 19 %",
    art="VST",
    steuersatz=Decimal("19.00"),
    konto_steuer="1576",
    konto_gegen=None,
    vorsteuerabzug=True,
    verifiziert=True,
)
VST7 = Steuerschluessel(
    schluessel="8",
    bezeichnung="Abziehbare Vorsteuer 7 %",
    art="VST",
    steuersatz=Decimal("7.00"),
    konto_steuer="1571",
    konto_gegen=None,
    vorsteuerabzug=True,
    verifiziert=True,
)
UST19 = Steuerschluessel(
    schluessel="3",
    bezeichnung="Umsatzsteuer 19 %",
    art="UST",
    steuersatz=Decimal("19.00"),
    konto_steuer="1776",
    konto_gegen=None,
    vorsteuerabzug=True,
    verifiziert=True,
)
OHNE = Steuerschluessel(
    schluessel="0",
    bezeichnung="Ohne Umsatzsteuer",
    art="OHNE",
    steuersatz=None,
    konto_steuer=None,
    konto_gegen=None,
    vorsteuerabzug=True,
    verifiziert=True,
)


def summen(positionen: list[Position]) -> tuple[Decimal, Decimal]:
    soll = sum((p.betrag for p in positionen if p.soll_haben == "S"), Decimal("0.00"))
    haben = sum((p.betrag for p in positionen if p.soll_haben == "H"), Decimal("0.00"))
    return soll, haben


# ---------------------------------------------------------------------------
# Der Standardfall
# ---------------------------------------------------------------------------
def test_vorsteuer_19_prozent():
    """119,00 EUR Aufwand ueber die Bank: 100,00 Aufwand, 19,00 Vorsteuer."""
    p = buchungssatz(
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"), schluessel=VST19
    )
    assert len(p) == 3
    assert (p[0].konto_nr, p[0].soll_haben, p[0].betrag) == ("4980", "S", Decimal("100.00"))
    assert (p[1].konto_nr, p[1].soll_haben, p[1].betrag) == ("1576", "S", Decimal("19.00"))
    assert (p[2].konto_nr, p[2].soll_haben, p[2].betrag) == ("1200", "H", Decimal("119.00"))
    pruefe_ausgeglichen(p)


def test_vorsteuer_7_prozent():
    """107,00 EUR: 100,00 Aufwand, 7,00 Vorsteuer auf Konto 1571 — nicht 1576."""
    p = buchungssatz(
        soll_konto="4930", haben_konto="1200", brutto=Decimal("107.00"), schluessel=VST7
    )
    assert p[0].betrag == Decimal("100.00")
    assert p[1].konto_nr == "1571", "7 % muss auf das 7-%-Konto, nicht auf 1576"
    assert p[1].betrag == Decimal("7.00")
    pruefe_ausgeglichen(p)


def test_umsatzsteuer_dreht_soll_und_haben():
    """Bei Erloesen liegt der Bruttobetrag im Soll (Bank), Erloes und Steuer im Haben."""
    p = buchungssatz(
        soll_konto="1200", haben_konto="8400", brutto=Decimal("119.00"), schluessel=UST19
    )
    assert (p[0].konto_nr, p[0].soll_haben, p[0].betrag) == ("1200", "S", Decimal("119.00"))
    assert (p[1].konto_nr, p[1].soll_haben, p[1].betrag) == ("8400", "H", Decimal("100.00"))
    assert (p[2].konto_nr, p[2].soll_haben, p[2].betrag) == ("1776", "H", Decimal("19.00"))
    pruefe_ausgeglichen(p)


def test_ohne_steuer_bleibt_einfacher_buchungssatz():
    p = buchungssatz(
        soll_konto="1200", haben_konto="1000", brutto=Decimal("500.00"), schluessel=OHNE
    )
    assert len(p) == 2
    pruefe_ausgeglichen(p)


# ---------------------------------------------------------------------------
# Rundung — hier liegt der eigentliche Fallstrick
# ---------------------------------------------------------------------------
def test_der_fall_der_getrennte_rundung_zerlegt():
    """1.000,01 EUR bei 19 %.

    Wer Netto und Steuer getrennt rechnet und einzeln rundet, landet bei
    840,34 + 159,66 = 1.000,00 — ein Cent fehlt, und der Datenbank-Trigger
    weist die Buchung zu Recht zurueck.
    """
    p = buchungssatz(
        soll_konto="4980", haben_konto="1200", brutto=Decimal("1000.01"), schluessel=VST19
    )
    soll, haben = summen(p)
    assert soll == haben == Decimal("1000.01")
    assert p[0].betrag + p[1].betrag == Decimal("1000.01")


def test_kaufmaennische_rundung_nicht_bankers_rounding():
    """Python rundet 0,5 standardmaessig zur geraden Zahl. Im Steuerrecht wird
    kaufmaennisch gerundet — 0,005 EUR werden zu 0,01 EUR aufgerundet."""
    # 0,53 EUR bei 19 % ergibt roh 0,08462... -> 0,08
    assert steuer_aus_brutto(Decimal("0.53"), Decimal("19")) == Decimal("0.08")
    # Ein Betrag, der genau auf der halben Cent-Grenze landet
    assert steuer_aus_brutto(Decimal("3.13"), Decimal("19")) == Decimal("0.50")


def test_ein_cent_erzeugt_keine_negative_position():
    p = buchungssatz(
        soll_konto="4980", haben_konto="1200", brutto=Decimal("0.01"), schluessel=VST19
    )
    assert all(pos.betrag >= 0 for pos in p)
    soll, haben = summen(p)
    assert soll == haben


@settings(max_examples=400, deadline=None)
@given(
    cent=st.integers(min_value=1, max_value=50_000_00),
    schluessel=st.sampled_from([VST19, VST7, UST19]),
)
def test_geht_bei_jedem_betrag_auf(cent: int, schluessel: Steuerschluessel):
    """Der wichtigste Test: Soll gleich Haben, bei jedem Betrag von einem Cent
    bis 500.000 EUR und jedem Steuersatz."""
    brutto = (Decimal(cent) / Decimal(100)).quantize(Decimal("0.01"))
    p = buchungssatz(
        soll_konto="4980", haben_konto="1200", brutto=brutto, schluessel=schluessel
    )
    soll, haben = summen(p)
    assert soll == haben, f"{brutto} mit {schluessel.schluessel}: {soll} != {haben}"
    assert soll == brutto
    # Kein Betrag darf mehr als zwei Nachkommastellen haben
    for pos in p:
        assert pos.betrag == pos.betrag.quantize(Decimal("0.01"))


# ---------------------------------------------------------------------------
# Fehlerfaelle
# ---------------------------------------------------------------------------
def test_betrag_null_wird_abgelehnt():
    with pytest.raises(SteuerFehler):
        buchungssatz(
            soll_konto="4980", haben_konto="1200", brutto=Decimal("0.00"), schluessel=VST19
        )


def test_negativer_betrag_wird_abgelehnt():
    """Eine Minusbuchung ist keine Korrektur — dafuer gibt es das Storno."""
    with pytest.raises(SteuerFehler):
        buchungssatz(
            soll_konto="4980", haben_konto="1200", brutto=Decimal("-50.00"), schluessel=VST19
        )


def test_steuerschluessel_ohne_konto_wird_abgelehnt():
    kaputt = Steuerschluessel(
        schluessel="X", bezeichnung="kaputt", art="VST", steuersatz=Decimal("19.00"),
        konto_steuer=None, konto_gegen=None, vorsteuerabzug=True, verifiziert=False,
    )
    with pytest.raises(SteuerFehler, match="Steuerkonto"):
        buchungssatz(
            soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"), schluessel=kaputt
        )


def test_unausgeglichener_satz_wird_erkannt():
    schief = [
        Position(1, "4980", "S", Decimal("100.00")),
        Position(2, "1200", "H", Decimal("90.00")),
    ]
    with pytest.raises(SteuerFehler, match="geht nicht auf"):
        pruefe_ausgeglichen(schief)


# ---------------------------------------------------------------------------
# n Erfassungszeilen (S1.2)
#
# Der Grund, warum es diese Zerlegung gibt: Solange nur ein Kontenpaar
# erfassbar war, liess sich weder eine Rechnung mit zwei Steuersaetzen buchen
# noch der Bewirtungsbeleg aus SPEC § 7 — obwohl das Datenmodell beides seit
# der ersten Migration kann.
# ---------------------------------------------------------------------------
def test_bewirtung_aus_spec_paragraph_7_ist_ein_buchungssatz():
    """Das Vorzeigebeispiel des Produkts, jetzt aus der Erfassung heraus.

    70 % abziehbar, 30 % nicht — die Vorsteuer ist trotzdem ungeteilt
    abziehbar (§ 15 Abs. 1a UStG nimmt sie von der Kuerzung aus) und steht
    deshalb als EINE Zeile im Satz.
    """
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4650", "S", Decimal("83.30"), VST19),
            Erfassungszeile("4654", "S", Decimal("35.70"), VST19),
            Erfassungszeile("1200", "H", Decimal("119.00"), None),
        ]
    )
    pruefe_ausgeglichen(p)
    assert len(p) == 4, "Vier Kontozeilen wie in SPEC § 7, nicht fuenf"
    assert [(x.konto_nr, x.soll_haben, x.betrag) for x in p] == [
        ("4650", "S", Decimal("70.00")),
        ("1576", "S", Decimal("19.00")),
        ("4654", "S", Decimal("30.00")),
        ("1200", "H", Decimal("119.00")),
    ]
    # Die Steuer je Zeile bleibt trotz Zusammenfassen nachvollziehbar.
    assert p[0].steuerbetrag == Decimal("13.30")
    assert p[2].steuerbetrag == Decimal("5.70")
    assert p[0].steuerbetrag + p[2].steuerbetrag == p[1].betrag


def test_zwei_steuersaetze_in_einer_buchung():
    """Buerobedarf mit 19 % und ein Fachbuch mit 7 % auf einer Rechnung.

    Der Fall, an dem der einfache Buchungssatz scheitert: Ein Kopf kann nur
    einen Steuerschluessel tragen, eine Rechnung aber zwei Saetze.
    """
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4930", "S", Decimal("119.00"), VST19),
            Erfassungszeile("4940", "S", Decimal("107.00"), VST7),
            Erfassungszeile("1200", "H", Decimal("226.00"), None),
        ]
    )
    pruefe_ausgeglichen(p)
    steuerkonten = {x.konto_nr: x.betrag for x in p if x.konto_nr in ("1576", "1571")}
    assert steuerkonten == {"1576": Decimal("19.00"), "1571": Decimal("7.00")}, (
        "7 % gehoert auf 1571, 19 % auf 1576 — die Verwechslung dieser beiden "
        "Konten war der schwerste Befund des Spec-Reviews"
    )


def test_verschiedene_saetze_werden_nicht_zusammengefasst():
    """Zusammengefasst wird nur, was Konto, Seite UND Satz teilt."""
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4930", "S", Decimal("119.00"), VST19),
            Erfassungszeile("4940", "S", Decimal("107.00"), VST7),
            Erfassungszeile("1200", "H", Decimal("226.00"), None),
        ]
    )
    assert len([x for x in p if x.konto_nr in ("1576", "1571")]) == 2


def test_ein_cent_erzeugt_keine_position_ueber_null():
    """Der Datenbank-CHECK verlangt betrag > 0.

    0,01 EUR bei 19 % ergeben rechnerisch 0,00 EUR Steuer. Eine Steuerposition
    darueber waere kein Rundungsfehler, sondern ein roher Datenbankfehler beim
    Speichern.
    """
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4980", "S", Decimal("0.01"), VST19),
            Erfassungszeile("1200", "H", Decimal("0.01"), None),
        ]
    )
    pruefe_ausgeglichen(p)
    assert all(x.betrag > 0 for x in p), "Keine Position darf 0,00 EUR betragen"
    assert len(p) == 2


def test_positionsnummern_sind_luecklos():
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4650", "S", Decimal("83.30"), VST19),
            Erfassungszeile("4654", "S", Decimal("35.70"), VST19),
            Erfassungszeile("1200", "H", Decimal("119.00"), None),
        ]
    )
    assert [x.position_nr for x in p] == [1, 2, 3, 4], (
        "UNIQUE (buchung_id, position_nr) verlangt eine luecklose Nummerierung"
    )


def test_erzeugte_steuerposition_kennt_keine_erfassungszeile():
    """Der Hint gehoert an die Zeile, die der Mensch eingegeben hat."""
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4980", "S", Decimal("119.00"), VST19),
            Erfassungszeile("1200", "H", Decimal("119.00"), None),
        ]
    )
    nach_konto = {x.konto_nr: x.zeile_nr for x in p}
    assert nach_konto["4980"] == 0
    assert nach_konto["1200"] == 1
    assert nach_konto["1576"] is None


def test_unbekannte_seite_wird_abgelehnt():
    with pytest.raises(SteuerFehler, match="Buchungsseite"):
        positionen_aus_zeilen([Erfassungszeile("4980", "X", Decimal("10.00"), None)])


def test_leere_zeilenliste_wird_abgelehnt():
    with pytest.raises(SteuerFehler, match="mindestens eine Zeile"):
        positionen_aus_zeilen([])


def test_kurzform_ist_der_sonderfall_mit_zwei_zeilen():
    """buchungssatz() darf nichts anderes rechnen als positionen_aus_zeilen().

    Zwei Rechenwege fuer denselben Fall laufen auseinander, ohne dass es
    jemandem auffaellt — deshalb ist die Kurzform nur noch eine Umrechnung.
    """
    kurz = buchungssatz(
        soll_konto="4980", haben_konto="1200", brutto=Decimal("119.00"), schluessel=VST19
    )
    lang = positionen_aus_zeilen(
        [
            Erfassungszeile("4980", "S", Decimal("119.00"), VST19),
            Erfassungszeile("1200", "H", Decimal("119.00"), None),
        ]
    )
    def vergleich(ps):
        return [
            (x.position_nr, x.konto_nr, x.soll_haben, x.betrag, x.steuerschluessel, x.steuerbetrag)
            for x in ps
        ]

    assert vergleich(kurz) == vergleich(lang)


# ---------------------------------------------------------------------------
# Rundungsdrift bei Splitbuchungen — der Test, den CLAUDE.md ausdruecklich
# verlangt. Bei einer einzigen Zeile kann sich nichts summieren; erst wenn
# mehrere Zeilen einzeln gerundet werden, entsteht Drift.
# ---------------------------------------------------------------------------
@settings(max_examples=300, deadline=None)
@given(
    betraege=st.lists(
        st.tuples(
            st.integers(min_value=1, max_value=2_000_000),
            st.sampled_from([VST19, VST7, OHNE]),
        ),
        min_size=2,
        max_size=8,
    )
)
def test_splitbuchung_geht_bei_beliebig_vielen_zeilen_auf(betraege):
    """n Aufwandszeilen gegen ein Bankkonto: Soll bleibt exakt gleich Haben.

    Der Ausgleich ist kein Zufall, sondern eine Eigenschaft der Zerlegung:
    Je Zeile gilt netto + steuer = brutto, weil das Netto als Differenz
    gebildet wird. Die Summe der Bruttobetraege ist damit zwangslaeufig die
    Gegenbuchung — unabhaengig davon, wie oft gerundet wurde.
    """
    zeilen = []
    summe = Decimal("0.00")
    for i, (cent, schluessel) in enumerate(betraege):
        brutto = (Decimal(cent) / Decimal(100)).quantize(Decimal("0.01"))
        zeilen.append(Erfassungszeile(f"49{30 + i}", "S", brutto, schluessel))
        summe += brutto
    zeilen.append(Erfassungszeile("1200", "H", summe, None))

    p = positionen_aus_zeilen(zeilen)
    pruefe_ausgeglichen(p)

    soll, haben = summen(p)
    assert soll == haben == summe
    for pos in p:
        assert pos.betrag > 0, "CHECK (betrag > 0) darf nie verletzt werden"
        assert pos.betrag == pos.betrag.quantize(Decimal("0.01"))


@settings(max_examples=300, deadline=None)
@given(
    cent=st.integers(min_value=2, max_value=5_000_000),
    schluessel=st.sampled_from([VST19, VST7, UST19]),
)
def test_steuerbetrag_bleibt_zum_satz_konsistent(cent, schluessel):
    """Der festgehaltene Steuerbetrag muss zum Satz passen — sonst stimmt die
    Umsatzsteuer-Voranmeldung nicht, die genau dieses Feld summiert."""
    brutto = (Decimal(cent) / Decimal(100)).quantize(Decimal("0.01"))
    seite = "H" if schluessel.art == "UST" else "S"
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4980", seite, brutto, schluessel),
            Erfassungszeile("1200", "S" if seite == "H" else "H", brutto, None),
        ]
    )
    basis = next(x for x in p if x.konto_nr == "4980")
    erwartet = steuer_aus_brutto(brutto, schluessel.steuersatz)
    assert basis.steuerbetrag == erwartet
    assert basis.betrag + erwartet == brutto, "netto + steuer muss brutto ergeben"


def test_unausgeglichene_zeilen_werden_erkannt():
    """Die Zerlegung selbst laesst den Satz zu — erst pruefe_ausgeglichen
    weist ihn zurueck. Die Vorschau braucht genau diesen Zwischenzustand."""
    p = positionen_aus_zeilen(
        [
            Erfassungszeile("4980", "S", Decimal("119.00"), VST19),
            Erfassungszeile("1200", "H", Decimal("100.00"), None),
        ]
    )
    with pytest.raises(SteuerFehler, match="geht nicht auf"):
        pruefe_ausgeglichen(p)

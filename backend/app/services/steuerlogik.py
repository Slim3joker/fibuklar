"""Aus Erfassungszeilen die Kontozeilen eines Buchungssatzes erzeugen.

Der Nutzer gibt **n Zeilen** ein — je Zeile ein Konto, eine Seite (Soll oder
Haben), ein Bruttobetrag und ein Steuerschluessel. Daraus entstehen die
Positionen: aus einer Vorsteuerzeile werden zwei (netto plus Steuer), aus einer
Zeile ohne Steuerbezug bleibt eine.

Der einfache Buchungssatz — ein Sollkonto gegen ein Habenkonto — ist damit der
Sonderfall mit genau zwei Erfassungszeilen und kein eigener Rechenweg mehr.
Das ist keine Kosmetik: Solange nur ein Kontenpaar erfassbar war, liess sich
weder eine Rechnung mit 19 % und 7 % buchen noch der Bewirtungsbeleg aus
SPEC § 7, obwohl das Datenmodell beides seit der ersten Migration kann.

Die zentrale Regel dieser Datei: **Es wird immer vom Bruttobetrag ausgegangen,
und der Steuerbetrag ergibt sich als Differenz.** Nicht umgekehrt.

Warum das wichtig ist: Rechnet man Netto und Steuer getrennt aus und rundet
beide einzeln, gehen Soll und Haben auseinander. Bei 100,00 EUR brutto und 19 %
waere das
    netto = 100 / 1,19 = 84,0336...  ->  84,03
    steuer = 84,03 * 0,19 = 15,9657  ->  15,97
    Summe  = 100,00                       stimmt zufaellig
aber bei 1.000,01 EUR
    netto = 840,3445...  ->  840,34
    steuer = 840,34 * 0,19 = 159,6646  ->  159,66
    Summe  = 1.000,00                     ein Cent fehlt.
Der Datenbank-Trigger wuerde die Buchung zurueckweisen, und das zu Recht.

Deshalb: netto = brutto - steuer, wobei nur die Steuer gerundet wird.
Kaufmaennisch (ROUND_HALF_UP), nicht bankers rounding — Python rundet
standardmaessig 0,5 zur geraden Zahl, was im Steuerrecht nicht ueblich ist.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


class SteuerFehler(ValueError):
    pass


@dataclass(frozen=True)
class Position:
    """Eine Kontozeile des Buchungssatzes."""

    position_nr: int
    konto_nr: str
    soll_haben: str  # 'S' oder 'H'
    betrag: Decimal
    steuerschluessel: str | None = None
    steuersatz: Decimal | None = None
    steuerbetrag: Decimal | None = None

    # Aus welcher Erfassungszeile diese Position stammt (0-basiert).
    # None heisst: erzeugte Steuerposition, die keiner einzelnen Eingabezeile
    # entspricht. Das Feld wird NICHT gespeichert — die Tabelle
    # `buchungsposition` kennt es nicht. Es dient allein dazu, den Erklaer-Hint
    # der richtigen Eingabezeile zuzuordnen, statt ihn pauschal an Position 1
    # zu haengen (E_RECHNUNG.md § 91 verlangt ihn an jeder erfassten Zeile).
    zeile_nr: int | None = None


@dataclass(frozen=True)
class Erfassungszeile:
    """Eine Zeile so, wie ein Mensch sie eingibt.

    `brutto` ist bewusst der Bruttobetrag: Auf der Rechnung steht der
    Bruttobetrag, nicht der Nettobetrag. Wer den Nutzer netto eingeben liesse,
    verlagert das Herausrechnen der Steuer auf den Taschenrechner — und damit
    genau die Rundung, die dieses Modul zusammenhaelt.

    Bei `REVERSE_CHARGE` und `IG_ERWERB` ist der Rechnungsbetrag zugleich der
    Nettobetrag, weil der Leistende keine Steuer ausweist (§ 13b UStG,
    § 1a UStG). Das Feld heisst trotzdem `brutto`: Es ist immer der Betrag,
    der auf dem Beleg steht.
    """

    konto_nr: str
    soll_haben: str  # 'S' oder 'H'
    brutto: Decimal
    schluessel: Steuerschluessel | None = None


@dataclass(frozen=True)
class Steuerschluessel:
    """Die Angaben, die aus der Stammdatentabelle kommen."""

    schluessel: str
    bezeichnung: str
    art: str  # OHNE, UST, VST, STEUERFREI, REVERSE_CHARGE, IG_ERWERB
    steuersatz: Decimal | None
    konto_steuer: str | None
    konto_gegen: str | None
    vorsteuerabzug: bool
    verifiziert: bool

    # Auf welcher Seite der Umsatz steht: 'H' Ausgangsumsatz, 'S' Eingangsseite.
    # Stammt aus `steuerschluessel.ustva_richtung` (Migration 0031). Hier wird
    # sie nur fuer den EINEN Fall gebraucht, in dem der Buchungssatz sonst
    # nicht entscheiden kann, welche Seite den Schluessel traegt — siehe
    # `_kurzform_zeilen` in buchen.py. None heisst: wie bisher, beide Seiten.
    ustva_richtung: str | None = None


def steuer_aus_brutto(brutto: Decimal, satz: Decimal) -> Decimal:
    """Herausrechnen der enthaltenen Steuer aus einem Bruttobetrag.

    brutto * satz / (100 + satz), kaufmaennisch auf Cent gerundet.
    """
    if satz <= 0:
        return Decimal("0.00")
    roh = brutto * satz / (Decimal(100) + satz)
    return roh.quantize(CENT, rounding=ROUND_HALF_UP)


def _gegenseite(seite: str) -> str:
    return "H" if seite == "S" else "S"


def _zeile_zerlegen(zeile: Erfassungszeile, zeile_nr: int) -> list[Position]:
    """Eine Erfassungszeile in ihre Kontozeilen zerlegen.

    Die Regel ist fuer alle Steuerarten dieselbe: Der Nettobetrag bleibt auf
    der Seite, die der Nutzer gewaehlt hat, und die Steuer kommt auf dieselbe
    Seite dazu. Bei Vorsteuer stehen Aufwand und Vorsteuer im Soll, bei
    Umsatzsteuer Erloes und Steuer im Haben. Das Gegenkonto ist keine
    Eigenschaft dieser Zeile — es ist eine eigene Zeile.

    `position_nr` bleibt hier bei 0; durchnummeriert wird erst zum Schluss,
    wenn alle Zeilen zerlegt sind.
    """
    if zeile.soll_haben not in ("S", "H"):
        raise SteuerFehler(
            f"Unbekannte Buchungsseite {zeile.soll_haben!r}. Erlaubt sind S und H."
        )
    if zeile.brutto <= 0:
        raise SteuerFehler("Der Betrag muss groesser als null sein.")

    brutto = zeile.brutto.quantize(CENT, rounding=ROUND_HALF_UP)
    seite = zeile.soll_haben
    s = zeile.schluessel

    # Ohne Steuerbezug: eine einzige Kontozeile ueber den vollen Betrag.
    if s is None:
        return [Position(0, zeile.konto_nr, seite, brutto, zeile_nr=zeile_nr)]
    if s.art in {"OHNE", "STEUERFREI"} or not s.steuersatz:
        return [Position(0, zeile.konto_nr, seite, brutto, s.schluessel, zeile_nr=zeile_nr)]

    # Ein Steuerkonto braucht nur, wer die Steuer auch auf ein eigenes Konto
    # legt. Beim Reverse Charge OHNE Vorsteuerabzug (§ 19 UStG) ist die Steuer
    # kein Anspruch, sondern Aufwand — sie laeuft weiter unten bewusst auf das
    # Konto der Leistung selbst. Ein Steuerkonto zu verlangen, das dieser Fall
    # gar nicht benutzt, machte ihn unbuchbar.
    ohne_eigenes_steuerkonto = (
        s.art in {"REVERSE_CHARGE", "IG_ERWERB"} and not s.vorsteuerabzug
    )
    if not s.konto_steuer and not ohne_eigenes_steuerkonto:
        raise SteuerFehler(f"Steuerschluessel {s.schluessel} hat kein Steuerkonto hinterlegt.")

    satz = s.steuersatz

    if s.art in {"VST", "UST"}:
        steuer = steuer_aus_brutto(brutto, satz)
        netto = brutto - steuer  # bewusst als Differenz, siehe Modul-Docstring
        if netto <= 0:
            raise SteuerFehler(
                f"Bei {brutto} EUR und {satz} % bleibt kein Nettobetrag uebrig."
            )
        if steuer == 0:
            # 0,01 EUR bei 19 % ergeben rechnerisch 0,00 EUR Steuer. Eine
            # Steuerposition ueber 0,00 EUR verletzt CHECK (betrag > 0) und
            # kaeme als roher Datenbankfehler hoch. Der Betrag bleibt dann
            # ungeteilt — der Steuersatz wird trotzdem festgehalten, damit die
            # Zeile in der Auswertung nicht als steuerfrei durchgeht.
            return [
                Position(
                    0, zeile.konto_nr, seite, brutto, s.schluessel, satz,
                    Decimal("0.00"), zeile_nr,
                )
            ]
        return [
            Position(0, zeile.konto_nr, seite, netto, s.schluessel, satz, steuer, zeile_nr),
            Position(0, s.konto_steuer, seite, steuer, None, satz, None),
        ]

    if s.art in {"REVERSE_CHARGE", "IG_ERWERB"}:
        # Hier ist der Rechnungsbetrag der NETTObetrag: Der Leistende weist keine
        # Steuer aus, der Empfaenger schuldet sie (§ 13b UStG bzw. § 1a UStG).
        # Die Steuer entsteht zusaetzlich und wird gegen das Steuerkonto gebucht.
        # Das Gegenkonto wird nur gebraucht, wenn ueberhaupt Steuer entsteht.
        # Die AUSGANGSseite des § 13b (der Leistende, SKR03 8337) traegt Satz
        # 0,00: Dort schuldet der Empfaenger die Steuer, beim Leistenden
        # entsteht keine. Ohne diese Bedingung liesse sich dieser Fall gar
        # nicht buchen — er braeuchte ein Gegenkonto fuer einen Betrag, den es
        # nicht gibt. Der Lader prueft dieselbe Bedingung (`pruefe_zeile`);
        # hier war der Code strenger als die Stammdatenregel.
        if satz and satz > 0 and not s.konto_gegen:
            raise SteuerFehler(
                f"Steuerschluessel {s.schluessel} braucht ein Gegenkonto "
                "fuer die geschuldete Steuer."
            )
        steuer = (brutto * satz / Decimal(100)).quantize(CENT, rounding=ROUND_HALF_UP)
        positionen = [
            Position(0, zeile.konto_nr, seite, brutto, s.schluessel, satz, steuer, zeile_nr)
        ]
        if steuer > 0:
            # Mit Vorsteuerabzug heben sich geschuldete Steuer und Vorsteuer auf.
            # Ohne ihn — § 19 UStG — ist die Steuer echter Aufwand und erhoeht
            # die Zahllast (Befund UST-05); sie laeuft dann auf dasselbe Konto
            # wie die Leistung selbst.
            konto_abzug = s.konto_steuer if s.vorsteuerabzug else zeile.konto_nr
            positionen.append(Position(0, konto_abzug, seite, steuer, None, satz, None))
            positionen.append(
                Position(0, s.konto_gegen, _gegenseite(seite), steuer, None, satz, None)
            )
        return positionen

    raise SteuerFehler(f"Unbekannte Steuerart: {s.art}")


def _steuerzeilen_zusammenfassen(positionen: list[Position]) -> list[Position]:
    """Gleichartige Steuerpositionen zu einer zusammenziehen.

    Eine Bewirtung wird auf zwei Aufwandskonten aufgeteilt (70 % abziehbar,
    30 % nicht), die Vorsteuer ist aber ungeteilt abziehbar — § 15 Abs. 1a
    UStG nimmt sie ausdruecklich von der Kuerzung aus. Ohne dieses
    Zusammenfassen stuenden zwei Zeilen 1576 untereinander, und der
    Buchungssatz saehe anders aus als das Beispiel in SPEC § 7.

    Gerundet wird hier nichts mehr: Summiert werden bereits auf Cent gerundete
    Betraege. Die Zuordnung der Steuer zur einzelnen Zeile geht auch nicht
    verloren — sie steht als `steuerbetrag` an der jeweiligen Basisposition.
    """
    gesehen: dict[tuple[str, str, Decimal], int] = {}
    ergebnis: list[Position] = []
    for pos in positionen:
        # Nur erzeugte Steuerpositionen: kein Steuerschluessel, aber ein Satz.
        if pos.steuerschluessel is None and pos.steuersatz is not None:
            merkmal = (pos.konto_nr, pos.soll_haben, pos.steuersatz)
            if merkmal in gesehen:
                stelle = gesehen[merkmal]
                vorher = ergebnis[stelle]
                ergebnis[stelle] = replace(vorher, betrag=vorher.betrag + pos.betrag)
                continue
            gesehen[merkmal] = len(ergebnis)
        ergebnis.append(pos)
    return ergebnis


def positionen_aus_zeilen(zeilen: Sequence[Erfassungszeile]) -> list[Position]:
    """Erzeugt die Positionen eines Buchungssatzes aus n Erfassungszeilen.

    Beispiel Vorsteuer (BU 9, 19 %), 119,00 EUR ueber die Bank bezahlt —
    zwei Erfassungszeilen: 4980 Soll 119,00 mit BU 9, 1200 Haben 119,00 ohne:
        4980 sonstige betriebliche Aufwendungen   100,00  S
        1576 abziehbare Vorsteuer 19 %             19,00  S
        1200 Bank                                 119,00  H

    Beispiel Bewirtung (SPEC § 7) — drei Erfassungszeilen
    (4650 Soll 83,30 BU 9 · 4654 Soll 35,70 BU 9 · 1200 Haben 119,00):
        4650 Bewirtungskosten 70 %                 70,00  S
        1576 abziehbare Vorsteuer 19 %             19,00  S   (zusammengefasst)
        4654 Bewirtungskosten 30 % n. abz.         30,00  S
        1200 Bank                                 119,00  H

    Ob der Satz aufgeht, prueft diese Funktion NICHT — dafuer gibt es
    `pruefe_ausgeglichen`. Die Vorschau muss einen noch unfertigen Satz
    anzeigen koennen, sonst kann die Maske dem Nutzer nicht sagen, wie viel
    zum Ausgleich fehlt.
    """
    if not zeilen:
        raise SteuerFehler("Ein Buchungssatz braucht mindestens eine Zeile.")

    roh: list[Position] = []
    for nr, zeile in enumerate(zeilen):
        roh.extend(_zeile_zerlegen(zeile, nr))

    return [
        replace(pos, position_nr=i)
        for i, pos in enumerate(_steuerzeilen_zusammenfassen(roh), start=1)
    ]


def buchungssatz(
    *,
    soll_konto: str,
    haben_konto: str,
    brutto: Decimal,
    schluessel: Steuerschluessel,
) -> list[Position]:
    """Kurzform fuer den einfachen Buchungssatz: ein Konto gegen ein Konto.

    Nur noch eine Umrechnung in zwei Erfassungszeilen — gerechnet wird in
    `positionen_aus_zeilen`. Zwei Rechenwege fuer denselben Fall wuerden
    auseinanderlaufen, ohne dass es jemandem auffaellt.

    Welche der beiden Zeilen den Steuerschluessel traegt, haengt an der
    Steuerart: bei Vorsteuer die Aufwandsseite, bei Umsatzsteuer die
    Erloesseite. Das Gegenkonto bekommt keinen Schluessel — sonst taeuchte die
    Bank in der Umsatzsteuer-Voranmeldung auf.
    """
    ohne_steuer = schluessel.art in {"OHNE", "STEUERFREI"} or not schluessel.steuersatz
    if ohne_steuer:
        # Kein Steuerbezug: Der Schluessel dokumentiert beide Zeilen.
        zeilen = [
            Erfassungszeile(soll_konto, "S", brutto, schluessel),
            Erfassungszeile(haben_konto, "H", brutto, schluessel),
        ]
    elif schluessel.art == "UST":
        zeilen = [
            Erfassungszeile(soll_konto, "S", brutto, None),
            Erfassungszeile(haben_konto, "H", brutto, schluessel),
        ]
    else:
        zeilen = [
            Erfassungszeile(soll_konto, "S", brutto, schluessel),
            Erfassungszeile(haben_konto, "H", brutto, None),
        ]
    return positionen_aus_zeilen(zeilen)


def pruefe_ausgeglichen(positionen: Sequence[Position]) -> None:
    """Letzte Kontrolle vor dem Schreiben.

    Der Datenbank-Trigger prueft dasselbe, aber ein Fehler soll hier auffallen —
    mit einer Meldung, die erklaert, was nicht aufgeht, statt mit einem
    Datenbankfehler.
    """
    soll = sum((p.betrag for p in positionen if p.soll_haben == "S"), Decimal("0.00"))
    haben = sum((p.betrag for p in positionen if p.soll_haben == "H"), Decimal("0.00"))
    if soll != haben:
        raise SteuerFehler(
            f"Der Buchungssatz geht nicht auf: Soll {soll} gegen Haben {haben}. "
            "Differenz: " + str(soll - haben)
        )
    if len(positionen) < 2:
        raise SteuerFehler("Ein Buchungssatz braucht mindestens zwei Positionen.")

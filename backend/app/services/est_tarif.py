"""Einkommensteuertarif und Solidaritätszuschlag — reine Rechnung.

Hier stehen nur die Formeln. Die Zahlen kommen aus `est_tarif` und `est_solz`
(Migrationen 0036 und 0037, Seed `est_tarif.csv`) und damit aus dem
Gesetzestext des jeweiligen Jahres.

Das Modul kennt bewusst keine Datenbank: Der Seed-Lader benutzt dieselbe
Formel, um einen neuen Jahrgang zu pruefen, BEVOR er ihn laedt. Zwei Kopien
der Formel waeren zwei Wahrheiten.

Was § 32a EStG vorschreibt und hier genau so geschieht:

- Gerechnet wird mit dem auf volle Euro ABGERUNDETEN zu versteuernden
  Einkommen (Abs. 1 Satz 1 und 5).
- Der Steuerbetrag wird auf den naechsten vollen Euro ABGERUNDET (Abs. 1
  Satz 6). Dazwischen wird nicht gerundet.
- Splitting-Verfahren (Abs. 5): das Zweifache des Steuerbetrags, der sich
  fuer die HAELFTE des gemeinsam zu versteuernden Einkommens nach Abs. 1
  ergibt. Abgerundet wird also die Haelfte, und verdoppelt der abgerundete
  Steuerbetrag — nicht umgekehrt.

Was das Solidaritaetszuschlaggesetz vorschreibt und hier genau so geschieht:

- Bis zur Freigrenze kein Zuschlag (§ 3 Abs. 3 SolzG); beim
  Splitting-Verfahren gilt die hoehere Freigrenze der Nr. 1.
- Darueber der Zuschlagsatz auf die Bemessungsgrundlage, hoechstens aber der
  Milderungssatz auf den Betrag, um den sie die Freigrenze uebersteigt
  (§ 4 Satz 1 und 2 SolzG).
- Bruchteile eines Cents bleiben ausser Ansatz (§ 4 Satz 3 SolzG).

Was hier NICHT steht: der Progressionsvorbehalt und die uebrigen in § 32a
Abs. 1 Satz 2 vorbehaltenen Vorschriften (§§ 32b, 32d, 34, 34a, 34b, 34c
EStG), die Faelle des § 32a Abs. 6 EStG und beim Zuschlag die Sonderregeln
fuer Kapitalertraege (§ 32d Abs. 3 und 4 EStG).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_FLOOR, Decimal

ZEHNTAUSEND = Decimal(10000)
HUNDERT = Decimal(100)
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Tarif:
    """Eine Zeile aus `est_tarif` — § 32a Abs. 1 EStG für einen Veranlagungszeitraum."""

    veranlagungszeitraum: int
    grundfreibetrag: int
    zone2_bis: int
    zone2_faktor: Decimal
    zone2_summand: Decimal
    zone3_bis: int
    zone3_faktor: Decimal
    zone3_summand: Decimal
    zone3_sockel: Decimal
    zone4_bis: int
    zone4_satz: Decimal
    zone4_abzug: Decimal
    zone5_satz: Decimal
    zone5_abzug: Decimal
    rechtsgrundlage: str = ""
    fundstelle: str = ""
    verifiziert: bool = False


@dataclass
class Steuerbetrag:
    """Die tarifliche Einkommensteuer samt dem Weg dorthin."""

    veranlagungszeitraum: int
    # x: der Betrag, auf den die Tarifformel angewendet wird — das zu
    # versteuernde Einkommen, beim Splitting-Verfahren seine Hälfte, jeweils
    # auf volle Euro abgerundet.
    zve_abgerundet: int
    zone: int
    # Volle Euro (§ 32a Abs. 1 Satz 6 EStG).
    betrag: int
    grundfreibetrag: int
    # Steuer im Verhältnis zum zu versteuernden Einkommen, in Prozent; None
    # bei zvE <= 0.
    durchschnittssatz: Decimal | None
    rechenweg: list[str] = field(default_factory=list)
    splitting: bool = False


@dataclass(frozen=True)
class Solz:
    """Eine Zeile aus `est_solz` — §§ 3 Abs. 3 und 4 SolzG für einen Veranlagungszeitraum."""

    veranlagungszeitraum: int
    # § 3 Abs. 3 Satz 1 Nr. 2 SolzG („in anderen Fällen").
    freigrenze_einzel: int
    # § 3 Abs. 3 Satz 1 Nr. 1 SolzG (Fälle des § 32a Abs. 5 und 6 EStG).
    freigrenze_splitting: int
    # In Prozent, wie im Gesetz: 5,5 und 11,9.
    zuschlagsatz: Decimal
    milderungssatz: Decimal
    rechtsgrundlage: str = ""
    fundstelle: str = ""
    verifiziert: bool = False


@dataclass
class Zuschlag:
    """Der Solidaritätszuschlag samt dem Weg dorthin."""

    veranlagungszeitraum: int
    bemessungsgrundlage: int
    freigrenze: int
    # Euro und Cent (§ 4 Satz 3 SolzG).
    betrag: Decimal
    rechenweg: list[str] = field(default_factory=list)


def _euro(wert: int) -> str:
    return f"{wert:,}".replace(",", ".")


def _de(wert: Decimal, stellen: int) -> str:
    """Deutsche Schreibweise, abgeschnitten statt gerundet.

    Abgeschnitten, weil die Anzeige sonst mehr verspräche als das Ergebnis:
    16.868,996 würde als 16.869,00 erscheinen, und darunter stünde 16.868 €.
    """
    gekuerzt = wert.quantize(Decimal(1).scaleb(-stellen), rounding=ROUND_DOWN)
    ganz, _, bruch = f"{gekuerzt:,.{stellen}f}".partition(".")
    return ganz.replace(",", ".") + ("," + bruch if bruch else "")


def _zahl(wert: Decimal) -> str:
    """Faktoren und Sätze so, wie sie im Gesetz stehen: 932,30 · 1.400 · 0,42."""
    if wert == wert.to_integral_value():
        return _euro(int(wert))
    return _de(wert, 2)


def _prozent(wert: Decimal) -> str:
    """5,5 und 11,9 — ohne angehängte Nullen."""
    return f"{wert.normalize():f}".replace(".", ",")


def _grundtarif(tarif: Tarif, x: int) -> tuple[int, Decimal, list[str]]:
    """Zone, ungerundeter Steuerbetrag und Rechenweg für x volle Euro."""
    if x <= tarif.grundfreibetrag:
        return 1, Decimal(0), [
            f"Tarifzone 1: bis {_euro(tarif.grundfreibetrag)} € "
            "(Grundfreibetrag) fällt keine Einkommensteuer an."
        ]
    if x <= tarif.zone2_bis:
        y = Decimal(x - tarif.grundfreibetrag) / ZEHNTAUSEND
        roh = (tarif.zone2_faktor * y + tarif.zone2_summand) * y
        return 2, roh, [
            f"Tarifzone 2: von {_euro(tarif.grundfreibetrag + 1)} € bis "
            f"{_euro(tarif.zone2_bis)} €",
            f"y = ({_euro(x)} − {_euro(tarif.grundfreibetrag)}) / 10.000 = {_de(y, 4)}",
            f"({_zahl(tarif.zone2_faktor)} · y + {_zahl(tarif.zone2_summand)}) · y "
            f"= {_de(roh, 2)}",
        ]
    if x <= tarif.zone3_bis:
        z = Decimal(x - tarif.zone2_bis) / ZEHNTAUSEND
        roh = (tarif.zone3_faktor * z + tarif.zone3_summand) * z + tarif.zone3_sockel
        return 3, roh, [
            f"Tarifzone 3: von {_euro(tarif.zone2_bis + 1)} € bis "
            f"{_euro(tarif.zone3_bis)} €",
            f"z = ({_euro(x)} − {_euro(tarif.zone2_bis)}) / 10.000 = {_de(z, 4)}",
            f"({_zahl(tarif.zone3_faktor)} · z + {_zahl(tarif.zone3_summand)}) · z "
            f"+ {_zahl(tarif.zone3_sockel)} = {_de(roh, 2)}",
        ]
    if x <= tarif.zone4_bis:
        roh = tarif.zone4_satz * x - tarif.zone4_abzug
        return 4, roh, [
            f"Tarifzone 4: von {_euro(tarif.zone3_bis + 1)} € bis "
            f"{_euro(tarif.zone4_bis)} €",
            f"{_zahl(tarif.zone4_satz)} · {_euro(x)} − {_zahl(tarif.zone4_abzug)} "
            f"= {_de(roh, 2)}",
        ]
    roh = tarif.zone5_satz * x - tarif.zone5_abzug
    return 5, roh, [
        f"Tarifzone 5: ab {_euro(tarif.zone4_bis + 1)} €",
        f"{_zahl(tarif.zone5_satz)} · {_euro(x)} − {_zahl(tarif.zone5_abzug)} "
        f"= {_de(roh, 2)}",
    ]


def steuer(tarif: Tarif, zve: Decimal, *, splitting: bool = False) -> Steuerbetrag:
    """Tarifliche Einkommensteuer, § 32a Abs. 1 EStG — mit `splitting` nach Abs. 5."""
    if splitting:
        x = int((zve / 2).to_integral_value(rounding=ROUND_FLOOR))
        weg = [
            "Splitting-Verfahren: Die Tarifformel wird auf die Hälfte des "
            "gemeinsamen zu versteuernden Einkommens angewendet.",
            f"Hälfte, auf volle Euro abgerundet: x = {_euro(x)} €",
        ]
    else:
        x = int(zve.to_integral_value(rounding=ROUND_FLOOR))
        weg = [
            "Zu versteuerndes Einkommen, auf volle Euro abgerundet: "
            f"x = {_euro(x)} €"
        ]

    zone, roh, schritte = _grundtarif(tarif, x)
    weg += schritte
    betrag = int(roh.to_integral_value(rounding=ROUND_FLOOR))
    if zone > 1:
        weg.append(f"Auf volle Euro abgerundet: {_euro(betrag)} €")
    if splitting:
        betrag *= 2
        weg.append(f"Das Zweifache davon: {_euro(betrag)} €")

    satz = None
    gesamt = int(zve.to_integral_value(rounding=ROUND_FLOOR))
    if gesamt > 0:
        satz = (Decimal(betrag) * 100 / gesamt).quantize(CENT, rounding=ROUND_DOWN)

    return Steuerbetrag(
        veranlagungszeitraum=tarif.veranlagungszeitraum,
        zve_abgerundet=x,
        zone=zone,
        betrag=betrag,
        grundfreibetrag=tarif.grundfreibetrag,
        durchschnittssatz=satz,
        rechenweg=weg,
        splitting=splitting,
    )


def pruefen(tarif: Tarif) -> list[str]:
    """Was an einer Tarifzeile nicht stimmen kann — leer, wenn alles passt.

    Der Tarif ist so gebaut, dass er an den Zonengrenzen nicht springt: Ein
    Euro mehr Einkommen kostet nie mehr als einen Euro mehr Steuer. Ein
    Zahlendreher in einem Faktor oder Abzugsbetrag bricht genau das. Geprüft
    wird deshalb nicht gegen erwartete Zahlen, sondern gegen diese Eigenschaft.
    """
    j = tarif.veranlagungszeitraum
    fehler: list[str] = []
    grenzen = [tarif.grundfreibetrag, tarif.zone2_bis, tarif.zone3_bis, tarif.zone4_bis]
    if not (0 < grenzen[0] < grenzen[1] < grenzen[2] < grenzen[3]):
        return [f"{j}: Die Zonengrenzen steigen nicht an ({grenzen})."]
    if not (0 < tarif.zone4_satz < tarif.zone5_satz < 1):
        fehler.append(f"{j}: Die Sätze der Zonen 4 und 5 sind nicht plausibel.")

    if steuer(tarif, Decimal(grenzen[0])).betrag != 0:
        fehler.append(f"{j}: Am Grundfreibetrag fällt Steuer an.")
    for grenze in grenzen:
        unten = steuer(tarif, Decimal(grenze)).betrag
        oben = steuer(tarif, Decimal(grenze + 1)).betrag
        if not 0 <= oben - unten <= 1:
            fehler.append(
                f"{j}: Der Tarif springt an der Grenze {_euro(grenze)} € "
                f"von {_euro(unten)} € auf {_euro(oben)} €."
            )
    return fehler


# ---------------------------------------------------------------------------
# Solidaritätszuschlag — §§ 3 und 4 SolzG
# ---------------------------------------------------------------------------
def solidaritaetszuschlag(
    solz: Solz, bemessungsgrundlage: int, *, splitting: bool = False
) -> Zuschlag:
    """Solidaritätszuschlag auf eine Einkommensteuer in vollen Euro.

    Welche Einkommensteuer die Bemessungsgrundlage ist (§ 3 Abs. 2 SolzG),
    entscheidet der Aufrufer — hier wird nur gerechnet.
    """
    b = max(bemessungsgrundlage, 0)
    freigrenze = solz.freigrenze_splitting if splitting else solz.freigrenze_einzel
    weg = [
        f"Bemessungsgrundlage (Einkommensteuer): {_euro(b)} €",
        f"Freigrenze{' beim Splitting-Verfahren' if splitting else ''}: "
        f"{_euro(freigrenze)} €",
    ]
    if b <= freigrenze:
        betrag = Decimal("0.00")
        weg.append(
            "Die Bemessungsgrundlage übersteigt die Freigrenze nicht: "
            "kein Solidaritätszuschlag."
        )
    else:
        voll = (b * solz.zuschlagsatz / HUNDERT).quantize(CENT, rounding=ROUND_DOWN)
        gemildert = ((b - freigrenze) * solz.milderungssatz / HUNDERT).quantize(
            CENT, rounding=ROUND_DOWN
        )
        betrag = min(voll, gemildert)
        weg += [
            f"{_prozent(solz.zuschlagsatz)} % von {_euro(b)} € = {_de(voll, 2)} €",
            f"Höchstens {_prozent(solz.milderungssatz)} % von "
            f"({_euro(b)} − {_euro(freigrenze)}) € = {_de(gemildert, 2)} €",
            f"Der kleinere Betrag gilt: {_de(betrag, 2)} €",
        ]
    return Zuschlag(
        veranlagungszeitraum=solz.veranlagungszeitraum,
        bemessungsgrundlage=b,
        freigrenze=freigrenze,
        betrag=betrag,
        rechenweg=weg,
    )


def pruefen_solz(solz: Solz) -> list[str]:
    """Was an einer Zuschlagszeile nicht stimmen kann — leer, wenn alles passt."""
    j = solz.veranlagungszeitraum
    fehler: list[str] = []
    if not 0 < solz.freigrenze_einzel < solz.freigrenze_splitting:
        fehler.append(f"{j}: Die Freigrenzen des Solidaritätszuschlags sind nicht plausibel.")
    # Der Milderungssatz muss über dem Zuschlagsatz liegen, sonst gäbe es
    # keine Zone, in der die Milderung endet (§ 4 Satz 2 SolzG).
    if not 0 < solz.zuschlagsatz < solz.milderungssatz < HUNDERT:
        fehler.append(f"{j}: Zuschlagsatz und Milderungssatz sind nicht plausibel.")
    return fehler


# ---------------------------------------------------------------------------
# Arbeitnehmer-Pauschbetrag — § 9a EStG
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AnPauschbetrag:
    """Eine Zeile aus `est_an_pauschbetrag` — § 9a EStG für ein Jahr."""

    veranlagungszeitraum: int
    # § 9a Satz 1 Nr. 1 Buchst. a EStG, in vollen Euro.
    betrag: int
    # § 9a Satz 3 EStG (ab VZ 2026): Gewerkschaftsbeiträge werden NEBEN dem
    # Pauschbetrag berücksichtigt. Davor gehörten sie zu den Werbungskosten,
    # die der Pauschbetrag abgilt.
    gewerkschaft_daneben: bool
    rechtsgrundlage: str = ""
    fundstelle: str = ""
    verifiziert: bool = False


@dataclass
class Arbeitslohn:
    """Einkünfte aus nichtselbständiger Arbeit einer Person samt Rechenweg."""

    einnahmen: Decimal
    werbungskosten: Decimal
    gewerkschaft: Decimal
    # Was von den Einnahmen abgeht: der Pauschbetrag oder die nachgewiesenen
    # Werbungskosten, dazu gegebenenfalls die Gewerkschaftsbeiträge.
    abzug: Decimal
    # PAUSCHBETRAG | WERBUNGSKOSTEN | OHNE_PAUSCHBETRAG
    grundlage: str
    einkuenfte: Decimal
    rechenweg: list[str] = field(default_factory=list)


def _betrag(wert: Decimal) -> str:
    return _de(wert, 2)


def arbeitslohn(
    pauschbetrag: AnPauschbetrag | None,
    einnahmen: Decimal,
    werbungskosten: Decimal,
    gewerkschaft: Decimal = Decimal("0.00"),
) -> Arbeitslohn:
    """Einnahmen minus Werbungskosten oder Pauschbetrag (§ 9a EStG).

    - Der Pauschbetrag gilt, „wenn nicht höhere Werbungskosten nachgewiesen
      werden" (§ 9a Satz 1). Verglichen wird mit dem vollen Pauschbetrag.
    - Er darf nur bis zur Höhe der Einnahmen abgezogen werden (§ 9a Satz 2):
      Durch den Pauschbetrag allein entsteht kein Verlust.
    - Gewerkschaftsbeiträge: Ab 2026 zählen sie neben dem Pauschbetrag
      (§ 9a Satz 3), davor sind sie Werbungskosten wie alle anderen.
    - Ohne hinterlegten Pauschbetrag werden nur die eingetragenen
      Werbungskosten abgezogen, und das wird gesagt.
    """
    weg = [f"Einnahmen (Arbeitslohn): {_betrag(einnahmen)} €"]
    daneben = bool(pauschbetrag and pauschbetrag.gewerkschaft_daneben)
    nachgewiesen = werbungskosten if daneben else werbungskosten + gewerkschaft
    if gewerkschaft and not daneben:
        weg.append(
            f"Werbungskosten einschließlich Gewerkschaftsbeiträgen: "
            f"{_betrag(werbungskosten)} € + {_betrag(gewerkschaft)} € = "
            f"{_betrag(nachgewiesen)} €"
        )
    else:
        weg.append(f"Nachgewiesene Werbungskosten: {_betrag(nachgewiesen)} €")

    if pauschbetrag is None:
        abzug, grundlage = nachgewiesen, "OHNE_PAUSCHBETRAG"
        weg.append(
            "Für dieses Jahr ist kein Arbeitnehmer-Pauschbetrag hinterlegt; "
            "abgezogen werden nur die nachgewiesenen Werbungskosten."
        )
    else:
        pausch = Decimal(pauschbetrag.betrag)
        if nachgewiesen > pausch:
            abzug, grundlage = nachgewiesen, "WERBUNGSKOSTEN"
            weg.append(
                f"Höher als der Arbeitnehmer-Pauschbetrag von {_euro(pauschbetrag.betrag)} €: "
                "abgezogen werden die nachgewiesenen Werbungskosten."
            )
        else:
            abzug, grundlage = min(pausch, max(einnahmen, Decimal("0.00"))), "PAUSCHBETRAG"
            weg.append(
                f"Nicht höher als der Arbeitnehmer-Pauschbetrag von "
                f"{_euro(pauschbetrag.betrag)} €: abgezogen wird der Pauschbetrag"
                + (
                    f", höchstens bis zur Höhe der Einnahmen (§ 9a Satz 2 EStG): "
                    f"{_betrag(abzug)} €."
                    if abzug < pausch
                    else "."
                )
            )
        if daneben and gewerkschaft:
            abzug += gewerkschaft
            weg.append(
                f"Gewerkschaftsbeiträge daneben (§ 9a Satz 3 EStG): "
                f"+ {_betrag(gewerkschaft)} €"
            )
    abzug = abzug.quantize(CENT)
    einkuenfte = (einnahmen - abzug).quantize(CENT)
    weg.append(
        f"Einkünfte: {_betrag(einnahmen)} € − {_betrag(abzug)} € = {_betrag(einkuenfte)} €"
    )
    return Arbeitslohn(
        einnahmen=einnahmen,
        werbungskosten=werbungskosten,
        gewerkschaft=gewerkschaft,
        abzug=abzug,
        grundlage=grundlage,
        einkuenfte=einkuenfte,
        rechenweg=weg,
    )


def pruefen_an_pauschbetrag(pb: AnPauschbetrag) -> list[str]:
    if not 0 < pb.betrag < 100000:
        return [f"{pb.veranlagungszeitraum}: Der Arbeitnehmer-Pauschbetrag ist nicht plausibel."]
    return []

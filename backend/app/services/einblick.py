"""Einblick-Seite (EINBLICK-01): die Anlage EÜR als Bild.

Die Summen kommen aus `eur.berechnen` und sind damit auf den Cent dieselben
wie im Formular. Die Aufteilung nach Einnahmeart, Kostenart, Umsatzsteuer und
Monat kommt aus `eur._detail`, das dieselben Zuordnungen nutzt. Weicht die
Aufteilung trotzdem ab (eine Formularzeile, die nicht aus Buchungen kommt),
geht der Rest als eigener, benannter Strom in den Dezember und ein Hinweis
nennt ihn — die Summen bleiben die der Anlage EÜR.

Gerechnet wird hier, nicht im Browser. Das Frontend zeichnet nur.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import eur

NULL = Decimal("0.00")
SONSTIGES = "Sonstiges"
REST = "Nicht aufgeteilt"
# Unter diesem Anteil an der Summe ihres Blocks wird ein Strom mit „Sonstiges"
# zusammengelegt, damit Beschriftungen im Diagramm nicht uebereinander liegen.
KLEIN = Decimal("0.005")


@dataclass
class Strom:
    bezeichnung: str
    betrag: Decimal


@dataclass
class Monat:
    monat: int
    einnahmen: Decimal
    ausgaben: Decimal
    ergebnis_kumuliert: Decimal


@dataclass
class Einblick:
    jahr: int
    einnahmen: Decimal
    ausgaben: Decimal
    ergebnis: Decimal
    quellen: list[Strom]
    kostenarten: list[Strom]
    umsatzsteuer_ein: Decimal
    umsatzsteuer_aus: Decimal
    monate: list[Monat]
    nicht_abziehbar: Decimal
    hinweise: list[str] = field(default_factory=list)
    vorlaeufig: bool = False
    letzte_buchung: date | None = None
    # Fuer das Flussdiagramm: ohne negative Stroeme, Summe wie oben.
    quellen_zeichnen: list[Strom] = field(default_factory=list)
    kostenarten_zeichnen: list[Strom] = field(default_factory=list)
    # Gewinn je Euro Einnahme, auf zwei Stellen; None ohne Einnahmen.
    anteil_bleibt: Decimal | None = None


def _zusammenfassen(gruppen: dict[str, Decimal], summe: Decimal) -> list[Strom]:
    """Absteigend; kleine positive Stroeme gehen in „Sonstiges"."""
    ergebnis: dict[str, Decimal] = {}
    grenze = abs(summe) * KLEIN
    for name, betrag in gruppen.items():
        if betrag == NULL:
            continue
        ziel = SONSTIGES if (Decimal("0") < betrag < grenze) else name
        ergebnis[ziel] = ergebnis.get(ziel, NULL) + betrag
    return sorted(
        (Strom(n, b) for n, b in ergebnis.items()),
        key=lambda s: (s.bezeichnung in (SONSTIGES, REST), -s.betrag),
    )


def _zum_zeichnen(stroeme: list[Strom]) -> list[Strom]:
    """Negative Stroeme (Erstattung groesser als Aufwand, Erloesschmaelerung)
    lassen sich nicht als Band zeichnen. Sie werden mit dem groessten positiven
    Strom verrechnet, damit die Summe gleich bleibt und das Diagramm im
    Gleichgewicht ist. Die Tabelle zeigt die echten Werte."""
    positiv = [Strom(s.bezeichnung, s.betrag) for s in stroeme if s.betrag > NULL]
    negativ = sum((s.betrag for s in stroeme if s.betrag < NULL), NULL)
    if negativ < NULL and positiv:
        groesster = max(positiv, key=lambda s: s.betrag)
        groesster.betrag += negativ
    return [s for s in positiv if s.betrag > NULL]


def _euro(betrag: Decimal) -> str:
    return f"{betrag:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def berechnen(db: Session, *, mandant_id: UUID, jahr: int) -> Einblick:
    a = eur.berechnen(db, mandant_id=mandant_id, jahr=jahr)  # ValueError durchreichen
    wj = eur._wj_id(db, mandant_id, jahr)
    art, _ = eur.besteuerungsart(db, mandant_id, jahr)

    summe = {"BETRIEBSEINNAHMEN": NULL, "BETRIEBSAUSGABEN": NULL}
    for z in a.zeilen:
        if not z.ist_summe and z.block in summe:
            summe[z.block] += z.betrag
    einnahmen, ausgaben = summe["BETRIEBSEINNAHMEN"], summe["BETRIEBSAUSGABEN"]

    gruppen: dict[str, dict[str, Decimal]] = {"BETRIEBSEINNAHMEN": {}, "BETRIEBSAUSGABEN": {}}
    ust = {"BETRIEBSEINNAHMEN": NULL, "BETRIEBSAUSGABEN": NULL}
    mon = {m: {"BETRIEBSEINNAHMEN": NULL, "BETRIEBSAUSGABEN": NULL} for m in range(1, 13)}
    aufgeteilt = {"BETRIEBSEINNAHMEN": NULL, "BETRIEBSAUSGABEN": NULL}

    for d in eur._detail(db, mandant_id=mandant_id, wj=wj, jahr=jahr, art=art):
        if d.block not in gruppen:
            continue
        if d.ist_ust:
            ust[d.block] += d.betrag
        else:
            g = gruppen[d.block]
            g[d.gruppe] = g.get(d.gruppe, NULL) + d.betrag
        mon[d.monat][d.block] += d.betrag
        aufgeteilt[d.block] += d.betrag

    hinweise = list(a.hinweise)
    for block, gesamt in (("BETRIEBSEINNAHMEN", einnahmen), ("BETRIEBSAUSGABEN", ausgaben)):
        rest = gesamt - aufgeteilt[block]
        if rest != NULL:
            gruppen[block][REST] = gruppen[block].get(REST, NULL) + rest
            mon[12][block] += rest
            hinweise.append(
                f"{_euro(rest)} € der {'Einnahmen' if block == 'BETRIEBSEINNAHMEN' else 'Ausgaben'} "
                "stammen aus Formularzeilen ohne einzelne Buchungen und stehen im Dezember."
            )

    nicht_abziehbar = sum((z.nicht_abziehbar or NULL for z in a.zeilen), NULL)
    if nicht_abziehbar > NULL:
        hinweise.append(
            f"Nicht abziehbar: {_euro(nicht_abziehbar)} €. Diese Beträge mindern den "
            "Gewinn nicht und stehen deshalb nicht im Diagramm."
        )

    monate: list[Monat] = []
    kumuliert = NULL
    for m in range(1, 13):
        e_, a_ = mon[m]["BETRIEBSEINNAHMEN"], mon[m]["BETRIEBSAUSGABEN"]
        kumuliert += e_ - a_
        monate.append(Monat(m, e_, a_, kumuliert))

    letzte = db.execute(
        text(
            "SELECT max(buchungsdatum) FROM buchung"
            " WHERE mandant_id = :m AND COALESCE(wirtschaftliche_zuordnung_wj_id, wj_id) = :wj"
        ),
        {"m": mandant_id, "wj": wj},
    ).scalar()

    quellen = _zusammenfassen(gruppen["BETRIEBSEINNAHMEN"], einnahmen - ust["BETRIEBSEINNAHMEN"])
    kostenarten = _zusammenfassen(gruppen["BETRIEBSAUSGABEN"], ausgaben - ust["BETRIEBSAUSGABEN"])
    anteil = (
        (a.gewinn / einnahmen).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if einnahmen > NULL else None
    )

    return Einblick(
        jahr=jahr,
        einnahmen=einnahmen,
        ausgaben=ausgaben,
        ergebnis=a.gewinn,
        quellen=quellen,
        kostenarten=kostenarten,
        quellen_zeichnen=_zum_zeichnen(quellen),
        kostenarten_zeichnen=_zum_zeichnen(kostenarten),
        anteil_bleibt=anteil,
        umsatzsteuer_ein=ust["BETRIEBSEINNAHMEN"],
        umsatzsteuer_aus=ust["BETRIEBSAUSGABEN"],
        monate=monate,
        nicht_abziehbar=nicht_abziehbar,
        hinweise=hinweise,
        vorlaeufig=date.today() <= date(jahr, 12, 31),
        letzte_buchung=letzte,
    )

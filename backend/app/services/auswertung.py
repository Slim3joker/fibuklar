"""Betriebswirtschaftliche Auswertung — was verdient wurde und was es gekostet hat.

Die BWA beantwortet eine einzige Frage, aber die wichtigste: Trägt sich der
Betrieb? Sie tut das über eine Kaskade, die von oben nach unten immer weniger
wird — Erlöse, davon Material weg, davon die laufenden Kosten weg:

    Umsatzerlöse
    ± Erlösschmälerungen, unentgeltliche Wertabgaben
    = Gesamtleistung
    − Wareneinsatz
    = Rohertrag                     ← was am Umsatz tatsächlich hängen bleibt
    + sonstige betriebliche Erlöse
    = Betrieblicher Rohertrag
    − variable Kosten (Warenabgabe, Fahrzeug, Werbe- und Reisekosten)
    = Deckungsbeitrag               ← was nach den umsatzabhängigen Kosten bleibt
    − feste Kosten (Personal, Raum, Abschreibung, sonstige)
    = Betriebsergebnis              ← das laufende Geschäft, ohne Sondereffekte
    ± Zinsen, neutrale Posten
    = Vorläufiges Ergebnis

Welche Kostengruppen „variabel" (umsatzabhängig) sind und welche „fest", ist
eine betriebswirtschaftliche Einordnung, keine aus dem SKR03 ableitbare
Tatsache — die DATEV-Standard-BWA 01 kennt gar keine Deckungsbeitragszeile.
Die Zuordnung hier (Warenabgabe, Fahrzeug, Werbe-/Reisekosten variabel, der
Rest fest) ist eine bewusste Wahl und steht wie die ganze Gliederung auf
`verifiziert=nein`. Sie hängt allein am Feld `stufe` in `bwa_gruppe`; wer sie
ändert, ändert die CSV und lädt neu.

Drei Dinge, die diese Zahl NICHT ist, und die deshalb auch als Hinweis
mitgeliefert werden:

1. **Sie ist nicht der steuerliche Gewinn.** Die amtliche Anlage EÜR rechnet
   nach der Bruttomethode: vereinnahmte Umsatzsteuer ist dort Betriebs-
   einnahme, gezahlte Vorsteuer Betriebsausgabe. Die BWA rechnet netto, weil
   das die betriebswirtschaftlich aussagekräftige Sicht ist. Beide Zahlen
   sind richtig — sie beantworten verschiedene Fragen.

2. **Sie berücksichtigt keine Abzugsbeschränkungen.** Bewirtung ist zu 70 %
   abziehbar, Geschenke über 50 € gar nicht (§ 4 Abs. 5 EStG). Die BWA zeigt
   den vollen betrieblichen Aufwand, denn ausgegeben ist ausgegeben.

3. **Sie ist so gut wie ihre Zuordnung.** Welches Konto in welchen Block
   gehört, steht in `bwa_gruppe`/`bwa_bereich` und ist noch nicht gegen die
   DATEV-Vorgabe geprüft. Was gar nicht zugeordnet ist, erscheint sichtbar
   als eigener Block — nicht stillschweigend im Ergebnis oder gar nicht.

Zum Storno: Stornobuchungen werden nicht herausgefiltert. Eine Stornierung
ist eine zweite Buchung mit vertauschten Seiten, Original und Storno heben
sich in der Summe von selbst auf. Ein Filter wäre nicht nur überflüssig,
sondern falsch: Er würde das Original entfernen und den Storno stehen lassen.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

CENT = Decimal("0.01")

# Kaufmaennisch, nicht bankers rounding. Ohne die Angabe gilt der
# Kontext-Standard ROUND_HALF_EVEN — Python rundet 0,5 dann zur GERADEN Zahl,
# was im Steuerrecht nicht ueblich ist und wovon der Rest des Projekts
# ausdruecklich abweicht (steuerlogik.py, anlage.py, eur.py).
#
# Bei den Summen aus der Datenbank ist das folgenlos: Sie kommen als SUM ueber
# NUMERIC(15,2) schon zweistellig an, quantize ist dort ein Nulleingriff. Bei
# den Quoten ist es das nicht — eine Division hat beliebig viele Stellen, und
# genau dort entscheidet der Modus ueber die letzte. Der Modus steht trotzdem
# an JEDER Stelle, nicht nur an der scharfen: Eine Datei, in der zwei Zeilen
# unterschiedlich runden, laedt dazu ein, beim naechsten Mal die falsche zu
# kopieren.
RUNDUNG = ROUND_HALF_UP

# Die Kaskade. Jeder Eintrag: (Stufe, Beschriftung der Zwischensumme).
# Die Reihenfolge ist die Reihenfolge der Auswertung; die Gruppen ordnen sich
# über ihr Feld `stufe` selbst ein. Kommt eine Gruppe hinzu, ist hier nichts
# zu aendern.
KASKADE = [
    ("GESAMTLEISTUNG", "Gesamtleistung"),
    ("ROHERTRAG", "Rohertrag"),
    ("BETRIEBLICHER_ROHERTRAG", "Betrieblicher Rohertrag"),
    ("DECKUNGSBEITRAG", "Deckungsbeitrag"),
    ("BETRIEBSERGEBNIS", "Betriebsergebnis"),
    ("VORLAEUFIGES_ERGEBNIS", "Vorläufiges Ergebnis"),
]


@dataclass
class Zeile:
    """Eine Gruppe oder eine Zwischensumme."""

    schluessel: str
    bezeichnung: str
    ist_summe: bool
    periode: Decimal
    kumuliert: Decimal
    vorjahr: Decimal | None
    # Derselbe Wert im unmittelbar vorangehenden Kalendermonat (S5.5). `None`
    # heisst „kein Vormonat vorhanden" — dieselbe Unterscheidung wie bei
    # `vorjahr`: eine Null waere „nichts umgesetzt" statt „nicht vorhanden".
    vormonat: Decimal | None = None
    art: str | None = None
    erlaeuterung: str | None = None
    verifiziert: bool = False
    # Anteil am Umsatz — bei Kostenblöcken die aussagekräftigste Kennzahl,
    # weil sie Monate unterschiedlicher Größe vergleichbar macht.
    quote: Decimal | None = None


@dataclass
class Auswertung:
    zeitraum: dict
    zeilen: list[Zeile]
    nicht_zugeordnet: list[dict] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)
    gliederung_verifiziert: bool = False


def _wj_id(db: Session, mandant_id: UUID, jahr: int) -> UUID | None:
    return db.execute(
        text("SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = :j"),
        {"m": mandant_id, "j": jahr},
    ).scalar()


def _summen(
    db: Session, *, mandant_id: UUID, wj: UUID, von: date, bis: date
) -> dict[str, Decimal]:
    """Summiert je BWA-Gruppe fuer einen Zeitraum.

    Das Vorzeichen kommt aus Soll und Haben, nicht aus dem Betrag. Ein
    Ertragskonto steht im Haben, ein Aufwandskonto im Soll — dreht sich das
    um (Gutschrift, Erlösschmälerung, Storno), wird der Betrag von selbst
    negativ. Deshalb ist beides derselbe Ausdruck mit getauschten Seiten und
    nirgends ein ABS().

    Gruppiert wird ueber die wirtschaftliche Zuordnung, nicht ueber das
    Wirtschaftsjahr der Buchung: Eine Miete, die am 3. Januar fuer Dezember
    gezahlt wird, gehoert nach § 11 Abs. 2 Satz 2 EStG ins alte Jahr. Solange
    das Feld nicht gesetzt ist, faellt COALESCE auf das Buchungsjahr zurueck.
    """
    zeilen = db.execute(
        text(
            """
            SELECT g.schluessel,
                   SUM(CASE
                       WHEN g.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN g.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN g.art = 'AUFWAND' AND p.soll_haben = 'S' THEN  p.betrag
                       ELSE -p.betrag END) AS summe
              FROM buchungsposition p
              JOIN buchung b   ON b.id = p.buchung_id
              JOIN LATERAL (
                       SELECT k.* FROM konto k
                        WHERE k.nummer = p.konto_nr
                          AND (k.mandant_id = b.mandant_id OR k.mandant_id IS NULL)
                        ORDER BY k.mandant_id NULLS LAST
                        LIMIT 1
                   ) k ON TRUE
              JOIN bwa_gruppe g ON g.schluessel = k.bwa_position
             WHERE b.mandant_id = :m
               AND COALESCE(b.wirtschaftliche_zuordnung_wj_id, b.wj_id) = :wj
               AND b.buchungsdatum >= :von AND b.buchungsdatum < :bis
             GROUP BY g.schluessel
            """
        ),
        {"m": mandant_id, "wj": wj, "von": von, "bis": bis},
    ).all()
    return {z[0]: Decimal(z[1]).quantize(CENT, rounding=RUNDUNG) for z in zeilen}


def _offene_konten(
    db: Session, *, mandant_id: UUID, wj: UUID, von: date, bis: date
) -> list[dict]:
    """Erfolgskonten mit Bewegung, die keiner BWA-Gruppe zugeordnet sind.

    Ohne diesen Block waere die Auswertung eine Luege durch Auslassung: Die
    Kaskade saehe vollstaendig aus, waehrend Betraege fehlen.
    """
    zeilen = db.execute(
        text(
            """
            SELECT k.nummer, k.bezeichnung, k.art,
                   SUM(CASE
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'S' THEN  p.betrag
                       ELSE -p.betrag END) AS summe
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              JOIN LATERAL (
                       SELECT k.* FROM konto k
                        WHERE k.nummer = p.konto_nr
                          AND (k.mandant_id = b.mandant_id OR k.mandant_id IS NULL)
                        ORDER BY k.mandant_id NULLS LAST
                        LIMIT 1
                   ) k ON TRUE
             WHERE b.mandant_id = :m
               AND COALESCE(b.wirtschaftliche_zuordnung_wj_id, b.wj_id) = :wj
               AND b.buchungsdatum >= :von AND b.buchungsdatum < :bis
               AND k.art IN ('ERTRAG','AUFWAND')
               AND k.bwa_position IS NULL
             GROUP BY k.nummer, k.bezeichnung, k.art
             HAVING SUM(CASE
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'S' THEN  p.betrag
                       ELSE -p.betrag END) <> 0
             ORDER BY k.nummer
            """
        ),
        {"m": mandant_id, "wj": wj, "von": von, "bis": bis},
    ).all()
    return [
        {
            "konto_nr": z[0],
            "bezeichnung": z[1],
            "art": z[2],
            "betrag": str(Decimal(z[3]).quantize(CENT, rounding=RUNDUNG)),
        }
        for z in zeilen
    ]


def _monatsgrenzen(jahr: int, monat: int) -> tuple[date, date]:
    von = date(jahr, monat, 1)
    bis = date(jahr + 1, 1, 1) if monat == 12 else date(jahr, monat + 1, 1)
    return von, bis


def bwa(
    db: Session, *, mandant_id: UUID, jahr: int, monat: int
) -> Auswertung:
    """Baut die BWA fuer einen Monat, kumuliert, im Vormonats- und im
    Vorjahresvergleich."""
    wj = _wj_id(db, mandant_id, jahr)
    if wj is None:
        raise ValueError(f"Für {jahr} ist kein Wirtschaftsjahr angelegt.")

    von, bis = _monatsgrenzen(jahr, monat)
    jahresbeginn = date(jahr, 1, 1)

    periode = _summen(db, mandant_id=mandant_id, wj=wj, von=von, bis=bis)
    kumuliert = _summen(db, mandant_id=mandant_id, wj=wj, von=jahresbeginn, bis=bis)

    # Vorjahr: derselbe Monat. Fehlt das Wirtschaftsjahr, gibt es keinen
    # Vergleich — eine Null waere hier irrefuehrend, weil sie "nichts
    # umgesetzt" bedeutet statt "nicht vorhanden".
    vorjahr_wj = _wj_id(db, mandant_id, jahr - 1)
    vorjahr: dict[str, Decimal] | None = None
    if vorjahr_wj is not None:
        vj_von, vj_bis = _monatsgrenzen(jahr - 1, monat)
        vorjahr = _summen(
            db, mandant_id=mandant_id, wj=vorjahr_wj, von=vj_von, bis=vj_bis
        )

    # Vormonat: der unmittelbar vorangehende Kalendermonat (S5.5). Im Januar
    # ist das der Dezember des Vorjahres — und der liegt in einem anderen
    # Wirtschaftsjahr, deshalb `vorjahr_wj`, nicht `wj`. Fehlt dieses Jahr,
    # gibt es keinen Vormonat und die Spalte bleibt leer, genau wie beim
    # Vorjahr.
    if monat == 1:
        vm_jahr, vm_monat, vm_wj = jahr - 1, 12, vorjahr_wj
    else:
        vm_jahr, vm_monat, vm_wj = jahr, monat - 1, wj
    vormonat: dict[str, Decimal] | None = None
    if vm_wj is not None:
        vm_von, vm_bis = _monatsgrenzen(vm_jahr, vm_monat)
        vormonat = _summen(
            db, mandant_id=mandant_id, wj=vm_wj, von=vm_von, bis=vm_bis
        )

    gruppen = db.execute(
        text(
            "SELECT schluessel, bezeichnung, art, stufe, erlaeuterung, verifiziert"
            "  FROM bwa_gruppe ORDER BY reihenfolge"
        )
    ).all()

    # Der Umsatz der laufenden Periode ist die Bezugsgroesse aller Quoten.
    umsatzbasis = periode.get("UMSATZ", Decimal(0))

    zeilen: list[Zeile] = []
    laufend_periode = Decimal(0)
    laufend_kumuliert = Decimal(0)
    laufend_vorjahr = Decimal(0)
    laufend_vormonat = Decimal(0)

    for stufe, summenname in KASKADE:
        for schluessel, bezeichnung, art, g_stufe, erl, verif in gruppen:
            if g_stufe != stufe:
                continue
            p = periode.get(schluessel, Decimal(0))
            k = kumuliert.get(schluessel, Decimal(0))
            v = vorjahr.get(schluessel, Decimal(0)) if vorjahr is not None else None
            vm = vormonat.get(schluessel, Decimal(0)) if vormonat is not None else None

            # Nichts passiert, nirgends? Dann verschweigen — eine BWA mit
            # 19 Nullzeilen liest niemand. Der Vormonat zaehlt hier mit: Eine
            # Zeile, die nur im Vormonat einen Wert traegt, gehoert sichtbar
            # in den Vergleich, sonst faellt der Rueckgang auf null unter den
            # Tisch.
            if p == 0 and k == 0 and (v is None or v == 0) and (vm is None or vm == 0):
                continue

            vorzeichen = 1 if art == "ERTRAG" else -1
            laufend_periode += vorzeichen * p
            laufend_kumuliert += vorzeichen * k
            if v is not None:
                laufend_vorjahr += vorzeichen * v
            if vm is not None:
                laufend_vormonat += vorzeichen * vm

            zeilen.append(
                Zeile(
                    schluessel=schluessel,
                    bezeichnung=bezeichnung,
                    ist_summe=False,
                    periode=p,
                    kumuliert=k,
                    vorjahr=v,
                    vormonat=vm,
                    art=art,
                    erlaeuterung=erl,
                    verifiziert=verif,
                    quote=(p / umsatzbasis * 100).quantize(CENT, rounding=RUNDUNG)
                    if umsatzbasis
                    else None,
                )
            )

        zeilen.append(
            Zeile(
                schluessel=stufe,
                bezeichnung=summenname,
                ist_summe=True,
                periode=laufend_periode,
                kumuliert=laufend_kumuliert,
                vorjahr=laufend_vorjahr if vorjahr is not None else None,
                vormonat=laufend_vormonat if vormonat is not None else None,
                quote=(laufend_periode / umsatzbasis * 100).quantize(CENT, rounding=RUNDUNG)
                if umsatzbasis
                else None,
            )
        )

    offen = _offene_konten(
        db, mandant_id=mandant_id, wj=wj, von=jahresbeginn, bis=bis
    )

    verifiziert = db.execute(
        text("SELECT bool_and(verifiziert) FROM bwa_bereich")
    ).scalar()

    hinweise = [
        "Diese Auswertung rechnet netto: Umsatzsteuer und Vorsteuer sind nicht "
        "enthalten. Die amtliche Anlage EÜR rechnet dagegen brutto — dort ist "
        "vereinnahmte Umsatzsteuer eine Betriebseinnahme und gezahlte Vorsteuer "
        "eine Betriebsausgabe. Das Ergebnis hier ist deshalb nicht der "
        "steuerliche Gewinn.",
        "Abzugsbeschränkungen sind nicht berücksichtigt. Bewirtungskosten sind "
        "nur zu 70 % abziehbar, Geschenke über 50 € je Empfänger gar nicht "
        "(§ 4 Abs. 5 EStG). Hier steht der volle betriebliche Aufwand.",
        "Zeitlich zugeordnet wird nach Zahlung (§ 11 EStG), nicht nach "
        "Rechnungsdatum — die Einnahmen-Überschuss-Rechnung kennt keine "
        "Forderungen und Verbindlichkeiten.",
    ]
    if not verifiziert:
        hinweise.insert(
            0,
            "Die Zuordnung der Konten zu den Blöcken ist aus dem SKR03-"
            "Kontenrahmen abgeleitet und noch nicht gegen die DATEV-Vorgabe "
            "geprüft. Die Kaskade stimmt, die Einordnung einzelner Konten kann "
            "abweichen.",
        )
    if offen:
        hinweise.append(
            f"{len(offen)} Konten mit Bewegung sind keinem Block zugeordnet. "
            "Sie stehen unten gesondert und fehlen in den Zwischensummen."
        )

    return Auswertung(
        zeitraum={
            "jahr": jahr,
            "monat": monat,
            "von": von.isoformat(),
            "bis": date.fromordinal(bis.toordinal() - 1).isoformat(),
            "bezeichnung": f"{von.strftime('%m')}/{jahr}",
        },
        zeilen=zeilen,
        nicht_zugeordnet=offen,
        hinweise=hinweise,
        gliederung_verifiziert=bool(verifiziert),
    )


def _kaskadensaldo(gruppen, werte, bis_stufe: str) -> Decimal:
    """Der laufende Saldo der BWA-Kaskade bis einschliesslich `bis_stufe`.

    Genau die Rechnung, die `bwa()` beim Aufbau der Zwischensummen macht:
    Ertraege positiv, Aufwendungen negativ, Stufe fuer Stufe aufaddiert. Sie
    steht hier als eigene Funktion, damit der Monatsverlauf sie benutzen kann,
    ohne sie ein zweites Mal hinzuschreiben.

    Dass `bwa()` Zeilen ueberspringt, in denen ueberall Null steht, aendert am
    Saldo nichts — deshalb ist hier keine Entsprechung noetig. Dass beide
    dasselbe liefern, sichert
    `test_auswertung.py::test_monatsverlauf_stimmt_mit_der_bwa_ueberein` fuer
    jeden einzelnen Monat ab.
    """
    saldo = Decimal(0)
    for stufe, _ in KASKADE:
        for schluessel, art, g_stufe in gruppen:
            if g_stufe != stufe:
                continue
            saldo += (1 if art == "ERTRAG" else -1) * werte.get(schluessel, Decimal(0))
        if stufe == bis_stufe:
            break
    return saldo


def monatsverlauf(db: Session, *, mandant_id: UUID, jahr: int) -> list[dict]:
    """Umsatz und Betriebsergebnis je Monat des Wirtschaftsjahres.

    Fuer die Startseite. Zwoelf Werte sagen mehr als einer: Ob ein Monat
    ausreisst, ob die Kosten mitwachsen und ob ueberhaupt gebucht wurde, sieht
    man erst im Verlauf.

    Zwoelf Abfragen, eine je Monat — bewusst statt einer einzigen gruppierten:
    Die Zuordnung Konto zur BWA-Gruppe und die Kaskade daraus stehen bereits in
    `_summen` und `_kaskadensaldo`. Sie hier ein zweites Mal als SQL zu
    schreiben, waere die zweite Wahrheit, die der Docstring von `dashboard.py`
    ausdruecklich vermeiden will. Bei den Datenmengen eines EUeR-Freelancers
    kostet das nichts, was jemand merkt.

    Ohne Wirtschaftsjahr: leere Liste. Ein frisch angelegter Mandant ist kein
    Fehlerfall.
    """
    wj = _wj_id(db, mandant_id, jahr)
    if wj is None:
        return []

    gruppen = db.execute(
        text("SELECT schluessel, art, stufe FROM bwa_gruppe ORDER BY reihenfolge")
    ).all()

    verlauf: list[dict] = []
    for monat in range(1, 13):
        von, bis = _monatsgrenzen(jahr, monat)
        werte = _summen(db, mandant_id=mandant_id, wj=wj, von=von, bis=bis)
        verlauf.append(
            {
                "monat": monat,
                "umsatz": str(
                    werte.get("UMSATZ", Decimal("0.00")).quantize(
                        CENT, rounding=RUNDUNG
                    )
                ),
                "ergebnis": str(
                    _kaskadensaldo(gruppen, werte, "BETRIEBSERGEBNIS").quantize(
                        CENT, rounding=RUNDUNG
                    )
                ),
            }
        )
    return verlauf

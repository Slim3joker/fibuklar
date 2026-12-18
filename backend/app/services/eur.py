"""Anlage EÜR — das Formular für das Finanzamt.

Am Ende des Jahres will das Finanzamt eine einzige Zahl wissen: den Gewinn.
Die Anlage EÜR ist der Weg dahin — nummerierte Zeilen, in die Summen
bestimmter Konten gehören. Diese Auswertung füllt sie und liefert eine
Aufstellung zum Abschreiben. **Übermittelt wird nichts**; der Weg über
ELSTER kommt später.

Der Unterschied zur BWA ist keine Kleinigkeit, sondern der Kern:

**Die BWA rechnet netto, die EÜR brutto.** Nach § 4 Abs. 3 EStG ist die
vereinnahmte Umsatzsteuer eine Betriebseinnahme und die gezahlte Vorsteuer
eine Betriebsausgabe. Für die Einnahmen-Überschuss-Rechnung ist die
Umsatzsteuer *kein* durchlaufender Posten. Deshalb stehen hier vier Zeilen,
die es in der BWA gar nicht gibt — vereinnahmte USt, erstattete USt, gezahlte
Vorsteuer, an das Finanzamt gezahlte USt.

**Zwei davon stehen auf demselben Konto.** Was ans Finanzamt gezahlt wurde
und was es erstattet hat, läuft beides über das Umsatzsteuer-
Vorauszahlungskonto — nur in verschiedene Richtungen. Beide Zeilen sind
brutto zu füllen, nicht saldiert: In einem Jahr mit einer Erstattung UND
einer Zahlung wäre sonst keine der beiden richtig. Das Mapping kennt dafür
die Quelle `ZAHLUNGSSTROM` mit Richtung.

**Die Zeilennummern gehören zum Jahrgang, nicht zum Konto.** Was 2025 Zeile
15 ist, kann 2026 Zeile 16 sein. Das Mapping trägt den Veranlagungszeitraum
im Schlüssel, damit ein alter Jahrgang nicht rückwirkend nach neuem Schema
ausgewertet wird.

Was diese Auswertung NICHT tut: Sie kürzt nichts. Bewirtung steht mit dem
vollen gebuchten Betrag da, nicht mit 70 %. Nicht abziehbare Betriebsausgaben
werden nicht ausgesondert, Investitionsabzugsbeträge nicht berücksichtigt.
Der ausgewiesene Überschuss ist deshalb der Ausgangspunkt für die
Steuererklärung, nicht ihr Ergebnis — und genau das steht auch unter der
Auswertung.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

CENT = Decimal("0.01")


@dataclass
class Formularzeile:
    zeile: str
    bezeichnung: str
    block: str
    betrag: Decimal
    erlaeuterung: str | None
    fundstelle: str
    verifiziert: bool
    ist_summe: bool = False
    # Spalte „nicht abziehbar" (Zeilen 62 bis 67). None, wo die Zeile keine
    # solche Zuordnung hat; der Betrag geht NICHT in die Summe.
    nicht_abziehbar: Decimal | None = None


@dataclass
class AnlageEUR:
    veranlagungszeitraum: int
    zeilen: list[Formularzeile]
    gewinn: Decimal
    nicht_zugeordnet: list[dict] = field(default_factory=list)
    kontrolle: dict = field(default_factory=dict)
    hinweise: list[str] = field(default_factory=list)
    verifiziert: bool = False
    zuordnung_verifiziert: bool = False
    # Nach welcher Besteuerungsart zugeordnet wurde. Gehoert ins Ergebnis und
    # nicht nur in einen Hinweis: Wer die Zahlen prueft, muss sehen, welche
    # Annahme dahintersteht.
    besteuerungsart: str = "REGELBESTEUERUNG"


def _wj_id(db: Session, mandant_id: UUID, jahr: int) -> UUID | None:
    return db.execute(
        text("SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = :j"),
        {"m": mandant_id, "j": jahr},
    ).scalar()


# Die Verknuepfung Position -> Konto. Dieselbe Vorgehensweise wie in der BWA:
# das eigene Konto des Mandanten geht dem Standardkonto vor, und LATERAL mit
# LIMIT 1 trifft genau eines statt keines oder zweier.
_KONTO_JOIN = """
              JOIN LATERAL (
                       SELECT k.* FROM konto k
                        WHERE k.nummer = p.konto_nr
                          AND (k.mandant_id = b.mandant_id OR k.mandant_id IS NULL)
                        ORDER BY k.mandant_id NULLS LAST
                        LIMIT 1
                   ) k ON TRUE
"""

_ZEITRAUM = """
             WHERE b.mandant_id = :m
               AND COALESCE(b.wirtschaftliche_zuordnung_wj_id, b.wj_id) = :wj
"""


def besteuerungsart(
    db: Session, mandant_id: UUID, jahr: int
) -> tuple[str, list[str]]:
    """Kleinunternehmer nach § 19 UStG oder Regelbesteuerung?

    Das entscheidet, in welche Zeile die Erloese gehoeren: Zeile 12 fuer die
    Kleinunternehmerin, Zeile 15 bis 18 fuer alle anderen. Vorher war die
    Frage nirgends gestellt — `kleinunternehmer` wurde in dieser Datei nicht
    ein einziges Mal gelesen, und die Erloese landeten immer in Zeile 15.

    Massgeblich ist der Status am ENDE des Veranlagungszeitraums. Wechselt er
    im Jahr, ist die Zuordnung nicht mehr eindeutig — dann wird gewarnt statt
    still entschieden. Ein halbes Jahr § 19 und ein halbes Jahr Regelbesteuerung
    laesst sich mit einer Zeilenzuordnung ehrlich nicht abbilden.
    """
    warnungen: list[str] = []
    stichtag = date(jahr, 12, 31)

    zeilen = db.execute(
        text(
            """
            SELECT kleinunternehmer, gueltig_ab, gueltig_bis
              FROM mandant_ust_status
             WHERE mandant_id = :m
               AND gueltig_ab <= :bis
               AND (gueltig_bis IS NULL OR gueltig_bis >= :von)
             ORDER BY gueltig_ab
            """
        ),
        {"m": mandant_id, "von": date(jahr, 1, 1), "bis": stichtag},
    ).all()

    if not zeilen:
        warnungen.append(
            f"Für {jahr} ist kein Umsatzsteuer-Status hinterlegt. Die Auswertung "
            "geht von der Regelbesteuerung aus. Ist die Kleinunternehmerregelung "
            "nach § 19 UStG angewendet worden, gehören die Erlöse in Zeile 12 "
            "statt in Zeile 15 — bitte den Status am Mandanten nachtragen."
        )
        return "REGELBESTEUERUNG", warnungen

    letzte = zeilen[-1]
    art = "KLEINUNTERNEHMER" if letzte[0] else "REGELBESTEUERUNG"

    if len({z[0] for z in zeilen}) > 1:
        warnungen.append(
            f"Die Besteuerungsart hat im Jahr {jahr} gewechselt. Die Auswertung "
            f"ordnet alle Erlöse nach dem Stand am 31.12. zu "
            f"({'Kleinunternehmer § 19 UStG' if letzte[0] else 'Regelbesteuerung'}). "
            "Das Formular kennt für einen unterjährigen Wechsel keine Aufteilung — "
            "bitte die Zuordnung von Hand prüfen."
        )
    return art, warnungen


def _salden(
    db: Session, *, mandant_id: UUID, wj: UUID, jahr: int, art: str,
    spalte: str = "ABZIEHBAR",
) -> dict[str, Decimal]:
    """Die Zeilen, die sich aus dem Saldo eines Kontenbereichs ergeben.

    Je Spalte getrennt: Die Spalte NICHT_ABZIEHBAR der Zeilen 62 bis 67 wird
    ausgewiesen, aber nicht summiert (Migration 0034).

    Das Vorzeichen kommt aus der Kontenart und der Buchungsseite, nicht aus
    dem Betrag: Ein Ertragskonto im Haben ist positiv, im Soll negativ (etwa
    eine Erloesschmaelerung), und beim Aufwand umgekehrt. Ein ABS() waere
    hier der Anfang eines stillen Fehlers.
    """
    zeilen = db.execute(
        text(
            f"""
            SELECT m.zeile,
                   SUM(m.vorzeichen * CASE
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'S' THEN  p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'H' THEN -p.betrag
                       ELSE 0 END) AS summe
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              {_KONTO_JOIN}
              JOIN eur_mapping m
                ON m.veranlagungszeitraum = :jahr
               AND m.quelle = 'SALDO'
               AND m.spalte = :spalte
               AND (m.besteuerungsart_filter IS NULL
                    OR m.besteuerungsart_filter = :art)
               AND length(m.von_konto) = length(k.nummer)
               AND k.nummer BETWEEN m.von_konto AND m.bis_konto
              {_ZEITRAUM}
             GROUP BY m.zeile
            """
        ),
        {"m": mandant_id, "wj": wj, "jahr": jahr, "art": art, "spalte": spalte},
    ).all()
    return {z[0]: Decimal(z[1]).quantize(CENT, rounding=ROUND_HALF_UP) for z in zeilen}


def _zahlungsstroeme(
    db: Session, *, mandant_id: UUID, wj: UUID, jahr: int, art: str
) -> dict[str, Decimal]:
    """Die Zeilen, die sich aus Bewegungen EINER Richtung ergeben.

    Hier wird nicht saldiert, sondern gezaehlt, was in eine Richtung floss.
    Genau darauf kommt es bei den Umsatzsteuerzeilen an: Wer im selben Jahr
    1.000 Euro gezahlt und 300 Euro erstattet bekommen hat, traegt 1.000 in
    Zeile 58 und 300 in Zeile 18 — nicht 700 in einer der beiden.
    """
    zeilen = db.execute(
        text(
            f"""
            SELECT m.zeile, SUM(m.vorzeichen * p.betrag) AS summe
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              JOIN buchung_status s ON s.id = b.id
              {_KONTO_JOIN}
              JOIN eur_mapping m
                ON m.veranlagungszeitraum = :jahr
               AND m.quelle = 'ZAHLUNGSSTROM'
               AND m.richtung = p.soll_haben
               AND (m.besteuerungsart_filter IS NULL
                    OR m.besteuerungsart_filter = :art)
               AND length(m.von_konto) = length(k.nummer)
               AND k.nummer BETWEEN m.von_konto AND m.bis_konto
              {_ZEITRAUM}
               -- EUR-19-01: Ein stornierter Satz und sein Stornosatz heben sich
               -- auf. Gezaehlt wird eine Richtung, nicht saldiert; ohne diese
               -- Zeile blieb die Seite des stornierten Satzes stehen, waehrend
               -- die Gegenbuchung auf der anderen Seite verpuffte.
               AND NOT s.storniert
               AND NOT s.ist_stornobuchung
             GROUP BY m.zeile
            """
        ),
        {"m": mandant_id, "wj": wj, "jahr": jahr, "art": art},
    ).all()
    return {z[0]: Decimal(z[1]).quantize(CENT, rounding=ROUND_HALF_UP) for z in zeilen}


@dataclass
class DetailZeile:
    """Ein Betrag einer Formularzeile, aufgeteilt nach Gruppe und Monat
    (Einblick-Seite, EINBLICK-01). Summiert ueber Gruppe und Monat ergibt sich
    genau der Betrag, den `_salden`/`_zahlungsstroeme` fuer die Zeile liefern."""

    zeile: str
    block: str
    quelle: str
    gruppe: str
    monat: int
    betrag: Decimal
    ist_ust: bool


# Monat einer Position: Ein Storno zaehlt im Monat seiner Originalbuchung, damit
# sich beide im selben Monat aufheben; liegt das Datum ueber die wirtschaftliche
# Zuordnung ausserhalb des Jahres, zaehlt es im Randmonat.
_MONAT = """
        CASE WHEN EXTRACT(YEAR FROM COALESCE(o.buchungsdatum, b.buchungsdatum)) < :jahr THEN 1
             WHEN EXTRACT(YEAR FROM COALESCE(o.buchungsdatum, b.buchungsdatum)) > :jahr THEN 12
             ELSE EXTRACT(MONTH FROM COALESCE(o.buchungsdatum, b.buchungsdatum))::int END
"""

# Umsatzsteuer-Strom: Vorsteuer- und Umsatzsteuerkonten des SKR03. Nicht an der
# Bezeichnung der Formularzeile erkannt — „Umsatzsteuerpflichtige
# Betriebseinnahmen" enthaelt das Wort auch.
_IST_UST = """
        (length(k.nummer) = 4 AND (k.nummer BETWEEN '1570' AND '1599'
                                   OR k.nummer BETWEEN '1770' AND '1799'))
"""

_GRUPPE = """
        CASE WHEN z.block = 'BETRIEBSEINNAHMEN' THEN k.bezeichnung
             ELSE COALESCE(g.bezeichnung, 'Sonstiges') END
"""


def _detail(
    db: Session, *, mandant_id: UUID, wj: UUID, jahr: int, art: str
) -> list[DetailZeile]:
    """Dieselben Zuordnungen wie `_salden` (Spalte ABZIEHBAR) und
    `_zahlungsstroeme`, zusaetzlich nach Gruppe, Monat und USt-Konto getrennt."""
    gemeinsam = f"""
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              JOIN buchung_status s ON s.id = b.id
              LEFT JOIN buchung o ON o.id = b.stornobuchung_von_id
              {_KONTO_JOIN}
              LEFT JOIN bwa_gruppe g ON g.schluessel = k.bwa_position
    """
    saldo = db.execute(
        text(
            f"""
            SELECT m.zeile, z.block, 'SALDO', {_GRUPPE} AS gruppe, {_MONAT} AS monat,
                   SUM(m.vorzeichen * CASE
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'S' THEN  p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'H' THEN -p.betrag
                       ELSE 0 END) AS summe,
                   {_IST_UST} AS ist_ust
              {gemeinsam}
              JOIN eur_mapping m
                ON m.veranlagungszeitraum = :jahr
               AND m.quelle = 'SALDO'
               AND m.spalte = 'ABZIEHBAR'
               AND (m.besteuerungsart_filter IS NULL
                    OR m.besteuerungsart_filter = :art)
               AND length(m.von_konto) = length(k.nummer)
               AND k.nummer BETWEEN m.von_konto AND m.bis_konto
              JOIN eur_zeile z
                ON z.veranlagungszeitraum = :jahr AND z.zeile = m.zeile
              {_ZEITRAUM}
             GROUP BY 1, 2, 3, 4, 5, 7
            """
        ),
        {"m": mandant_id, "wj": wj, "jahr": jahr, "art": art},
    ).all()
    strom = db.execute(
        text(
            f"""
            SELECT m.zeile, z.block, 'ZAHLUNGSSTROM', {_GRUPPE} AS gruppe,
                   {_MONAT} AS monat, SUM(m.vorzeichen * p.betrag) AS summe,
                   {_IST_UST} AS ist_ust
              {gemeinsam}
              JOIN eur_mapping m
                ON m.veranlagungszeitraum = :jahr
               AND m.quelle = 'ZAHLUNGSSTROM'
               AND m.richtung = p.soll_haben
               AND (m.besteuerungsart_filter IS NULL
                    OR m.besteuerungsart_filter = :art)
               AND length(m.von_konto) = length(k.nummer)
               AND k.nummer BETWEEN m.von_konto AND m.bis_konto
              JOIN eur_zeile z
                ON z.veranlagungszeitraum = :jahr AND z.zeile = m.zeile
              {_ZEITRAUM}
               AND NOT s.storniert
               AND NOT s.ist_stornobuchung
             GROUP BY 1, 2, 3, 4, 5, 7
            """
        ),
        {"m": mandant_id, "wj": wj, "jahr": jahr, "art": art},
    ).all()
    return [
        DetailZeile(
            zeile=r[0], block=r[1], quelle=r[2], gruppe=r[3] or "Sonstiges",
            monat=int(r[4]),
            betrag=Decimal(r[5]).quantize(CENT, rounding=ROUND_HALF_UP),
            ist_ust=bool(r[6]),
        )
        for r in [*saldo, *strom]
    ]


def _ohne_zeile(
    db: Session, *, mandant_id: UUID, wj: UUID, jahr: int, art: str
) -> list[dict]:
    """Erfolgskonten mit Bewegung, die in keiner Formularzeile landen.

    Ohne diesen Block waere das Formular eine Luege durch Auslassung: Die
    Summen sehen vollstaendig aus, waehrend Betraege fehlen. Beim Finanzamt
    faellt so etwas erst in der Pruefung auf.
    """
    zeilen = db.execute(
        text(
            f"""
            SELECT k.nummer, k.bezeichnung, k.art,
                   SUM(CASE
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'S' THEN  p.betrag
                       ELSE -p.betrag END) AS summe
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              {_KONTO_JOIN}
              {_ZEITRAUM}
               AND k.art IN ('ERTRAG', 'AUFWAND')
               AND NOT EXISTS (
                   SELECT 1 FROM eur_mapping m
                    WHERE m.veranlagungszeitraum = :jahr
                      AND m.quelle = 'SALDO'
                      -- Derselbe Filter wie in der Aggregation. Ohne ihn
                      -- gilt ein Konto als zugeordnet, obwohl seine
                      -- Zuordnung fuer diese Besteuerungsart gar nicht gilt.
                      AND (m.besteuerungsart_filter IS NULL
                           OR m.besteuerungsart_filter = :art)
                      AND length(m.von_konto) = length(k.nummer)
                      AND k.nummer BETWEEN m.von_konto AND m.bis_konto
               )
             GROUP BY k.nummer, k.bezeichnung, k.art
             HAVING SUM(CASE
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'S' THEN  p.betrag
                       ELSE -p.betrag END) <> 0
             ORDER BY k.nummer
            """
        ),
        {"m": mandant_id, "wj": wj, "jahr": jahr, "art": art},
    ).all()
    return [
        {
            "konto_nr": z[0],
            "bezeichnung": z[1],
            "art": z[2],
            "betrag": str(Decimal(z[3]).quantize(CENT, rounding=ROUND_HALF_UP)),
        }
        for z in zeilen
    ]


def berechnen(db: Session, *, mandant_id: UUID, jahr: int) -> AnlageEUR:
    wj = _wj_id(db, mandant_id, jahr)
    if wj is None:
        raise ValueError(f"Für {jahr} ist kein Wirtschaftsjahr angelegt.")

    stamm = db.execute(
        text(
            "SELECT zeile, bezeichnung, block, erlaeuterung, fundstelle, verifiziert"
            "  FROM eur_zeile WHERE veranlagungszeitraum = :j ORDER BY reihenfolge"
        ),
        {"j": jahr},
    ).all()
    if not stamm:
        raise ValueError(
            f"Für den Veranlagungszeitraum {jahr} ist kein Formular hinterlegt. "
            f"Lege app/seed/eur_{jahr}.csv an und lade sie mit lade_eur.py."
        )

    # Erst die Besteuerungsart, dann die Zuordnung: Sie entscheidet, ob die
    # Erloese in Zeile 12 (§ 19 UStG) oder in die Zeilen 15 bis 18 gehoeren.
    art, art_warnungen = besteuerungsart(db, mandant_id, jahr)

    betraege = _salden(db, mandant_id=mandant_id, wj=wj, jahr=jahr, art=art)
    betraege.update(
        _zahlungsstroeme(db, mandant_id=mandant_id, wj=wj, jahr=jahr, art=art)
    )
    # Die Spalte „nicht abziehbar": ausgewiesen, nicht summiert.
    nicht_abziehbar = _salden(
        db, mandant_id=mandant_id, wj=wj, jahr=jahr, art=art, spalte="NICHT_ABZIEHBAR"
    )
    zeilen_mit_spalte = set(
        db.execute(
            text(
                "SELECT DISTINCT zeile FROM eur_mapping"
                " WHERE veranlagungszeitraum = :j AND spalte = 'NICHT_ABZIEHBAR'"
            ),
            {"j": jahr},
        ).scalars()
    )

    einnahmen = Decimal("0.00")
    ausgaben = Decimal("0.00")
    zeilen: list[Formularzeile] = []

    for zeile, bezeichnung, block, erl, fundstelle, verif in stamm:
        if block == "ERGEBNIS":
            continue
        betrag = betraege.get(zeile, Decimal("0.00"))
        if block == "BETRIEBSEINNAHMEN":
            einnahmen += betrag
        else:
            ausgaben += betrag
        # Zeilen ohne Betrag bleiben stehen. Beim Abschreiben ins Formular
        # ist eine leere Zeile eine Information — sie sagt, dass hier nichts
        # hingehoert, und nicht, dass sie vergessen wurde.
        zeilen.append(
            Formularzeile(
                zeile=zeile,
                bezeichnung=bezeichnung,
                block=block,
                betrag=betrag,
                erlaeuterung=erl,
                fundstelle=fundstelle,
                verifiziert=verif,
                nicht_abziehbar=(
                    nicht_abziehbar.get(zeile, Decimal("0.00"))
                    if zeile in zeilen_mit_spalte
                    else None
                ),
            )
        )

    gewinn = einnahmen - ausgaben
    summe_nicht_abziehbar = sum(nicht_abziehbar.values(), Decimal("0.00"))
    # Die Summenzeilen werden an ihrer amtlichen Bezeichnung erkannt, nicht an
    # der Nummer: 2025 waren es die Zeilen 23, 75 und 90, 2026 sind es 23, 76
    # und 91 (Vordruck 2026: neue Zeile 27). Eine feste Nummer hier hätte im
    # neuen Jahrgang still eine andere Zeile mit der Summe überschrieben.
    summen = {
        "Summe Betriebseinnahmen": einnahmen,
        "Summe Betriebsausgaben": ausgaben,
        "Übertrag (Summe/Differenz": gewinn,
    }

    def summe_fuer(bezeichnung: str) -> Decimal | None:
        for anfang, wert in summen.items():
            if bezeichnung.startswith(anfang):
                return wert
        return None

    for zeile, bezeichnung, block, erl, fundstelle, verif in stamm:
        wert = summe_fuer(bezeichnung) if block == "ERGEBNIS" else None
        if wert is None:
            continue
        zeilen.append(
            Formularzeile(
                zeile=zeile,
                bezeichnung=bezeichnung,
                block="ERGEBNIS",
                betrag=wert,
                erlaeuterung=erl,
                fundstelle=fundstelle,
                verifiziert=verif,
                ist_summe=True,
            )
        )

    offen = _ohne_zeile(db, mandant_id=mandant_id, wj=wj, jahr=jahr, art=art)

    # --- Kontrollrechnung ------------------------------------------------
    # Eine nachrechenbare Identitaet statt eines guten Gefuehls: Der
    # ausgewiesene Gewinn muss dem Ergebnis ALLER Erfolgskonten zuzueglich
    # der vier Umsatzsteuerzeilen entsprechen — abzueglich dessen, was keiner
    # Zeile zugeordnet ist. Geht die Rechnung nicht auf, stimmt etwas am
    # Mapping, und zwar so, dass man es sonst nicht sehen wuerde.
    alle_erfolg = db.execute(
        text(
            f"""
            SELECT COALESCE(SUM(CASE
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'H' THEN  p.betrag
                       WHEN k.art = 'ERTRAG'  AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'S' THEN -p.betrag
                       WHEN k.art = 'AUFWAND' AND p.soll_haben = 'H' THEN  p.betrag
                       ELSE 0 END), 0)
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              {_KONTO_JOIN}
              {_ZEITRAUM}
            """
        ),
        {"m": mandant_id, "wj": wj},
    ).scalar_one()
    ergebnis_netto = Decimal(alle_erfolg).quantize(CENT, rounding=ROUND_HALF_UP)

    # Die vier Umsatzsteuerzeilen, an ihrer amtlichen Bezeichnung erkannt.
    # Bis 14.10.2026 standen hier die Nummern 17, 18, 57 und 58 des
    # Vordrucks 2025 — im Vordruck 2026 ist 57 die Zeile „Übrige Schuldzinsen"
    # und die Zahlung an das Finanzamt steht in 59. Die Kontrolle lag damit
    # 2026 um jede Umsatzsteuer-Vorauszahlung daneben.
    ust_anfaenge = (
        "Vereinnahmte Umsatzsteuer",
        "Vom Finanzamt erstattete",
        "Gezahlte und nach § 15 UStG abziehbare Vorsteuer",
        "An das Finanzamt gezahlte",
    )
    ust_zeilen = {
        z.zeile for z in zeilen if z.bezeichnung.startswith(ust_anfaenge)
    }
    ust_wirkung = sum(
        (
            z.betrag if z.block == "BETRIEBSEINNAHMEN" else -z.betrag
            for z in zeilen
            if z.zeile in ust_zeilen
        ),
        Decimal("0.00"),
    )
    # Die WIRKUNG der nicht zugeordneten Konten auf den Gewinn: Ertrag plus,
    # Aufwand minus. `_ohne_zeile` liefert beide positiv; bis zum 25.09.2026
    # wurde die Summe ohne Vorzeichen abgezogen. Fuer einen Ertrag stimmte
    # das, fuer einen Aufwand lag die Kontrolle um das Doppelte daneben — bei
    # jeder Bewirtung um 2 × den nicht abziehbaren Anteil.
    nicht_erfasst = sum(
        (
            Decimal(o["betrag"]) if o["art"] == "ERTRAG" else -Decimal(o["betrag"])
            for o in offen
        ),
        Decimal("0.00"),
    )
    # Die Spalte „nicht abziehbar" ist Aufwand im Ergebnis aller Erfolgskonten,
    # mindert aber den ausgewiesenen Gewinn nicht — also wieder hinzurechnen.
    erwartet = ergebnis_netto + ust_wirkung - nicht_erfasst + summe_nicht_abziehbar
    differenz = (gewinn - erwartet).quantize(CENT, rounding=ROUND_HALF_UP)

    kontrolle = {
        "ergebnis_alle_erfolgskonten": str(ergebnis_netto),
        "wirkung_umsatzsteuerzeilen": str(ust_wirkung),
        "nicht_abziehbar": str(summe_nicht_abziehbar),
        "nicht_zugeordnet": str(nicht_erfasst),
        "erwarteter_gewinn": str(erwartet),
        "ausgewiesener_gewinn": str(gewinn),
        "differenz": str(differenz),
        "stimmt": differenz == 0,
    }

    verifiziert = db.execute(
        text(
            "SELECT bool_and(verifiziert) FROM eur_zeile"
            " WHERE veranlagungszeitraum = :j"
        ),
        {"j": jahr},
    ).scalar()
    # Zwei getrennte Aussagen: Die Zeilennummern koennen gegen den amtlichen
    # Vordruck geprueft sein, waehrend offen bleibt, welches Konto in welche
    # Zeile laeuft — der Vordruck nennt keine Konten.
    zuordnung_verifiziert = db.execute(
        text(
            "SELECT bool_and(verifiziert) FROM eur_mapping"
            " WHERE veranlagungszeitraum = :j"
        ),
        {"j": jahr},
    ).scalar()

    # Zeilennummern in den Hinweisen kommen aus dem Formularjahrgang selbst —
    # sie verschieben sich von Jahr zu Jahr (2026: Vorsteuer 58 statt 57).
    def nr(anfang: str) -> str:
        for zeile, bezeichnung, *_ in stamm:
            if bezeichnung.startswith(anfang):
                return zeile
        return "?"

    z_klein = nr("Betriebseinnahmen als umsatzsteuerlicher Kleinunternehmer")
    z_erloese = nr("Umsatzsteuerpflichtige Betriebseinnahmen")
    z_erstattet = nr("Vom Finanzamt erstattete")
    z_ust = nr("Vereinnahmte Umsatzsteuer")
    z_vst = nr("Gezahlte und nach § 15 UStG abziehbare Vorsteuer")
    z_geschenke = nr("Geschenke")
    z_beschraenkt = nr("Sonstige beschränkt abziehbare")

    hinweise = [
        "Zugeordnet wurde nach der Besteuerungsart "
        + (
            f"Kleinunternehmer (§ 19 UStG): Die Erlöse stehen in Zeile {z_klein}, "
            f"die Zeilen {z_erloese} bis {z_erstattet} bleiben leer."
            if art == "KLEINUNTERNEHMER"
            else f"Regelbesteuerung: Die Erlöse stehen in den Zeilen {z_erloese} "
            f"bis {z_erstattet}, Zeile {z_klein} bleibt leer."
        ),
        "Diese Aufstellung ist zum Abschreiben gedacht. Übermittelt wird nichts "
        "— den Weg über ELSTER gibt es hier noch nicht.",
        "Gerechnet wird brutto (§ 4 Abs. 3 EStG): Die vereinnahmte Umsatzsteuer "
        f"steht als Betriebseinnahme in Zeile {z_ust}, die gezahlte Vorsteuer als "
        f"Betriebsausgabe in Zeile {z_vst}. Deshalb weicht der Überschuss vom "
        "Betriebsergebnis der BWA ab — beide Zahlen sind richtig, sie "
        "beantworten verschiedene Fragen.",
        "Nicht abziehbare Betriebsausgaben mindern den Gewinn nicht. Der "
        f"Vordruck führt sie in der Spalte „nicht abziehbar“ der Zeilen "
        f"{z_geschenke} bis {z_beschraenkt} — dort stehen sie auch hier "
        "(Geschenke 4635 bis 4637, Bewirtung "
        "4654, Arbeitszimmer 4289, sonstige 4652) und gehen nicht in die Summe "
        "der Betriebsausgaben. Für 4397, 4655, 4672 und 4679 nennt die Anleitung "
        "die Zeile nicht eindeutig; sie stehen im Block der nicht zugeordneten "
        "Konten und sind beim Übertragen in ELSTER von Hand einzuordnen.",
        "Gekürzt wird nur, was über die Bewirtungs- oder Geschenkemaske "
        "gebucht wurde: Dort teilt die App auf abziehbar und nicht abziehbar "
        "auf (Bewirtung § 4 Abs. 5 Satz 1 Nr. 2 EStG, Geschenke § 4 Abs. 5 "
        "Satz 1 Nr. 1 EStG). Ein von Hand voll auf 4650 gebuchter "
        "Bewirtungsbeleg steht dagegen ungekürzt in Zeile 63 — die App kann "
        "ihm nicht ansehen, dass er zu teilen wäre.",
        "Investitionsabzugsbeträge sind nicht berücksichtigt. Der ausgewiesene "
        "Überschuss ist der Ausgangspunkt für die Erklärung, nicht ihr "
        "Ergebnis.",
        "Zeitlich zugeordnet wird nach Zahlung (§ 11 EStG), nicht nach "
        "Rechnungsdatum.",
    ]
    for warnung in reversed(art_warnungen):
        hinweise.insert(0, warnung)

    if not zuordnung_verifiziert:
        hinweise.insert(0, zuordnungs_vorbehalt(jahr))
    if not verifiziert:
        hinweise.insert(
            0,
            f"Die Zeilennummern für den Veranlagungszeitraum {jahr} sind NICHT "
            "gegen das amtliche Formular geprüft. Gleiche jede Zeile mit der "
            "amtlichen Anleitung ab, bevor du sie überträgst.",
        )
    if offen:
        hinweise.append(
            f"{len(offen)} Konten mit Bewegung sind keiner Formularzeile "
            f"zugeordnet (Erträge minus Aufwendungen: {nicht_erfasst} €). Sie "
            "stehen unten gesondert und fehlen im Überschuss."
        )
    if not kontrolle["stimmt"]:
        hinweise.append(
            f"Die Kontrollrechnung geht um {differenz} € nicht auf. Das deutet "
            "auf einen Fehler im Mapping hin — bitte prüfen, bevor du die "
            "Zahlen verwendest."
        )

    return AnlageEUR(
        veranlagungszeitraum=jahr,
        zeilen=zeilen,
        gewinn=gewinn,
        nicht_zugeordnet=offen,
        kontrolle=kontrolle,
        hinweise=hinweise,
        verifiziert=bool(verifiziert),
        zuordnung_verifiziert=bool(zuordnung_verifiziert),
        besteuerungsart=art,
    )


def zuordnungs_vorbehalt(jahr: int) -> str:
    """Der Vorbehalt zur Kontenzuordnung — an einer Stelle, weil Bildschirm und
    PDF dasselbe sagen muessen."""
    return (
        f"Welche Konten in welche Zeile laufen, ist für {jahr} NICHT gegen DATEV "
        "geprüft. Der amtliche Vordruck nennt keine Konten; die Zuordnung ist "
        "aus den Kontenbezeichnungen abgeleitet. Summe und Gewinn stimmen (siehe "
        "Kontrollrechnung) — ob ein Betrag in der richtigen Einzelzeile steht, "
        "prüfe beim Übertragen."
    )

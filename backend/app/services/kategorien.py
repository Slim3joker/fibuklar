"""Kategorien in Alltagssprache — die Einsteigerebene über dem Kontenrahmen.

Dieser Dienst **bucht nicht**. Er liefert nur, was in der Erfassungsmaske
stehen soll: Klartextname, dahinterliegendes Konto und die Antwort auf die
Frage, die sonst niemand beantwortet — *wo landet das in der Anlage EÜR?*

Gebucht wird anschließend über denselben Weg wie die Kontenmaske
(`buchen.buchen_zeilen`). Ein eigener Buchungsweg für Einsteiger wäre die
zweite Wahrheit neben der ersten, und die beiden würden auseinanderlaufen,
ohne dass es jemandem auffällt.

**Die EÜR-Zeile wird zur Laufzeit ermittelt, nicht gespeichert.** Sie hängt am
Formularjahrgang *und* an der Besteuerungsart: Dieselbe Erlöskategorie führt
bei einer Kleinunternehmerin in Zeile 12 und sonst in Zeile 15. Eine zweite,
eingefrorene Zuordnung neben `eur_mapping` wäre spätestens beim nächsten
Jahrgang falsch — und zwar still.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import eur as eur_dienst

RICHTUNGEN = ("AUSGABE", "EINNAHME", "ZAHLUNGSWEG")

_ABFRAGE = """
    SELECT k.schluessel, k.bezeichnung, k.erlaeuterung, k.richtung, k.konto_nr,
           k.steuerschluessel_vorschlag, k.suchbegriffe, k.verifiziert, k.quelle,
           ko.bezeichnung AS konto_bezeichnung,
           ko.verifiziert AS konto_verifiziert,
           m.zeile        AS eur_zeile,
           z.bezeichnung  AS eur_bezeichnung,
           z.verifiziert  AS eur_verifiziert
      FROM kategorie k
      LEFT JOIN konto ko
             ON ko.nummer = k.konto_nr AND ko.mandant_id IS NULL
      LEFT JOIN eur_mapping m
             ON m.veranlagungszeitraum = :jahr
            AND m.quelle = 'SALDO'
            AND (m.besteuerungsart_filter IS NULL
                 OR m.besteuerungsart_filter = :art)
            AND length(m.von_konto) = length(k.konto_nr)
            AND k.konto_nr BETWEEN m.von_konto AND m.bis_konto
      LEFT JOIN eur_zeile z
             ON z.veranlagungszeitraum = m.veranlagungszeitraum
            AND z.zeile = m.zeile
     WHERE k.gueltig_ab <= :stichtag
       AND (k.gueltig_bis IS NULL OR k.gueltig_bis >= :stichtag)
     ORDER BY k.richtung, k.reihenfolge, k.bezeichnung
"""


def _eintrag(z) -> dict:
    return {
        "schluessel": z.schluessel,
        "bezeichnung": z.bezeichnung,
        "erlaeuterung": z.erlaeuterung,
        "konto_nr": z.konto_nr,
        "konto_bezeichnung": z.konto_bezeichnung,
        # Zwei Vorbehalte, die nicht dasselbe sind: Die Zuordnung der Kategorie
        # zum Konto ist eine Entscheidung; die Bezeichnung des Kontos stammt
        # aus einer maschinellen Auswertung. Beide gehören sichtbar gemacht.
        "verifiziert": bool(z.verifiziert),
        "konto_verifiziert": bool(z.konto_verifiziert),
        "quelle": z.quelle,
        "steuerschluessel_vorschlag": z.steuerschluessel_vorschlag,
        "eur_zeile": z.eur_zeile,
        "eur_bezeichnung": z.eur_bezeichnung,
        "eur_verifiziert": bool(z.eur_verifiziert) if z.eur_zeile else None,
    }


def _formularjahrgang(db: Session, jahr: int) -> int | None:
    """Welcher Formularjahrgang beantwortet die Frage nach der EÜR-Zeile?

    Am liebsten der des Buchungsjahres. Den gibt es aber erst, wenn jemand
    `eur_<jahr>.csv` angelegt hat — und das amtliche Formular eines Jahres
    erscheint ohnehin erst im Folgejahr. Ohne Rückfall bliebe die Zeilenangabe
    im laufenden Jahr dauerhaft leer, also genau dort, wo gebucht wird.

    Der Rückfall auf den jüngsten vorhandenen Jahrgang ist deshalb die
    nützlichere Antwort — aber nur, wenn dabeisteht, dass es ein anderer
    Jahrgang ist. Die Zeilennummern ändern sich jährlich; eine stillschweigend
    übernommene Nummer wäre schlimmer als keine.
    """
    genau = db.execute(
        text("SELECT 1 FROM eur_zeile WHERE veranlagungszeitraum = :j LIMIT 1"),
        {"j": jahr},
    ).scalar()
    if genau:
        return jahr
    return db.execute(
        text("SELECT max(veranlagungszeitraum) FROM eur_zeile WHERE veranlagungszeitraum <= :j"),
        {"j": jahr},
    ).scalar()


def uebersicht(db: Session, *, mandant_id: UUID, jahr: int) -> dict:
    """Alle Kategorien, nach Richtung getrennt, mit ihrer EÜR-Zeile.

    Ein Aufruf statt dreier: Die Maske braucht immer die Ausgaben oder
    Einnahmen **und** die Zahlungswege — getrennte Aufrufe wären drei
    Rundreisen für eine Ansicht.
    """
    art, warnungen = eur_dienst.besteuerungsart(db, mandant_id, jahr)
    jahrgang = _formularjahrgang(db, jahr)

    if jahrgang is None:
        warnungen.append(
            "Für die Anlage EÜR ist noch kein Formularjahrgang hinterlegt. Die "
            "Kategorien zeigen deshalb keine Zeilenangabe. Anzulegen als "
            f"app/seed/eur_{jahr}.csv, zu laden mit lade_eur.py."
        )
    elif jahrgang != jahr:
        warnungen.append(
            f"Für {jahr} liegt noch kein Formular vor. Die Zeilenangaben stammen "
            f"aus dem Formular {jahrgang} und sind für {jahr} nur ein Anhaltspunkt "
            "— die Zeilennummern ändern sich jährlich."
        )

    zeilen = db.execute(
        text(_ABFRAGE),
        {"jahr": jahrgang, "art": art, "stichtag": f"{jahr}-12-31"},
    ).all()

    nach_richtung: dict[str, list[dict]] = {r: [] for r in RICHTUNGEN}
    for z in zeilen:
        if z.richtung in nach_richtung:
            nach_richtung[z.richtung].append(_eintrag(z))

    return {
        "veranlagungszeitraum": jahr,
        # Aus welchem Formularjahrgang die Zeilenangaben stammen. Weicht er vom
        # Buchungsjahr ab, steht das zusaetzlich in `hinweise`.
        "formularjahrgang": jahrgang,
        "besteuerungsart": art,
        "hinweise": warnungen,
        "ausgaben": nach_richtung["AUSGABE"],
        "einnahmen": nach_richtung["EINNAHME"],
        "zahlungswege": nach_richtung["ZAHLUNGSWEG"],
        # Ohne geladene Kategorien ist die Maske leer, und der Grund wäre nicht
        # zu erraten. Lieber eine Aussage als eine leere Liste.
        "geladen": bool(zeilen),
    }

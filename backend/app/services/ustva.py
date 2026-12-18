"""Umsatzsteuer-Voranmeldung — Berechnung aus den Buchungen des Meldezeitraums.

WICHTIG, und das ist keine Formalie: Diese Auswertung erzeugt eine VORSCHAU zum
Abschreiben, keine Übermittlung. Die Zahlen tippt der Nutzer selbst ins
ELSTER-Portal. Ein Direktversand kommt nach dem Sprint-Plan erst in MVP1 und
setzt die ERiC-Bibliothek voraus.

Die Zuordnung Buchung → Kennziffer kommt aus den STAMMDATEN
(steuerschluessel.ustva_kz_bemessung / ustva_kz_steuer), nicht aus dem Code.
Grund: Kennziffern ändern sich mit dem amtlichen Vordruck, und der Spec-Review
hat gezeigt, dass falsch zugeordnete Kennziffern der teuerste Fehlertyp in
diesem Produkt sind. Was nicht belegt ist, steht nicht im Code, sondern wird
als ungeklärt ausgewiesen.

Ein Steuerschlüssel ohne hinterlegte Kennziffer erscheint deshalb NICHT still
in einer beliebigen Zeile, sondern in einem eigenen Block "nicht zugeordnet" —
sichtbar und mit dem Hinweis, dass hier noch etwas fehlt. Eine stille
Falschzuordnung wäre in einer Voranmeldung erheblich schlimmer als eine
sichtbare Lücke.

ZEITLICHE ZUORDNUNG (S6.3, erste von vier Teilaufgaben)

Der Meldezeitraum wird NICHT über das Buchungsdatum abgegrenzt, sondern über
den Zeitpunkt, zu dem die Steuer entsteht. Bei Soll-Besteuerung ist das der
Voranmeldungszeitraum, in dem die LEISTUNG ausgeführt wurde
(§ 13 Abs. 1 Nr. 1a S. 1 UStG; Fundstelle im Projekt: docs/EUR_MVP0.md:135).
Die Regel steht als `_ENTSTEHUNG` genau einmal in dieser Datei.

Bei Ist-Besteuerung (§ 20 UStG) entsteht die Umsatzsteuer mit Ablauf des
Zeitraums, in dem das Entgelt VEREINNAHMT wurde (§ 13 Abs. 1 Nr. 1b UStG).
FibuKlar bucht nach dem Zuflussprinzip — Erlös gegen Bank oder Kasse, am Tag
der Zahlung. Für eine solche Buchung ist das Buchungsdatum die Vereinnahmung,
und Teilzahlungen, Anzahlungen und Skonto erledigen sich von selbst: Jede
Zahlung ist eine eigene Buchung mit eigenem Steueranteil. Offene Posten, wie
SPEC § 5 sie vorsah, braucht es dafür nicht (KORREKTUREN.md, UST-IST-01).

Was dieses Modell NICHT sieht, wird benannt statt geraten: eine
Umsatzbuchung, die kein Geldkonto (`konto.geldkonto`, Migration 0035)
berührt — etwa „Forderungen an Erlöse". Wann dort gezahlt wurde, steht
nirgends. Sie bleibt am Buchungsdatum und erscheint mit Belegnummer in
`ohne_zahlung`. Ausgenommen sind unentgeltliche Wertabgaben: Deren Steuer
entsteht mit der Ausführung, auch bei Ist-Besteuerung (§ 13 Abs. 1 Nr. 2
UStG), und die Maske bucht sie genau auf diesen Tag.

Die Annahme, auf der das ruht: Das Buchungsdatum einer Buchung über Bank oder
Kasse ist der Zahltag. Beim Bankimport ist es das per Konstruktion
(Buchungstag des Umsatzes); bei Handerfassung ist es die Angabe des Nutzers.

Zwei Teilaufgaben desselben Punktes S6.3 sind damit ausdrücklich NICHT
umgesetzt, und der Code sagt das an den betreffenden Stellen selbst:

- **Vorsteuer** (docs/EUR_MVP0.md:138): sie entsteht zum späteren der beiden
  Zeitpunkte Leistungsbezug und ordnungsgemäße Rechnung
  (§ 15 Abs. 1 S. 1 Nr. 1 UStG). Das ist eine andere Regel, und der
  Leistungszeitpunkt ist im Regelfall der frühere — die Vorsteuer würde
  durch eine pauschale Umstellung eine Periode nach vorn wandern. Sie
  bleibt deshalb am Buchungsdatum.
- **Anzahlungen** (docs/EUR_MVP0.md:136): entstehen abweichend mit
  Vereinnahmung, auch bei Soll-Besteuerung. FibuKlar kennzeichnet
  Anzahlungen nicht; sie werden wie jede andere Leistung zugeordnet.
  (Bei Ist-Besteuerung ist das kein Sonderfall: Dort zählt ohnehin die
  Zahlung.)

Eine Buchung aus der Zeit vor dieser Umstellung kann ein Leistungsdatum
tragen, das niemand erfasst hat: Der Buchungsdienst hat ein fehlendes
Leistungsdatum früher beim Schreiben durch das Buchungsdatum ersetzt. Für
solche Zeilen ist die Zuordnung unverändert richtig, der Zähler
„ohne Leistungsdatum" in den Hinweisen aber zu niedrig.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

# Der Zeitpunkt, nach dem der Meldezeitraum abgegrenzt wird. SQL-Fragment aus
# Spaltennamen und einem gebundenen Parameter, per f-String in die Abfragen
# interpoliert — dieselbe Bauform wie `_ZEITRAUM` in eur.py.
#
# Jede der drei Bedingungen hat einen eigenen Grund:
#
# `s.art = 'UST'` — belegt (docs/EUR_MVP0.md:135) ist ausschliesslich die
#   Entstehung der UMSATZsteuer bei Soll-Besteuerung. Fuer die Vorsteuer gilt
#   nach :138 der SPAETERE der Zeitpunkte Leistungsbezug und ordnungsgemaesse
#   Rechnung; das Leistungsdatum ist im Regelfall der FRUEHERE. Wuerde hier
#   pauschal umgestellt, wanderte die Vorsteuer eine Periode nach vorn — keine
#   Korrektur, sondern eine neue Falschzuordnung, und sie traefe den Regelfall.
#
# `:soll` — nur bei Soll-Besteuerung. Bei Ist-Besteuerung (:137) entsteht die
#   Steuer mit Vereinnahmung; die Leistung liegt nie NACH der Zahlung, das
#   Leistungsdatum zoege also systematisch WEG vom richtigen Zeitpunkt.
#
# `COALESCE(..., b.buchungsdatum)` — `leistungsdatum` ist nullable. Ohne den
#   Ersatzwert fiele eine Zeile mit NULL aus JEDEM Meldezeitraum heraus, und
#   zwar lautlos. Das Buchungsdatum ist hier kein Rechtssatz, sondern die
#   Zusicherung „nicht schlechter als vorher" — und es wird gezaehlt und in
#   den Hinweisen benannt, statt stillschweigend zu wirken.
_ENTSTEHUNG = (
    "CASE WHEN s.art = 'UST' AND CAST(:soll AS BOOLEAN)"
    "     THEN COALESCE(b.leistungsdatum, b.buchungsdatum)"
    "     ELSE b.buchungsdatum END"
)

# Auf welcher Buchungsseite eine Bemessungsgrundlage POSITIV zaehlt.
#
# Steht seit Migration 0031 als Stammdatum an jedem Schluessel
# (`ustva_richtung`). Vorher wurde es aus der Steuerart abgeleitet: Umsatz-
# steuer im Haben, alles andere im Soll. Das trifft Umsatz- und Vorsteuer und
# geht bei jedem steuerfreien AUSGANGSumsatz daneben — eine innergemeinschaft-
# liche Lieferung (Kz 41) oder eine nicht steuerbare Leistung an einen
# EU-Unternehmer (Kz 21) steht im Haben und waere mit MINUS im Formular
# gelandet. Aufgefallen ist es nie, weil bis dahin kein steuerfreier Schluessel
# eine Kennziffer trug.
#
# Der COALESCE haelt die alte Ableitung als Rueckfall: Eine Installation mit
# eigenen, noch nicht nachgezogenen Schluesseln rechnet weiter wie bisher,
# statt auf NULL zu laufen.
_VORZEICHEN = (
    "CASE WHEN COALESCE(s.ustva_richtung,"
    "                   CASE WHEN s.art = 'UST' THEN 'H' ELSE 'S' END)"
    "          = p.soll_haben THEN 1 ELSE -1 END"
)

from app.services.mandant import GESPERRTE_VORSTEUER_KENNZIFFERN


class UStVAFehler(ValueError):
    pass


@dataclass(frozen=True)
class Zeile:
    kennziffer: str
    bezeichnung: str
    betrag: Decimal
    art: str  # BEMESSUNG oder STEUER
    verifiziert: bool


def zeitraum_grenzen(jahr: int, monat: int | None, quartal: int | None) -> tuple[date, date]:
    if monat:
        if not 1 <= monat <= 12:
            raise UStVAFehler("Monat muss zwischen 1 und 12 liegen.")
        von = date(jahr, monat, 1)
        bis = date(jahr + (monat == 12), (monat % 12) + 1, 1)
    elif quartal:
        if not 1 <= quartal <= 4:
            raise UStVAFehler("Quartal muss zwischen 1 und 4 liegen.")
        erster = (quartal - 1) * 3 + 1
        von = date(jahr, erster, 1)
        bis = date(jahr + (erster + 3 > 12), ((erster + 2) % 12) + 1, 1)
    else:
        von, bis = date(jahr, 1, 1), date(jahr + 1, 1, 1)
    return von, bis


def berechnen(
    db: Session,
    mandant_id: UUID,
    jahr: int,
    monat: int | None = None,
    quartal: int | None = None,
) -> dict:
    """Aggregiert die Buchungen des Zeitraums nach UStVA-Kennziffern."""
    von, bis = zeitraum_grenzen(jahr, monat, quartal)

    # Beide Angaben aus derselben Abfrage — eine zweite waere eine zweite
    # Wahrheit ueber denselben Zeitraum.
    #
    # `.first()` statt `.scalar()`, und die None-Behandlung ist nicht Zierrat:
    # Der erste Statuszeitraum entsteht erst mit dem Mandanten, die Route nimmt
    # aber jedes Jahr entgegen. Fuer ein Jahr davor liefert die Abfrage nichts.
    zeile = db.execute(
        text(
            "SELECT kleinunternehmer, ust_verfahren FROM mandant_ust_status"
            " WHERE mandant_id = :m AND gueltig_ab <= :bis"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :von)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"m": mandant_id, "von": von, "bis": bis},
    ).first()
    kleinunternehmer, verfahren = zeile if zeile else (None, None)

    # Ohne hinterlegten Status wird NICHT auf Soll-Besteuerung geraten. Dann
    # bleibt es beim Buchungsdatum — dem bisherigen Verhalten — und ein Hinweis
    # sagt es. Das ist die konservative Wahl, keine belegte Regel.
    soll = verfahren == "SOLL"

    # Bemessungsgrundlagen und Steuerbeträge je Steuerschlüssel.
    # Stornierte Buchungen bleiben enthalten — ihre Gegenbuchung ebenso, beide
    # heben sich auf. Sie herauszufiltern würde dasselbe Ergebnis liefern, aber
    # die Nachvollziehbarkeit kosten.
    # Das Vorzeichen ergibt sich aus der Buchungsrichtung, nicht aus dem Betrag.
    #
    # Betraege sind immer positiv — auch beim Storno, das die Seiten spiegelt
    # statt Minusbetraege zu buchen. Wuerde hier nur summiert, wuerde eine
    # Stornobuchung die Zahllast ERHOEHEN statt sie zu mindern. Genau das ist
    # beim ersten Testlauf passiert: 380,00 statt -380,00.
    #
    # Umsatzsteuer entsteht im Haben (Erloesseite), Vorsteuer im Soll
    # (Aufwandsseite). Die jeweils andere Seite ist die Korrektur und zaehlt
    # negativ.
    zeilen = db.execute(
        text(
            f"""
            SELECT p.steuerschluessel,
                   s.bezeichnung,
                   s.art,
                   s.ustva_kz_bemessung,
                   s.ustva_kz_steuer,
                   s.verifiziert,
                   COALESCE(SUM(p.betrag * {_VORZEICHEN}), 0)                  AS bemessung,
                   COALESCE(SUM(COALESCE(p.steuerbetrag, 0) * {_VORZEICHEN}), 0) AS steuer,
                   s.ustva_kz_vorsteuer
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              -- Die zeitliche Gueltigkeit des Schluessels bleibt am
              -- Buchungsdatum: Der Buchungsdienst hat den Schluessel beim
              -- Erfassen gegen genau dieses Datum aufgeloest, die Auswertung
              -- liest ihn mit demselben Stichtag wieder. Welcher Stichtag
              -- fachlich massgeblich waere, ist im Projekt nicht belegt —
              -- unverifiziert, deshalb unveraendert.
              LEFT JOIN steuerschluessel s
                     ON s.schluessel = p.steuerschluessel
                    AND s.gueltig_ab <= b.buchungsdatum
                    AND (s.gueltig_bis IS NULL OR s.gueltig_bis >= b.buchungsdatum)
             WHERE b.mandant_id = :m
               AND {_ENTSTEHUNG} >= :von AND {_ENTSTEHUNG} < :bis
               AND p.steuerschluessel IS NOT NULL
               -- Ohne Steuersatz nur, wenn der Schluessel eine Kennziffer
               -- traegt.
               --
               -- Positionen ohne Satz sind die steuerfreien und die mit 0 %.
               -- Sie pauschal auszuschliessen war richtig, solange kein
               -- steuerfreier Schluessel eine Kennziffer hatte: Der
               -- Buchungssatz mit Schluessel 0 („ohne Umsatzsteuer") traegt
               -- ihn auf BEIDEN Seiten und erzeugte sonst eine
               -- Nullzeile im Block „nicht zugeordnet" — Laerm ohne Aussage.
               --
               -- Seit es Kz 60 (Ausgangsseite § 13b), Kz 21 (nicht steuerbare
               -- Leistung an EU-Unternehmer) und Kz 41 (innergemeinschaftliche
               -- Lieferung) gibt, waere derselbe Ausschluss aber ein stiller
               -- Verlust: Diese drei Umsaetze tragen naturgemaess keinen
               -- Steuersatz und gehoeren trotzdem ins Formular.
               AND (p.steuersatz IS NOT NULL
                    OR s.ustva_kz_bemessung IS NOT NULL
                    OR s.ustva_kz_steuer IS NOT NULL
                    OR s.ustva_kz_vorsteuer IS NOT NULL)
             GROUP BY p.steuerschluessel, s.bezeichnung, s.art,
                      s.ustva_kz_bemessung, s.ustva_kz_steuer, s.verifiziert,
                      s.ustva_kz_vorsteuer
             ORDER BY p.steuerschluessel
            """
        ),
        {"m": mandant_id, "von": von, "bis": bis, "soll": soll},
    ).all()

    # Die Sonde: wie viele Buchungen wandern durch die Umstellung IN diesen
    # Zeitraum hinein und wie viele HINAUS.
    #
    # Die zweite Richtung ist der Grund fuer eine eigene Abfrage. Ein Aggregat
    # ueber die Ergebnismenge oben sieht nur, was der Filter durchgelassen hat,
    # und koennte deshalb nur den Zeitraum melden, der eine Buchung GEWINNT.
    # Der Zeitraum, der eine verliert, saenke lautlos — und genau dessen Zahl
    # hat der Nutzer moeglicherweise schon ins ELSTER-Portal getippt. Die
    # ODER-Klammer im WHERE ist deshalb tragend.
    sonde = db.execute(
        text(
            f"""
            SELECT
              COUNT(DISTINCT b.id) FILTER (
                WHERE {_ENTSTEHUNG} >= :von AND {_ENTSTEHUNG} < :bis
                  AND NOT (b.buchungsdatum >= :von AND b.buchungsdatum < :bis)
              ) AS zugewandert,
              COUNT(DISTINCT b.id) FILTER (
                WHERE b.buchungsdatum >= :von AND b.buchungsdatum < :bis
                  AND NOT ({_ENTSTEHUNG} >= :von AND {_ENTSTEHUNG} < :bis)
              ) AS abgewandert,
              COUNT(DISTINCT b.id) FILTER (
                WHERE {_ENTSTEHUNG} >= :von AND {_ENTSTEHUNG} < :bis
                  AND s.art = 'UST'
              ) AS ust_im_zeitraum,
              COUNT(DISTINCT b.id) FILTER (
                WHERE {_ENTSTEHUNG} >= :von AND {_ENTSTEHUNG} < :bis
                  AND s.art = 'UST' AND b.leistungsdatum IS NULL
              ) AS ust_ohne_leistungsdatum,
              COUNT(DISTINCT b.id) FILTER (
                WHERE {_ENTSTEHUNG} >= :von AND {_ENTSTEHUNG} < :bis
                  AND s.art = 'UST' AND b.leistungsdatum > b.buchungsdatum
              ) AS leistung_nach_erfassung
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              LEFT JOIN steuerschluessel s
                     ON s.schluessel = p.steuerschluessel
                    AND s.gueltig_ab <= b.buchungsdatum
                    AND (s.gueltig_bis IS NULL OR s.gueltig_bis >= b.buchungsdatum)
             WHERE b.mandant_id = :m
               AND p.steuerschluessel IS NOT NULL
               -- Ohne Steuersatz nur, wenn der Schluessel eine Kennziffer
               -- traegt.
               --
               -- Positionen ohne Satz sind die steuerfreien und die mit 0 %.
               -- Sie pauschal auszuschliessen war richtig, solange kein
               -- steuerfreier Schluessel eine Kennziffer hatte: Der
               -- Buchungssatz mit Schluessel 0 („ohne Umsatzsteuer") traegt
               -- ihn auf BEIDEN Seiten und erzeugte sonst eine
               -- Nullzeile im Block „nicht zugeordnet" — Laerm ohne Aussage.
               --
               -- Seit es Kz 60 (Ausgangsseite § 13b), Kz 21 (nicht steuerbare
               -- Leistung an EU-Unternehmer) und Kz 41 (innergemeinschaftliche
               -- Lieferung) gibt, waere derselbe Ausschluss aber ein stiller
               -- Verlust: Diese drei Umsaetze tragen naturgemaess keinen
               -- Steuersatz und gehoeren trotzdem ins Formular.
               AND (p.steuersatz IS NOT NULL
                    OR s.ustva_kz_bemessung IS NOT NULL
                    OR s.ustva_kz_steuer IS NOT NULL
                    OR s.ustva_kz_vorsteuer IS NOT NULL)
               AND ((b.buchungsdatum >= :von AND b.buchungsdatum < :bis)
                 OR ({_ENTSTEHUNG} >= :von AND {_ENTSTEHUNG} < :bis))
            """
        ),
        {"m": mandant_id, "von": von, "bis": bis, "soll": soll},
    ).one()
    zugewandert, abgewandert, ust_gesamt, ust_ohne_ld, leistung_spaeter = sonde

    # Ist-Besteuerung: Umsatzbuchungen, an denen keine Zahlung haengt.
    #
    # Nur fuer sie ist das Buchungsdatum NICHT die Vereinnahmung. Sie bleiben
    # trotzdem in der Summe — herausnehmen hiesse, einen Umsatz, der sicher
    # irgendwann steuerpflichtig wird, aus JEDER Voranmeldung zu streichen.
    # Stattdessen wird jede einzeln benannt, mit Belegnummer, damit man sie
    # findet.
    #
    # Die Wertabgabe ist ausgenommen, und zwar auch ihr Storno: Ihre Steuer
    # entsteht mit der Ausfuehrung (§ 13 Abs. 1 Nr. 2 UStG), eine Zahlung
    # gibt es bei ihr nie. Ohne die Ausnahme stuende jede Privatnutzung in
    # dieser Liste — Laerm, der die echten Faelle verdeckt.
    ohne_zahlung: list[dict] = []
    if verfahren == "IST":
        ohne_zahlung = [
            {
                "buchung_id": str(z[0]),
                "beleg_nr": z[1],
                "buchungsdatum": z[2].isoformat(),
                "buchungstext": z[3],
            }
            for z in db.execute(
                text(
                    """
                    SELECT b.id, b.beleg_nr, b.buchungsdatum, b.buchungstext
                      FROM buchung b
                     WHERE b.mandant_id = :m
                       AND b.buchungsdatum >= :von AND b.buchungsdatum < :bis
                       AND EXISTS (
                             SELECT 1
                               FROM buchungsposition p
                               JOIN steuerschluessel s
                                 ON s.schluessel = p.steuerschluessel
                                AND s.gueltig_ab <= b.buchungsdatum
                                AND (s.gueltig_bis IS NULL
                                     OR s.gueltig_bis >= b.buchungsdatum)
                              WHERE p.buchung_id = b.id AND s.art = 'UST')
                       AND NOT EXISTS (
                             SELECT 1
                               FROM buchungsposition g
                               JOIN konto k
                                 ON k.nummer = g.konto_nr AND k.mandant_id IS NULL
                              WHERE g.buchung_id = b.id AND k.geldkonto)
                       AND NOT EXISTS (
                             SELECT 1 FROM wertabgabe w
                              WHERE w.buchung_id
                                    IN (b.id, b.stornobuchung_von_id))
                     ORDER BY b.buchungsdatum, b.beleg_nr
                    """
                ),
                {"m": mandant_id, "von": von, "bis": bis},
            ).all()
        ]

    zugeordnet: list[Zeile] = []
    offen: list[dict] = []
    # Was wegen § 19 UStG nicht ins Formular darf — benannt, nicht verschwiegen.
    gesperrt: list[dict] = []
    nicht_abziehbar = Decimal("0.00")
    umsatzsteuer = Decimal("0.00")
    vorsteuer = Decimal("0.00")

    for z in zeilen:
        (schluessel, bez, art, kz_bem, kz_st, verifiziert, bemessung, steuer,
         kz_vst) = z
        if not art:
            # ACHTUNG, das `continue` unten ist der Unterschied zum zweiten
            # Fall weiter unten: Hier wird die Summenbildung UEBERSPRUNGEN.
            # Der Betrag steht also weder im Formular NOCH in der Zahllast —
            # die Voranmeldung ist um ihn zu niedrig. Der Grund muss das
            # sagen; die Seite hat frueher pauschal das Gegenteil behauptet.
            offen.append(
                {
                    "steuerschluessel": schluessel,
                    "grund": (
                        "Der Steuerschlüssel ist für dieses Datum nicht "
                        "hinterlegt. Der Betrag fehlt deshalb im Formular UND "
                        "in der Zahllast — die Vorschau ist um ihn zu niedrig."
                    ),
                    "in_zahllast": False,
                    "bemessung": str(bemessung),
                    "steuer": str(steuer),
                }
            )
            continue

        # § 19 Abs. 1 S. 4 UStG schliesst den Vorsteuerabzug aus. Ohne diese
        # Sperre liefe die gebuchte Vorsteuer eines Kleinunternehmers in die
        # Zahllast und in Kennziffer 66 — die Voranmeldung wiese dann eine
        # Erstattung aus, auf die kein Anspruch besteht. Der Betrag
        # verschwindet nicht, er wird unten benannt: Nicht abziehbare
        # Vorsteuer ist Betriebsausgabe, keine Forderung ans Finanzamt.
        # Bei § 13b und beim innergemeinschaftlichen Erwerb faellt nur der
        # VORSTEUER-Teil weg, nicht die Meldung selbst: Die Steuer schuldet der
        # Kleinunternehmer trotzdem (§ 13b Abs. 5, § 1a UStG). Deshalb wird hier
        # nur die Kennziffer gestrichen und weitergerechnet, waehrend eine
        # gewoehnliche Vorsteuerzeile ganz herausfaellt.
        if kleinunternehmer and kz_vst:
            gesperrt.append(
                {
                    "steuerschluessel": schluessel,
                    "bezeichnung": bez,
                    "kennziffer": kz_vst,
                    "bemessung": str(bemessung),
                    "steuer": str(steuer),
                }
            )
            nicht_abziehbar += steuer
            kz_vst = None

        if kleinunternehmer and (art == "VST" or kz_st in GESPERRTE_VORSTEUER_KENNZIFFERN):
            gesperrt.append(
                {
                    "steuerschluessel": schluessel,
                    "bezeichnung": bez,
                    "kennziffer": kz_st,
                    "bemessung": str(bemessung),
                    "steuer": str(steuer),
                }
            )
            nicht_abziehbar += steuer
            continue

        # Zahllast bilden — unabhängig davon, ob eine Kennziffer hinterlegt ist.
        # Sonst würde eine fehlende Zuordnung die Summe stillschweigend verfälschen.
        if art == "UST":
            umsatzsteuer += steuer
        elif art == "VST":
            vorsteuer += steuer
        elif art in ("REVERSE_CHARGE", "IG_ERWERB"):
            # Die Steuer schuldet der Leistungsempfaenger — sie erhoeht die
            # Zahllast wie eine Umsatzsteuer (§ 13b Abs. 5, § 1a UStG). Besteht
            # daneben der Vorsteuerabzug, hebt er sie auf; dann ist der Vorgang
            # zahllastneutral, und genau das erwartet der Nutzer zu sehen.
            #
            # Dass beide Betraege trotzdem EINZELN in die Summen laufen und
            # nicht gegeneinander weggekuerzt werden, ist Absicht: Im Formular
            # stehen sie in verschiedenen Zeilen (47/85 gegen 67), und wer die
            # Vorschau abschreibt, braucht beide Zahlen.
            umsatzsteuer += steuer
            if kz_vst:
                vorsteuer += steuer

        if not kz_bem and not kz_st and not kz_vst:
            offen.append(
                {
                    "steuerschluessel": schluessel,
                    "bezeichnung": bez,
                    "grund": (
                        "Für diesen Schlüssel ist keine UStVA-Kennziffer hinterlegt. "
                        "Der Betrag zählt in die Zahllast, kann aber noch keiner "
                        "Formularzeile zugeordnet werden."
                    ),
                    # Anders als im Fall oben: Die Summenbildung ist hier
                    # bereits gelaufen.
                    "in_zahllast": True,
                    "bemessung": str(bemessung),
                    "steuer": str(steuer),
                }
            )
            continue

        if kz_bem:
            zugeordnet.append(
                Zeile(kz_bem, f"{bez} — Bemessungsgrundlage", bemessung, "BEMESSUNG", verifiziert)
            )
        if kz_st:
            zugeordnet.append(Zeile(kz_st, f"{bez} — Steuer", steuer, "STEUER", verifiziert))
        if kz_vst:
            # Die Vorsteuer aus derselben Leistung: Kz 67 bei § 13b, Kz 61 beim
            # innergemeinschaftlichen Erwerb. Betragsgleich mit der
            # geschuldeten Steuer — es ist dieselbe Steuer, einmal geschuldet
            # und einmal abziehbar.
            zugeordnet.append(
                Zeile(kz_vst, f"{bez} — Vorsteuer daraus", steuer, "VORSTEUER", verifiziert)
            )

    # Gleiche Kennziffern zusammenfassen.
    #
    # Das Formular hat je Kennziffer GENAU EINE Zeile. Vorsteuer aus dem
    # Regelsatz und aus dem ermaessigten Satz laufen beide in Kennziffer 66 —
    # wuerden sie hier getrennt stehen bleiben, traegt der Nutzer den zweiten
    # Wert ueber den ersten und meldet zu wenig Vorsteuer an.
    gebuendelt: dict[str, Zeile] = {}
    for z in zugeordnet:
        vorhanden = gebuendelt.get(z.kennziffer)
        if vorhanden is None:
            gebuendelt[z.kennziffer] = z
        else:
            gebuendelt[z.kennziffer] = Zeile(
                kennziffer=z.kennziffer,
                # Bei mehreren Quellen die Kennziffer selbst benennen statt
                # eine der Einzelbezeichnungen willkuerlich zu bevorzugen.
                bezeichnung=(
                    "Summe mehrerer Steuerschlüssel"
                    if vorhanden.art == z.art
                    else vorhanden.bezeichnung
                ),
                betrag=vorhanden.betrag + z.betrag,
                art=vorhanden.art,
                # Eine ungeprüfte Quelle macht die ganze Summe ungeprüft.
                verifiziert=vorhanden.verifiziert and z.verifiziert,
            )
    zugeordnet = list(gebuendelt.values())

    zahllast = umsatzsteuer - vorsteuer

    hinweise: list[str] = []
    if kleinunternehmer:
        # Befund UST-05: § 19 UStG befreit nur von der Steuer auf die eigenen
        # Ausgangsumsätze — nicht von § 13b und nicht von der Erwerbsbesteuerung.
        hat_reverse_charge = any(
            z[2] in ("REVERSE_CHARGE", "IG_ERWERB") for z in zeilen if z[2]
        )
        if hat_reverse_charge:
            hinweise.append(
                "Als Kleinunternehmer bist du grundsätzlich von der Umsatzsteuer auf "
                "eigene Umsätze befreit — nicht aber von der Steuerschuldnerschaft "
                "als Leistungsempfänger (§ 13b UStG) und nicht von der "
                "Erwerbsbesteuerung. Für diesen Zeitraum liegen solche Vorgänge vor, "
                "deshalb ist eine Voranmeldung abzugeben. Ein Vorsteuerabzug besteht "
                "dabei nicht."
            )
        else:
            hinweise.append(
                "Als Kleinunternehmer nach § 19 UStG ist für diesen Zeitraum keine "
                "Voranmeldung abzugeben, solange keine Vorgänge nach § 13b UStG und "
                "kein innergemeinschaftlicher Erwerb vorliegen."
            )

        if gesperrt:
            hinweise.append(
                f"{nicht_abziehbar} € gebuchte Vorsteuer bleiben unberücksichtigt: "
                "§ 19 Abs. 1 Satz 4 UStG schließt den Vorsteuerabzug aus. Die "
                "Kennziffern 61, 66 und 67 bleiben deshalb leer. Der Betrag ist "
                "nicht verloren — er gehört als Teil der Anschaffungskosten auf das "
                "jeweilige Aufwandskonto und mindert dort den Gewinn."
            )

    if offen:
        hinweise.append(
            f"{len(offen)} Steuerschlüssel lassen sich noch keiner Formularzeile "
            "zuordnen. Die Beträge sind in der Zahllast enthalten, fehlen aber im "
            "Formular — vor der Abgabe klären."
        )

    if any(not z.verifiziert for z in zugeordnet):
        hinweise.append(
            "Mindestens eine Kennziffernzuordnung ist noch nicht gegen den amtlichen "
            "Vordruck geprüft. Bitte vor der Abgabe kontrollieren."
        )

    # --- Zeitliche Zuordnung ------------------------------------------------
    # Alle vier Hinweise sind BEDINGT. Ein Satz, der in jeder Voranmeldung
    # steht, wird nach der dritten nicht mehr gelesen; die allgemeine Regel
    # steht deshalb im Moduldocstring und am Eingabefeld, nicht hier.
    if zugewandert or abgewandert:
        teile = []
        if zugewandert:
            teile.append(
                f"{zugewandert} Buchung(en) zählen in diesen Zeitraum, obwohl sie "
                "in einem anderen erfasst wurden"
            )
        if abgewandert:
            teile.append(
                f"{abgewandert} Buchung(en) wurden in diesem Zeitraum erfasst, "
                "zählen aber in einen anderen"
            )
        hinweise.append(
            "Zeitliche Zuordnung: "
            + " — ".join(teile)
            + ". Maßgeblich ist der Voranmeldungszeitraum, in dem die Leistung "
            "ausgeführt wurde (§ 13 Abs. 1 Nr. 1a S. 1 UStG), nicht der Tag der "
            "Erfassung. Wurde für einen dieser Zeiträume schon eine Voranmeldung "
            "abgegeben, weicht sie von dieser Vorschau ab."
        )

    # Die beiden folgenden Hinweise handeln vom Leistungsdatum. Das zaehlt nur
    # bei Soll-Besteuerung; bei Ist-Besteuerung oder ohne Status behaupteten
    # sie einen Ersatzwert, der gar nicht wirkt.
    if soll and ust_ohne_ld:
        hinweise.append(
            f"Bei {ust_ohne_ld} von {ust_gesamt} umsatzsteuerpflichtigen Buchungen "
            "ist kein Leistungsdatum erfasst; für sie zählt ersatzweise das "
            "Buchungsdatum. Bei Buchungen aus der Zeit vor dieser Umstellung kann "
            "ein eingetragenes Leistungsdatum ebenfalls nur dieser Ersatzwert sein "
            "— für ältere Zeiträume ist die Zahl also eher zu niedrig."
        )

    if soll and leistung_spaeter:
        hinweise.append(
            f"Bei {leistung_spaeter} Buchung(en) liegt das Leistungsdatum NACH dem "
            "Buchungsdatum. Handelt es sich dabei um eine Anzahlung, entsteht die "
            "Steuer abweichend schon mit der Vereinnahmung "
            "(§ 13 Abs. 1 Nr. 1a S. 4 UStG). FibuKlar kennzeichnet Anzahlungen "
            "nicht und ordnet sie wie jede andere Leistung zu — hier selbst prüfen."
        )

    if ohne_zahlung:
        nummern = ", ".join(str(z["beleg_nr"]) for z in ohne_zahlung[:10])
        if len(ohne_zahlung) > 10:
            nummern += f" und {len(ohne_zahlung) - 10} weitere"
        hinweise.append(
            f"Ist-Besteuerung: {len(ohne_zahlung)} Buchung(en) mit Umsatzsteuer "
            f"laufen über kein Bank- oder Kassenkonto (Beleg {nummern}). Die "
            "Steuer entsteht erst mit der Zahlung (§ 13 Abs. 1 Nr. 1b UStG) — "
            "wann gezahlt wurde, ist hier nicht erfasst. Sie sind nach dem "
            "Buchungsdatum zugeordnet. Stimmt der Zahlungszeitraum nicht, "
            "stornieren und mit dem Zahltag gegen das Geldkonto neu buchen."
        )
    if verfahren is None:
        hinweise.append(
            "Für diesen Zeitraum ist kein Umsatzsteuer-Status hinterlegt. Die "
            "Zuordnung erfolgt deshalb nach dem Buchungsdatum."
        )

    # `bis` ist der erste Tag NACH dem Zeitraum (so wird oben gefiltert).
    # Angezeigt wird der letzte Tag davor.
    letzter_tag = date.fromordinal(bis.toordinal() - 1)

    return {
        "zeitraum": {
            "von": von.isoformat(),
            "bis": letzter_tag.isoformat(),
            "bezeichnung": (
                f"{monat:02d}/{jahr}" if monat else (f"Q{quartal}/{jahr}" if quartal else str(jahr))
            ),
        },
        "kleinunternehmer": bool(kleinunternehmer),
        # Wonach gerechnet wurde. Sichtbar, damit ein Leser und ein Test nicht
        # raten muessen — und damit auffaellt, wenn hier None steht.
        "ust_verfahren": verfahren,
        # Was wegen § 19 UStG nicht ins Formular durfte. Sichtbar, damit
        # niemand den fehlenden Vorsteuerbetrag fuer einen Fehler haelt.
        "gesperrt": gesperrt,
        "nicht_abziehbare_vorsteuer": str(nicht_abziehbar),
        "zeilen": [
            {
                "kennziffer": z.kennziffer,
                "bezeichnung": z.bezeichnung,
                "betrag": str(z.betrag),
                "art": z.art,
                "verifiziert": z.verifiziert,
            }
            for z in sorted(zugeordnet, key=lambda x: x.kennziffer)
        ],
        "nicht_zugeordnet": offen,
        # Nur bei Ist-Besteuerung gefuellt: Umsatzbuchungen ohne Zahlung, deren
        # Zeitraum deshalb nicht feststeht. In der Summe enthalten.
        "ohne_zahlung": ohne_zahlung,
        "summen": {
            "umsatzsteuer": str(umsatzsteuer),
            "vorsteuer": str(vorsteuer),
            "zahllast": str(zahllast),
            # Die Zahllast hat im Vordruck eine eigene Kennziffer. Sie stand
            # bisher nirgends, und wer die Vorschau abschreibt, sucht sie —
            # es ist das Feld, in das am Ende die Zahl kommt. Sie ist wie
            # alle anderen Kennziffern dieses Projekts noch nicht gegen den
            # amtlichen Vordruck geprueft (Fundstelle: EUR_MVP0.md S6.2).
            "zahllast_kennziffer": "83",
            "zahllast_kennziffer_verifiziert": False,
            "erstattung": zahllast < 0,
        },
        "hinweise": hinweise,
        "abgabe": (
            "Diese Aufstellung ist eine Vorschau zum Abschreiben. Die Zahlen sind "
            "selbst ins ELSTER-Portal einzutragen — FibuKlar übermittelt nichts."
        ),
    }

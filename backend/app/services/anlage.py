"""Anlagegüter und Abschreibung.

Wer einen Laptop für 1.400 € kauft, hat im Kaufjahr nicht 1.400 € Aufwand.
Das Gerät hält mehrere Jahre, und über diese Jahre wird der Preis verteilt.
Steuerlich heißt das Absetzung für Abnutzung, kurz AfA.

Vier Wege, abhängig vom Nettowert — die Grenzen stehen in `afa_grenze` und
sind Daten, weil der Gesetzgeber sie ändert:

    bis 250 €        sofort Aufwand, kein Verzeichnis
    250,01–800 €     geringwertiges Wirtschaftsgut, voll im Kaufjahr,
                     aber verzeichnispflichtig (§ 6 Abs. 2 EStG)
    250,01–1.000 €   wahlweise Sammelposten, fünf Jahre (§ 6 Abs. 2a EStG)
    darüber          linear über die Nutzungsdauer (§ 7 Abs. 1 EStG)

Zwei Feinheiten, an denen eine Abschreibung falsch wird:

**Monatsgenau, aber nur bei der linearen AfA.** Ein im September gekaufter
Laptop wird im ersten Jahr nur mit vier Zwölfteln abgeschrieben — ab dem
Anschaffungsmonat, § 7 Abs. 1 Satz 4 EStG. Der Sammelposten wird dagegen als
nicht monatsgenau behandelt: im Jahr der Bildung volles Fünftel, gleich in
welchem Monat gekauft wurde. Ob monatsgenau gerechnet wird, steht je Methode
in `afa_methode.pro_rata` und nicht als Sonderfall im Code.

> **Zu verifizieren:** Sowohl die Nicht-Monatsgenauigkeit des Sammelpostens
> als auch die Behandlung im Abgangsjahr sind hier angenommen, nicht gegen
> eine amtliche Quelle geprüft. Sie stehen als Daten in `afa_methode` und
> tragen dort `verifiziert = false`.

**Die Summe muss stimmen.** 1.400 € auf drei Jahre sind 466,666… € im Jahr.
Rundet man jedes Jahr für sich, bleibt am Ende ein Cent übrig oder fehlt —
und das Gerät steht ewig mit 0,01 € in den Büchern. Deshalb wird das letzte
Jahr nicht gerechnet, sondern als Rest gebildet: Anschaffungskosten minus
alles, was vorher abgeschrieben wurde.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sperre
from app.services.buchen import BuchungsFehler

CENT = Decimal("0.01")

SAMMELPOSTEN = "SAMMELPOSTEN"

# Die drei Faelle der Anleitung zur Anlage EÜR, Zeile 38.
ABGANG_GRUENDE = {
    "VERKAUF": "Verkauf",
    "ENTNAHME": "Entnahme ins Privatvermögen",
    "VERSCHROTTUNG": "Verschrottung / Zerstörung",
}

# SKR03 „Anlagenabgaenge … (Restbuchwert bei Buchverlust)". Die Anlage EÜR kennt
# keinen Buchverlust und -gewinn — der Erloes steht in Zeile 19, der
# Restbuchwert in Zeile 38. Die Buchgewinn-Konten 2315/2316 fuehren dorthin
# genauso; welches der beiden gewaehlt wird, aendert keine Zahl im Formular.
RESTBUCHWERT_SACHANLAGEN = "2310"
RESTBUCHWERT_IMMATERIELL = "2311"


@dataclass
class Jahresanteil:
    """Ein Jahr des Abschreibungsplans."""

    jahr: int
    monate: int
    betrag: Decimal
    restbuchwert: Decimal
    gebucht: bool = False
    buchung_id: UUID | None = None


@dataclass
class Methodenvorschlag:
    methode: str
    bezeichnung: str
    erlaeuterung: str | None
    rechtsgrundlage: str
    verzeichnispflicht: bool
    aufwandskonto: str
    anlagekonto: str | None
    nutzungsdauer_noetig: bool
    alternativen: list[dict]
    hinweise: list[str]
    verifiziert: bool


def _grenze(db: Session, schluessel: str, am: date) -> Decimal | None:
    """Die zum Anschaffungstag geltende Wertgrenze.

    Bewusst datumsabhaengig, weil der Gesetzgeber diese Grenzen aendert: Ein
    vor Jahren gekauftes Geraet muss sich nach der damals geltenden Grenze
    richten, nicht nach der heutigen.

    Gibt None zurueck, wenn fuer den Tag keine Grenze hinterlegt ist —
    `afa_stammdaten.csv` enthaelt derzeit nur Werte ab 2018. Fuer aeltere
    Anschaffungen bricht `methode_vorschlagen` deshalb mit einer Meldung ab,
    statt eine falsche Grenze zu unterstellen.
    """
    return db.execute(
        text(
            "SELECT betrag FROM afa_grenze"
            " WHERE schluessel = :s AND gueltig_ab <= :d"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :d)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"s": schluessel, "d": am},
    ).scalar()


def _methode(db: Session, schluessel: str) -> dict:
    zeile = db.execute(
        text(
            "SELECT schluessel, bezeichnung, erlaeuterung, pro_rata, dauer_jahre,"
            " aufwandskonto, anlagekonto, verzeichnispflicht, rechtsgrundlage,"
            " verifiziert FROM afa_methode WHERE schluessel = :s"
        ),
        {"s": schluessel},
    ).first()
    if not zeile:
        raise BuchungsFehler(f"Die Abschreibungsmethode {schluessel} ist nicht hinterlegt.")
    return {
        "schluessel": zeile[0],
        "bezeichnung": zeile[1],
        "erlaeuterung": zeile[2],
        "pro_rata": zeile[3],
        "dauer_jahre": zeile[4],
        "aufwandskonto": zeile[5],
        "anlagekonto": zeile[6],
        "verzeichnispflicht": zeile[7],
        "rechtsgrundlage": zeile[8],
        "verifiziert": zeile[9],
    }


def methode_vorschlagen(
    db: Session, *, netto: Decimal, anschaffungsdatum: date
) -> Methodenvorschlag:
    """Schlaegt anhand des Nettowerts die Abschreibungsmethode vor.

    Vorschlag, nicht Vorgabe: Zwischen GWG und Sammelposten besteht ein
    echtes steuerliches Wahlrecht, und der Nutzer darf auch freiwillig
    linear abschreiben. Deshalb kommen die zulaessigen Alternativen mit.
    """
    sofort_bis = _grenze(db, "SOFORTAUFWAND_BIS", anschaffungsdatum)
    gwg_bis = _grenze(db, "GWG_BIS", anschaffungsdatum)
    pool_von = _grenze(db, "SAMMELPOSTEN_VON", anschaffungsdatum)
    pool_bis = _grenze(db, "SAMMELPOSTEN_BIS", anschaffungsdatum)

    fehlend = [
        n
        for n, w in (
            ("SOFORTAUFWAND_BIS", sofort_bis),
            ("GWG_BIS", gwg_bis),
            ("SAMMELPOSTEN_VON", pool_von),
            ("SAMMELPOSTEN_BIS", pool_bis),
        )
        if w is None
    ]
    if fehlend:
        raise BuchungsFehler(
            "Für den "
            f"{anschaffungsdatum.isoformat()} sind keine Wertgrenzen hinterlegt "
            f"({', '.join(fehlend)}). Bitte afa_stammdaten.csv ergänzen."
        )

    hinweise: list[str] = []
    alternativen: list[dict] = []

    if netto <= sofort_bis:
        gewaehlt = "SOFORTAUFWAND"
        hinweise.append(
            f"Bis {sofort_bis} € netto ist der volle Betrag sofort Aufwand. "
            "Ein Verzeichnis ist dafür nicht zu führen — erfasst werden darf "
            "das Gut trotzdem, wenn du den Überblick behalten willst."
        )
    elif netto <= gwg_bis:
        gewaehlt = "GWG"
        hinweise.append(
            f"Zwischen {sofort_bis} € und {gwg_bis} € netto besteht ein Wahlrecht: "
            "Sofortabschreibung als geringwertiges Wirtschaftsgut oder Sammelposten "
            "über fünf Jahre. Zu prüfen: Nach verbreiteter Auffassung ist dieses "
            "Wahlrecht für alle Güter eines Jahres einheitlich auszuüben. FibuKlar "
            "erzwingt das nicht und lässt je Gut eine eigene Wahl zu — sprich das "
            "mit deiner Steuerberatung ab, bevor du beide Wege im selben Jahr nutzt."
        )
        if pool_von <= netto <= pool_bis:
            alternativen.append({"methode": "SAMMELPOSTEN", "grund": "Wahlrecht § 6 Abs. 2a EStG"})
        alternativen.append({"methode": "LINEAR", "grund": "freiwillig über die Nutzungsdauer"})
    elif netto <= pool_bis:
        # Über der GWG-Grenze, aber noch im Sammelposten-Bereich: Hier ist der
        # Sammelposten der einzige Weg zur beschleunigten Abschreibung.
        gewaehlt = "SAMMELPOSTEN"
        hinweise.append(
            f"Über {gwg_bis} € netto ist die Sofortabschreibung nicht mehr möglich. "
            f"Bis {pool_bis} € kann stattdessen ein Sammelposten gebildet werden, "
            "der über fünf Jahre aufgelöst wird — sonst die lineare AfA."
        )
        alternativen.append({"methode": "LINEAR", "grund": "über die Nutzungsdauer"})
    else:
        gewaehlt = "LINEAR"
        hinweise.append(
            f"Über {pool_bis} € netto wird linear über die betriebsgewöhnliche "
            "Nutzungsdauer abgeschrieben, im Anschaffungsjahr nur anteilig ab dem "
            "Anschaffungsmonat."
        )

    m = _methode(db, gewaehlt)
    if not m["verifiziert"]:
        hinweise.append(
            "Die Wertgrenzen und Nutzungsdauern sind noch nicht gegen die amtliche "
            "Quelle geprüft. Prüfe sie, bevor du dich auf die Zahlen verlässt."
        )

    return Methodenvorschlag(
        methode=m["schluessel"],
        bezeichnung=m["bezeichnung"],
        erlaeuterung=m["erlaeuterung"],
        rechtsgrundlage=m["rechtsgrundlage"],
        verzeichnispflicht=m["verzeichnispflicht"],
        aufwandskonto=m["aufwandskonto"],
        anlagekonto=m["anlagekonto"],
        nutzungsdauer_noetig=m["dauer_jahre"] is None,
        alternativen=alternativen,
        hinweise=hinweise,
        verifiziert=m["verifiziert"],
    )


def nutzungsdauer_vorschlagen(db: Session, suche: str) -> list[dict]:
    """Sucht Vorschlagswerte fuer die Nutzungsdauer."""
    zeilen = db.execute(
        text(
            "SELECT stichwort, jahre, anlagekonto, aufwandskonto, fundstelle,"
            " verifiziert FROM afa_nutzungsdauer"
            " WHERE stichwort ILIKE :q ORDER BY stichwort LIMIT 20"
        ),
        {"q": f"%{suche}%"},
    ).all()
    return [
        {
            "stichwort": z[0],
            "jahre": z[1],
            "anlagekonto": z[2],
            "aufwandskonto": z[3],
            "fundstelle": z[4],
            "verifiziert": z[5],
        }
        for z in zeilen
    ]


def plan_berechnen(
    *,
    ak_netto: Decimal,
    anschaffungsdatum: date,
    nutzungsdauer_jahre: int | None,
    pro_rata: bool,
    dauer_jahre: int | None,
    abgang_datum: date | None = None,
) -> list[Jahresanteil]:
    """Berechnet den Abschreibungsplan.

    Die Rundung ist der heikle Teil. Jedes Jahr wird auf den Cent gerundet,
    das LETZTE Jahr aber nicht gerechnet, sondern als Rest gebildet. Nur so
    ergibt die Summe exakt die Anschaffungskosten und der Restbuchwert genau
    null — statt eines Cents, der ewig stehen bleibt.
    """
    dauer = dauer_jahre or nutzungsdauer_jahre
    if not dauer or dauer < 1:
        raise BuchungsFehler(
            "Für diese Methode wird eine Nutzungsdauer in Jahren gebraucht."
        )

    startjahr = anschaffungsdatum.year
    if pro_rata:
        # § 7 Abs. 1 Satz 4 EStG: ab dem Anschaffungsmonat, dieser zaehlt mit.
        monate_erstjahr = 13 - anschaffungsdatum.month
    else:
        monate_erstjahr = 12

    # Die Restmonate schieben die Abschreibung ins Folgejahr hinaus: Ein im
    # September gekaufter Laptop mit drei Jahren Nutzungsdauer ist erst im
    # vierten Kalenderjahr fertig.
    anzahl_jahre = dauer + (1 if monate_erstjahr < 12 else 0)

    jahres_afa = ak_netto / Decimal(dauer)
    anteile: list[Jahresanteil] = []
    bereits = Decimal("0.00")

    for i in range(anzahl_jahre):
        jahr = startjahr + i
        if i == 0:
            monate = monate_erstjahr
        elif i == anzahl_jahre - 1 and monate_erstjahr < 12:
            monate = 12 - monate_erstjahr
        else:
            monate = 12

        if i == anzahl_jahre - 1:
            # Restwert statt Rechnung — sonst geht die Summe nicht auf.
            betrag = ak_netto - bereits
        else:
            betrag = (jahres_afa * Decimal(monate) / Decimal(12)).quantize(
                CENT, rounding=ROUND_HALF_UP
            )

        # Ein Abgang beendet die Abschreibung. Wie im Abgangsjahr gerechnet
        # wird, haengt an derselben Eigenschaft wie das Anschaffungsjahr:
        # Nur eine monatsgenaue Methode wird auch beim Abgang gekuerzt. Beim
        # Sammelposten waere das falsch — er kennt keine Monatsanteile, weder
        # am Anfang noch am Ende.
        #
        # > Zu verifizieren: Ob und wie im Abgangsjahr noch abgeschrieben
        # > wird, ist hier als zeitanteilig bis einschliesslich des
        # > Abgangsmonats angenommen. Diese Annahme ist nicht gegen eine
        # > amtliche Quelle geprueft.
        if abgang_datum is not None:
            if jahr > abgang_datum.year:
                break
            if jahr == abgang_datum.year and pro_rata:
                erster_monat = anschaffungsdatum.month if i == 0 else 1
                monate = max(0, min(monate, abgang_datum.month - erster_monat + 1))
                betrag = min(
                    ak_netto - bereits,
                    (jahres_afa * Decimal(monate) / Decimal(12)).quantize(
                        CENT, rounding=ROUND_HALF_UP
                    ),
                )
            elif jahr == abgang_datum.year:
                # Nicht monatsgenau: der volle Jahresbetrag, hoechstens aber
                # der noch offene Restbuchwert.
                betrag = min(betrag, ak_netto - bereits)

        bereits += betrag
        anteile.append(
            Jahresanteil(
                jahr=jahr,
                monate=monate,
                betrag=betrag,
                # Ausdruecklich ROUND_HALF_UP. Ohne Angabe gilt der
                # Kontext-Standard ROUND_HALF_EVEN, und das Projekt rechnet
                # ueberall kaufmaennisch.
                restbuchwert=(ak_netto - bereits).quantize(
                    CENT, rounding=ROUND_HALF_UP
                ),
            )
        )
        if bereits >= ak_netto:
            break

    return anteile


# ---------------------------------------------------------------------------
# Erfassen und Verzeichnis
# ---------------------------------------------------------------------------
def anlegen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    bezeichnung: str,
    anschaffungsdatum: date,
    ak_netto: Decimal,
    methode: str,
    nutzungsdauer_jahre: int | None,
    anlagekonto: str | None = None,
    aufwandskonto: str | None = None,
    beleg_id: UUID | None = None,
    anschaffungsbuchung_id: UUID | None = None,
    notiz: str | None = None,
) -> UUID:
    """Nimmt ein Anlagegut ins Verzeichnis auf."""
    if ak_netto <= 0:
        raise BuchungsFehler("Die Anschaffungskosten müssen größer als null sein.")
    if anschaffungsdatum > date.today():
        raise BuchungsFehler("Das Anschaffungsdatum liegt in der Zukunft.")

    m = _methode(db, methode)
    if m["dauer_jahre"] is None and not nutzungsdauer_jahre:
        raise BuchungsFehler(
            f"Für die Methode {m['bezeichnung']} wird eine Nutzungsdauer gebraucht."
        )

    konto_anlage = anlagekonto or m["anlagekonto"]
    konto_aufwand = aufwandskonto or m["aufwandskonto"]
    if not konto_anlage:
        raise BuchungsFehler(
            "Für dieses Anlagegut fehlt das Anlagekonto — bitte auswählen."
        )
    # Geprueft wird gegen den Standardkontenrahmen, NICHT gegen eigene Konten
    # des Mandanten. Das ist bewusst enger als noetig: `buchen.konto_pruefen`
    # kennt bisher nur Standardkonten, und ein hier akzeptiertes eigenes Konto
    # wuerde erst beim Jahreslauf auffallen — und dort den Lauf fuer ALLE
    # Anlagegueter zum Scheitern bringen, nicht nur fuer dieses eine.
    for nr in (konto_anlage, konto_aufwand):
        if not db.execute(
            text("SELECT 1 FROM konto WHERE nummer = :n AND mandant_id IS NULL LIMIT 1"),
            {"n": nr},
        ).scalar():
            raise BuchungsFehler(
                f"Konto {nr} gibt es im SKR03 nicht. Eigene Konten werden in der "
                "Anlagenbuchhaltung noch nicht unterstützt."
            )

    # Beleg und Anschaffungsbuchung muessen demselben Mandanten gehoeren.
    # Ohne diese Pruefung liesse sich das Anlagegut an einen fremden Beleg
    # haengen — und der AfA-Lauf traegt die Verknuepfung in eine
    # unveraenderbare Buchung, aus der sie nicht mehr herauskommt.
    for feld, wert, tabelle in (
        ("beleg_id", beleg_id, "beleg"),
        ("anschaffungsbuchung_id", anschaffungsbuchung_id, "buchung"),
    ):
        if wert is None:
            continue
        if not db.execute(
            text(f"SELECT 1 FROM {tabelle} WHERE id = :id AND mandant_id = :m"),
            {"id": wert, "m": mandant_id},
        ).scalar():
            raise BuchungsFehler(
                f"Der angegebene {feld.split('_')[0]} gehört nicht zu diesem Mandanten."
            )

    # Die gewaehlte Methode muss zum Wert passen. Ohne diese Pruefung liesse
    # sich ein Geraet fuer 5.000 Euro als geringwertiges Wirtschaftsgut
    # erfassen und im Kaufjahr voll absetzen — die Fallunterscheidung aus der
    # Spezifikation waere dann nur eine Anzeige und keine Regel.
    vorschlag = methode_vorschlagen(
        db, netto=ak_netto, anschaffungsdatum=anschaffungsdatum
    )
    zulaessig = {vorschlag.methode} | {a["methode"] for a in vorschlag.alternativen}
    if methode not in zulaessig:
        raise BuchungsFehler(
            f"Für {ak_netto} € netto ist die Methode {methode} nicht zulässig. "
            f"Möglich sind: {', '.join(sorted(zulaessig))}."
        )

    # Inventarnummer je Mandant fortlaufend. Der Zaehler kommt aus der
    # Tabelle selbst und nicht aus einer Sequenz, damit jeder Mandant bei 1
    # beginnt — ein Verzeichnis mit den Nummern 4711, 4809, 5002 waere fuer
    # den Betriebspruefer nicht nachvollziehbar.
    nummer = db.execute(
        text(
            "SELECT COALESCE(MAX(inventarnummer), 0) + 1 FROM anlagegut"
            " WHERE mandant_id = :m"
        ),
        {"m": mandant_id},
    ).scalar_one()

    return db.execute(
        text(
            """
            INSERT INTO anlagegut
                (mandant_id, inventarnummer, bezeichnung, anschaffungsdatum,
                 ak_hk_netto, nutzungsdauer_jahre, afa_methode, anlagekonto,
                 aufwandskonto, beleg_id, anschaffungsbuchung_id, notiz, created_by)
            VALUES (:m, :nr, :bez, :dat, :ak, :nd, :meth, :ka, :kauf, :beleg,
                    :buchung, :notiz, :u)
            RETURNING id
            """
        ),
        {
            "m": mandant_id,
            "nr": nummer,
            "bez": bezeichnung.strip()[:300],
            "dat": anschaffungsdatum,
            "ak": ak_netto,
            "nd": nutzungsdauer_jahre,
            "meth": methode,
            "ka": konto_anlage,
            "kauf": konto_aufwand,
            "beleg": beleg_id,
            "buchung": anschaffungsbuchung_id,
            "notiz": notiz,
            "u": benutzer_id,
        },
    ).scalar_one()


def _gut(db: Session, mandant_id: UUID, anlagegut_id: UUID) -> dict:
    zeile = db.execute(
        text(
            "SELECT a.id, a.inventarnummer, a.bezeichnung, a.anschaffungsdatum,"
            " a.ak_hk_netto, a.nutzungsdauer_jahre, a.afa_methode, a.anlagekonto,"
            " a.aufwandskonto, a.abgang_datum, a.abgang_grund, a.beleg_id, a.notiz,"
            " m.bezeichnung, m.pro_rata, m.dauer_jahre, m.rechtsgrundlage,"
            " m.verzeichnispflicht, m.verifiziert, a.abgang_buchung_id"
            " FROM anlagegut a JOIN afa_methode m ON m.schluessel = a.afa_methode"
            " WHERE a.id = :id AND a.mandant_id = :mand"
        ),
        {"id": anlagegut_id, "mand": mandant_id},
    ).first()
    if not zeile:
        raise BuchungsFehler("Dieses Anlagegut gibt es nicht.")
    return {
        "id": zeile[0],
        "inventarnummer": zeile[1],
        "bezeichnung": zeile[2],
        "anschaffungsdatum": zeile[3],
        "ak_netto": Decimal(zeile[4]),
        "nutzungsdauer_jahre": zeile[5],
        "methode": zeile[6],
        "anlagekonto": zeile[7],
        "aufwandskonto": zeile[8],
        "abgang_datum": zeile[9],
        "abgang_grund": zeile[10],
        "beleg_id": zeile[11],
        "notiz": zeile[12],
        "methode_bezeichnung": zeile[13],
        "pro_rata": zeile[14],
        "dauer_jahre": zeile[15],
        "rechtsgrundlage": zeile[16],
        "verzeichnispflicht": zeile[17],
        "verifiziert": zeile[18],
        "abgang_buchung_id": zeile[19],
    }




def _vorbehalt(db: Session, methode_verifiziert: bool) -> list[str]:
    """Der Satz, der ueberall dort stehen muss, wo Zahlen aus ungeprueften
    Steuerwerten gezeigt werden.

    Bisher stand er an genau einer Stelle — im Methodenvorschlag. Wer ein
    bestehendes Anlagegut oeffnete oder den Jahreslauf startete, sah
    Jahresbetraege und Paragraphenangaben ohne jeden Vorbehalt. Bei
    unveraenderbaren Buchungen ist das die teuerste Stelle: Nach dem Lauf
    hilft nur noch ein Storno.
    """
    offen = db.execute(
        text(
            "SELECT (SELECT count(*) FROM afa_grenze WHERE NOT verifiziert)"
            "     + (SELECT count(*) FROM afa_methode WHERE NOT verifiziert)"
            "     + (SELECT count(*) FROM afa_nutzungsdauer WHERE NOT verifiziert)"
        )
    ).scalar_one()
    if not offen and methode_verifiziert:
        return []
    return [
        "Die zugrunde liegenden Wertgrenzen, Nutzungsdauern und Methoden sind "
        "noch nicht gegen die amtliche Quelle geprüft "
        f"({offen} offene Einträge in afa_stammdaten.csv). Die Beträge sind so "
        "gut wie diese Werte."
    ]


def _wirksame_laeufe(db: Session, anlagegut_id: UUID) -> dict[int, tuple[Decimal, UUID]]:
    """Die tatsaechlich wirksame Abschreibung je Jahr.

    Stornierte Buchungen zaehlen nicht mit. Ohne diesen Filter wies das
    Anlagenverzeichnis eine Abschreibung aus, die im Journal laengst
    zurueckgenommen war — zwei Wahrheiten, und ausgerechnet die falsche stand
    im Verzeichnis nach § 4 Abs. 3 Satz 5 EStG.

    Ausgeschlossen wird beides: die stornierte Buchung UND die Stornobuchung
    selbst. Letztere hat zwar keinen afa_lauf-Eintrag, aber der Filter macht
    die Absicht sichtbar und haelt, falls sich das je aendert.

    Mehrere Laeufe je Jahr sind seit Migration 0011 zulaessig. Bleibt nach
    einem Storno und einer Neubuchung mehr als einer wirksam, gilt der
    juengste — sortiert wird deshalb aufsteigend, der letzte gewinnt.
    """
    zeilen = db.execute(
        text(
            """
            SELECT l.jahr, l.betrag, l.buchung_id
              FROM afa_lauf l
              JOIN buchung_status s ON s.id = l.buchung_id
             WHERE l.anlagegut_id = :a
               AND NOT s.storniert
               AND NOT s.ist_stornobuchung
             ORDER BY l.created_at
            """
        ),
        {"a": anlagegut_id},
    ).all()
    return {z[0]: (Decimal(z[1]), z[2]) for z in zeilen}


def _abgang_restbuchwert(db: Session, abgang_buchung_id: UUID | None) -> Decimal:
    """Der beim Ausscheiden als Betriebsausgabe gebuchte Restbuchwert — nur,
    solange die Buchung wirksam ist. Nach einem Storno zaehlt er nicht mehr,
    aus demselben Grund wie bei den AfA-Laeufen (`_wirksame_laeufe`)."""
    if abgang_buchung_id is None:
        return Decimal("0.00")
    betrag = db.execute(
        text(
            """
            SELECT COALESCE(SUM(p.betrag), 0)
              FROM buchungsposition p
              JOIN buchung_status s ON s.id = p.buchung_id
             WHERE p.buchung_id = :b AND p.soll_haben = 'S'
               AND NOT s.storniert AND NOT s.ist_stornobuchung
            """
        ),
        {"b": abgang_buchung_id},
    ).scalar_one()
    return Decimal(betrag).quantize(CENT, rounding=ROUND_HALF_UP)


def plan(db: Session, *, mandant_id: UUID, anlagegut_id: UUID) -> dict:
    """Abschreibungsplan eines Anlageguts, mit dem Stand des Gebuchten."""
    g = _gut(db, mandant_id, anlagegut_id)
    anteile = plan_berechnen(
        ak_netto=g["ak_netto"],
        anschaffungsdatum=g["anschaffungsdatum"],
        nutzungsdauer_jahre=g["nutzungsdauer_jahre"],
        pro_rata=g["pro_rata"],
        dauer_jahre=g["dauer_jahre"],
        # § 6 Abs. 2a Satz 3 EStG: Scheidet ein Wirtschaftsgut des
        # Sammelpostens aus, wird der Sammelposten NICHT vermindert. Die
        # Aufloesung laeuft ueber alle fuenf Jahre weiter, als waere nichts
        # geschehen. Wuerde der Abgang hier greifen, fehlten die restlichen
        # Fuenftel — der Gewinn der Folgejahre waere zu hoch.
        abgang_datum=None if g["methode"] == SAMMELPOSTEN else g["abgang_datum"],
    )

    gebucht = _wirksame_laeufe(db, anlagegut_id)
    abweichung: list[int] = []
    for a in anteile:
        if a.jahr in gebucht:
            a.gebucht = True
            a.buchung_id = gebucht[a.jahr][1]
            # Der gebuchte Betrag gilt. Weicht er vom Plan ab — weil jemand
            # die Nutzungsdauer nachtraeglich geaendert hat —, ist die
            # Buchung die Wahrheit und nicht die Rechnung. Die Abweichung
            # wird gemeldet, nicht stillschweigend uebergangen.
            if gebucht[a.jahr][0] != a.betrag:
                abweichung.append(a.jahr)
            a.betrag = gebucht[a.jahr][0]

    kumuliert = sum((b for b, _ in gebucht.values()), Decimal("0.00"))
    abgang = _abgang_restbuchwert(db, g["abgang_buchung_id"])
    return {
        "anlagegut": g,
        "plan": anteile,
        "kumulierte_afa": kumuliert,
        "abgang_restbuchwert": abgang,
        "restbuchwert": g["ak_netto"] - kumuliert - abgang,
        "abweichung": abweichung,
        "verifiziert": g["verifiziert"],
        "hinweise": _vorbehalt(db, g["verifiziert"]),
    }


def verzeichnis(db: Session, mandant_id: UUID) -> list[dict]:
    """Das Anlagenverzeichnis nach § 4 Abs. 3 Satz 5 EStG.

    Kumulierte AfA und Restbuchwert werden aus den gebuchten Laeufen
    gerechnet, nicht aus einem gespeicherten Feld — so kann beides nicht von
    den Buchungen abweichen.
    """
    zeilen = db.execute(
        text(
            """
            SELECT a.id, a.inventarnummer, a.bezeichnung, a.anschaffungsdatum,
                   a.ak_hk_netto, a.nutzungsdauer_jahre, a.afa_methode,
                   m.bezeichnung, a.anlagekonto, a.abgang_datum, a.abgang_grund,
                   m.verifiziert,
                   COALESCE(SUM(l.betrag) FILTER (WHERE bs.id IS NOT NULL), 0) AS kumuliert,
                   MAX(l.jahr) FILTER (WHERE bs.id IS NOT NULL) AS letztes_jahr,
                   a.abgang_buchung_id
              FROM anlagegut a
              JOIN afa_methode m ON m.schluessel = a.afa_methode
              -- Nur wirksame Laeufe: eine stornierte Abschreibung darf im
              -- Verzeichnis nicht weiterleben (siehe _wirksame_laeufe).
              LEFT JOIN afa_lauf l ON l.anlagegut_id = a.id
              LEFT JOIN buchung_status bs ON bs.id = l.buchung_id
                    AND NOT bs.storniert AND NOT bs.ist_stornobuchung
             WHERE a.mandant_id = :m
             GROUP BY a.id, m.bezeichnung, m.verifiziert
             ORDER BY a.inventarnummer
            """
        ),
        {"m": mandant_id},
    ).all()
    ergebnis = []
    for z in zeilen:
        # Beide ausdruecklich auf den Cent: COALESCE(..., 0) liefert sonst
        # eine ganze Null, und das Verzeichnis zeigte "0" neben "1200.00".
        ak = Decimal(z[4]).quantize(CENT, rounding=ROUND_HALF_UP)
        kumuliert = Decimal(z[12]).quantize(CENT, rounding=ROUND_HALF_UP)
        # Beim Ausscheiden geht der Buchwert auf null: Der Rest ist als
        # Betriebsausgabe gebucht (Zeile 38) und steht nicht mehr im Verzeichnis.
        abgang = _abgang_restbuchwert(db, z[14])
        ergebnis.append(
            {
                "id": str(z[0]),
                "inventarnummer": z[1],
                "bezeichnung": z[2],
                "anschaffungsdatum": z[3].isoformat(),
                "ak_netto": str(ak),
                "nutzungsdauer_jahre": z[5],
                "methode": z[6],
                "methode_bezeichnung": z[7],
                "anlagekonto": z[8],
                "abgang_datum": z[9].isoformat() if z[9] else None,
                "abgang_grund": z[10],
                "kumulierte_afa": str(kumuliert),
                "abgang_restbuchwert": str(abgang),
                "restbuchwert": str(ak - kumuliert - abgang),
                "letztes_afa_jahr": z[13],
                "verifiziert": z[11],
            }
        )
    return ergebnis


# ---------------------------------------------------------------------------
# Der AfA-Lauf
# ---------------------------------------------------------------------------
def offene_afa(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Was in diesem Jahr abzuschreiben, aber noch nicht gebucht ist."""
    ids = db.execute(
        text(
            "SELECT id FROM anlagegut WHERE mandant_id = :m"
            "   AND EXTRACT(YEAR FROM anschaffungsdatum) <= :j"
            " ORDER BY inventarnummer"
        ),
        {"m": mandant_id, "j": jahr},
    ).scalars().all()

    offen = []
    for gut_id in ids:
        p = plan(db, mandant_id=mandant_id, anlagegut_id=gut_id)
        for a in p["plan"]:
            if a.jahr == jahr and not a.gebucht and a.betrag > 0:
                offen.append(
                    {
                        "anlagegut_id": str(gut_id),
                        "inventarnummer": p["anlagegut"]["inventarnummer"],
                        "bezeichnung": p["anlagegut"]["bezeichnung"],
                        "methode": p["anlagegut"]["methode_bezeichnung"],
                        "monate": a.monate,
                        "betrag": str(a.betrag),
                        "soll_konto": p["anlagegut"]["aufwandskonto"],
                        "haben_konto": p["anlagegut"]["anlagekonto"],
                        "restbuchwert_danach": str(a.restbuchwert),
                    }
                )
    return offen


def afa_buchen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    jahr: int,
    ip: str | None = None,
    nur_anlagegut_id: UUID | None = None,
) -> dict:
    """Bucht die Abschreibung eines Jahres fuer alle faelligen Anlagegueter.

    Zweimal aufgerufen passiert beim zweiten Mal nichts. Das ist keine
    Bequemlichkeit, sondern notwendig — Buchungen sind unveraenderbar, eine
    doppelte Abschreibung liesse sich nur noch stornieren. Das frueher hier
    genannte UNIQUE auf (Anlagegut, Jahr) gibt es seit Migration 0011 nicht
    mehr, weil nach einem Storno neu gebucht werden darf; an seine Stelle tritt
    die Sperre je Mandant (AUDIT-01).

    `nur_anlagegut_id` beschraenkt den Lauf auf ein Gut — gebraucht beim
    Abgang, der die zeitanteilige AfA des Abgangsjahres sofort bucht.
    """
    from app.services import belege as beleg_dienst
    from app.services import berichte
    from app.services import buchen as buch

    sperre.jahresvorgang(db, mandant_id)
    stichtag = date(jahr, 12, 31)
    offen = offene_afa(db, mandant_id, jahr)
    if nur_anlagegut_id is not None:
        offen = [e for e in offen if e["anlagegut_id"] == str(nur_anlagegut_id)]
    gebucht: list[dict] = []

    mandant_name = db.execute(
        text("SELECT name FROM mandant WHERE id = :m"), {"m": mandant_id}
    ).scalar() or "Mandant"

    for eintrag in offen:
        gut_id = UUID(eintrag["anlagegut_id"])
        betrag = Decimal(eintrag["betrag"])
        g = _gut(db, mandant_id, gut_id)
        # Mit dem Abgang endet die Abschreibung am Abgangstag — ausser beim
        # Sammelposten: Er laeuft weiter (§ 6 Abs. 2a Satz 3 EStG), und seine
        # Fuenftel gehoeren an das Ende IHRES Jahres, nicht auf den Abgangstag.
        abgang = None if g["methode"] == SAMMELPOSTEN else g["abgang_datum"]
        datum = min(stichtag, abgang or stichtag)
        buchungstext = (
            f"AfA {jahr} - Inv. {g['inventarnummer']} {g['bezeichnung']}"
        )[:500]

        # Kontobezeichnungen vor dem Buchen holen: `konto_pruefen` wirft, wenn
        # ein Konto im SKR03 fehlt. Dann lieber hier als mitten im Lauf, wenn
        # schon Belege im Archiv liegen.
        soll_bez, _ = buch.konto_pruefen(db, eintrag["soll_konto"])
        haben_bez, _ = buch.konto_pruefen(db, eintrag["haben_konto"])

        # --- Eigenbeleg erzeugen und ablegen (S5.5.4) ------------------
        # Bis hierher lief die Buchung mit `beleg_id` des Anlageguts, also der
        # Eingangsrechnung des Anschaffungsjahres. Die belegt die Anschaffung
        # und nicht den Aufwand dieses Jahres — und war in der Praxis ohnehin
        # meist NULL. Eine Buchung ohne Zahlungsfluss und ohne Beleg ist ein
        # GoBD-Mangel (§ 146 AO).
        pdf_bytes = berichte.eigenbeleg_afa(
            berichte.EigenbelegAfaDaten(
                mandant_name=mandant_name,
                jahr=jahr,
                buchungsdatum=datum.isoformat(),
                buchungstext=buchungstext,
                inventarnummer=g["inventarnummer"],
                bezeichnung=g["bezeichnung"],
                anschaffungsdatum=g["anschaffungsdatum"].isoformat(),
                ak_netto=str(g["ak_netto"]),
                nutzungsdauer_jahre=g["nutzungsdauer_jahre"],
                methode_bezeichnung=g["methode_bezeichnung"],
                rechtsgrundlage=g["rechtsgrundlage"],
                monate=eintrag["monate"],
                betrag=str(betrag),
                restbuchwert_danach=eintrag["restbuchwert_danach"],
                soll_konto=eintrag["soll_konto"],
                soll_bezeichnung=soll_bez,
                haben_konto=eintrag["haben_konto"],
                haben_bezeichnung=haben_bez,
                methode_verifiziert=g["verifiziert"],
            )
        )
        beleg = beleg_dienst.eigenbeleg_ablegen(
            db,
            mandant_id=mandant_id,
            inhalt=pdf_bytes,
            dateiname=f"Eigenbeleg_AfA_{jahr}_{g['inventarnummer']}.pdf",
            wj=jahr,
            erfasst_von=benutzer_id,
        )

        buchung_id = buch.buchen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            soll_konto=eintrag["soll_konto"],
            haben_konto=eintrag["haben_konto"],
            brutto=betrag,
            # Abschreibung ist reiner Wertverzehr, kein Umsatz. Es gibt
            # weder Umsatzsteuer noch Vorsteuer.
            steuerschluessel="0",
            datum=datum,
            buchungstext=buchungstext,
            beleg_id=beleg.id,
            ip=ip,
        ).buchung_id
        db.execute(
            text(
                "INSERT INTO afa_lauf (anlagegut_id, jahr, betrag, monate,"
                " buchung_id, eigenbeleg_id, created_by)"
                " VALUES (:a, :j, :b, :mo, :bu, :eb, :u)"
            ),
            {
                "a": gut_id,
                "j": jahr,
                "b": betrag,
                "mo": eintrag["monate"],
                "bu": buchung_id,
                "eb": beleg.id,
                "u": benutzer_id,
            },
        )
        gebucht.append({**eintrag, "buchung_id": str(buchung_id)})

    summe = sum((Decimal(g["betrag"]) for g in gebucht), Decimal("0.00"))
    hinweise = _vorbehalt(db, False) if gebucht else []
    if gebucht:
        hinweise.append(
            "Diese Buchungen sind unveränderbar. Stimmt etwas nicht, hilft nur "
            "ein Storno — die Abschreibung des Jahres lässt sich danach neu "
            "buchen."
        )
    return {
        "jahr": jahr,
        "anzahl": len(gebucht),
        "summe": str(summe),
        "buchungen": gebucht,
        "hinweise": hinweise,
        "hinweis": (
            f"{len(gebucht)} Abschreibungen für {jahr} gebucht, zusammen {summe} €."
            if gebucht
            else f"Für {jahr} ist keine Abschreibung mehr offen."
        ),
    }


# ---------------------------------------------------------------------------
# Der Abgang (Anlage EÜR Zeile 38)
# ---------------------------------------------------------------------------
def abgang_erfassen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    anlagegut_id: UUID,
    datum: date,
    grund: str,
    ip: str | None = None,
) -> dict:
    """Ein Anlagegut scheidet aus: Verkauf, Entnahme oder Verschrottung.

    Drei Schritte, in dieser Reihenfolge:

    1. Die AfA des Abgangsjahres wird gebucht — bei der linearen AfA
       zeitanteilig bis einschliesslich des Abgangsmonats (der Plan rechnet
       das schon, siehe `plan_berechnen`, dort mit Pruefvermerk).
    2. Der verbleibende Restbuchwert wird als Betriebsausgabe gebucht: Soll
       2310/2311, Haben Anlagekonto, mit Eigenbeleg. Er erscheint in Zeile 38
       der Anlage EÜR (§ 4 Abs. 3 Satz 4 EStG).
    3. Das Gut traegt Abgangsdatum und -grund und verlaesst das Verzeichnis
       mit Buchwert null.

    Ausnahme Sammelposten: Scheidet ein Wirtschaftsgut des Sammelpostens aus,
    wird der Posten NICHT vermindert (§ 6 Abs. 2a Satz 3 EStG; Anleitung zu
    Zeile 38: „Das gilt nicht für Wirtschaftsgüter des Sammelpostens"). Es gibt
    keinen Restbuchwert zu buchen, und die Aufloesung laeuft weiter.

    Nicht Teil dieses Vorgangs: der Erloes (Verkauf) bzw. der Entnahmewert
    (Entnahme). Beides ist eine Betriebseinnahme in Zeile 19 und wird gesondert
    gebucht — die Antwort sagt, wie.
    """
    from app.services import belege as beleg_dienst
    from app.services import berichte
    from app.services import buchen as buch

    if grund not in ABGANG_GRUENDE:
        raise BuchungsFehler(
            "Bitte angeben, wie das Anlagegut ausscheidet: Verkauf, Entnahme "
            "oder Verschrottung."
        )
    sperre.jahresvorgang(db, mandant_id)
    g = _gut(db, mandant_id, anlagegut_id)
    if g["abgang_datum"] is not None:
        raise BuchungsFehler(
            f"„{g['bezeichnung']}“ ist bereits zum {g['abgang_datum']:%d.%m.%Y} "
            "ausgeschieden."
        )
    if datum < g["anschaffungsdatum"]:
        raise BuchungsFehler("Der Abgang kann nicht vor der Anschaffung liegen.")

    sammelposten = g["methode"] == SAMMELPOSTEN
    gebucht = _wirksame_laeufe(db, anlagegut_id)
    spaeter = sorted(j for j in gebucht if j > datum.year)
    if spaeter and not sammelposten:
        raise BuchungsFehler(
            f"Für {', '.join(map(str, spaeter))} ist schon abgeschrieben — nach "
            "dem Abgang darf es keine Abschreibung mehr geben. Bitte diese "
            "AfA-Buchungen zuerst stornieren."
        )
    if datum.year in gebucht and g["pro_rata"] and not sammelposten:
        raise BuchungsFehler(
            f"Die AfA für {datum.year} ist schon für das ganze Jahr gebucht. Im "
            "Abgangsjahr wird nur bis zum Abgangsmonat abgeschrieben. Bitte die "
            f"AfA {datum.year} stornieren und den Abgang dann erfassen — die "
            "zeitanteilige AfA bucht der Abgang selbst."
        )

    db.execute(
        text(
            "UPDATE anlagegut SET abgang_datum = :d, abgang_grund = :g"
            " WHERE id = :id AND mandant_id = :m"
        ),
        {"d": datum, "g": grund, "id": anlagegut_id, "m": mandant_id},
    )

    hinweise: list[str] = []
    if grund == "VERKAUF":
        hinweise.append(
            "Den Verkaufserlös bitte gesondert buchen — er ist eine "
            "Betriebseinnahme in Zeile 19 (z. B. Konto 8820 „Erlöse aus Verkäufen "
            "Sachanlagevermögen“, mit Umsatzsteuer, wenn du nicht "
            "Kleinunternehmer bist)."
        )
    elif grund == "ENTNAHME":
        hinweise.append(
            "Den Entnahmewert (Teilwert) bitte gesondert als Betriebseinnahme "
            "buchen — er gehört in Zeile 19 „Veräußerung oder Entnahme von "
            "Anlagevermögen“, nicht in die Entnahmezeile 21."
        )

    if sammelposten:
        hinweise.insert(
            0,
            "Wirtschaftsgut des Sammelpostens: Der Posten wird nicht vermindert "
            "(§ 6 Abs. 2a Satz 3 EStG). Die jährliche Auflösung läuft weiter, "
            "ein Restbuchwert wird nicht gebucht.",
        )
        return {
            "anlagegut_id": str(anlagegut_id),
            "afa_abgangsjahr": "0.00",
            "restbuchwert": "0.00",
            "abgang_buchung_id": None,
            "hinweise": hinweise,
        }

    # 1. Die zeitanteilige AfA des Abgangsjahres.
    lauf = afa_buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        jahr=datum.year,
        ip=ip,
        nur_anlagegut_id=anlagegut_id,
    )

    # 2. Der Restbuchwert.
    p = plan(db, mandant_id=mandant_id, anlagegut_id=anlagegut_id)
    rest = Decimal(p["restbuchwert"]).quantize(CENT, rounding=ROUND_HALF_UP)
    buchung_id = None
    if rest > 0:
        # SKR03: 0010-0049 immaterielle Vermoegensgegenstaende, ab 0050
        # Sachanlagen. Beide Abgangskonten fuehren in Zeile 38.
        immateriell = g["anlagekonto"] < "0050"
        soll = RESTBUCHWERT_IMMATERIELL if immateriell else RESTBUCHWERT_SACHANLAGEN
        soll_bez, _ = buch.konto_pruefen(db, soll)
        haben_bez, _ = buch.konto_pruefen(db, g["anlagekonto"])
        buchungstext = (
            f"Abgang ({ABGANG_GRUENDE[grund]}) - Inv. {g['inventarnummer']} "
            f"{g['bezeichnung']}"
        )[:500]
        mandant_name = db.execute(
            text("SELECT name FROM mandant WHERE id = :m"), {"m": mandant_id}
        ).scalar() or "Mandant"
        pdf_bytes = berichte.eigenbeleg_anlagenabgang(
            berichte.EigenbelegAbgangDaten(
                mandant_name=mandant_name,
                jahr=datum.year,
                buchungsdatum=datum.isoformat(),
                buchungstext=buchungstext,
                inventarnummer=g["inventarnummer"],
                bezeichnung=g["bezeichnung"],
                anschaffungsdatum=g["anschaffungsdatum"].isoformat(),
                ak_netto=str(g["ak_netto"]),
                kumulierte_afa=str(p["kumulierte_afa"]),
                restbuchwert=str(rest),
                grund_bezeichnung=ABGANG_GRUENDE[grund],
                soll_konto=soll,
                soll_bezeichnung=soll_bez,
                haben_konto=g["anlagekonto"],
                haben_bezeichnung=haben_bez,
                methode_verifiziert=g["verifiziert"],
            )
        )
        beleg = beleg_dienst.eigenbeleg_ablegen(
            db,
            mandant_id=mandant_id,
            inhalt=pdf_bytes,
            dateiname=f"Eigenbeleg_Abgang_{datum.isoformat()}_{g['inventarnummer']}.pdf",
            wj=datum.year,
            erfasst_von=benutzer_id,
        )
        buchung_id = buch.buchen(
            db,
            mandant_id=mandant_id,
            benutzer_id=benutzer_id,
            soll_konto=soll,
            haben_konto=g["anlagekonto"],
            brutto=rest,
            # Das Ausscheiden des Buchwerts ist kein Umsatz. Umsatzsteuer hat
            # allenfalls der Erloes, und der wird gesondert gebucht.
            steuerschluessel="0",
            datum=datum,
            buchungstext=buchungstext,
            beleg_id=beleg.id,
            ip=ip,
        ).buchung_id
        db.execute(
            text(
                "UPDATE anlagegut SET abgang_buchung_id = :b, abgang_eigenbeleg_id = :e"
                " WHERE id = :id"
            ),
            {"b": buchung_id, "e": beleg.id, "id": anlagegut_id},
        )
    else:
        hinweise.insert(
            0, "Das Anlagegut war bereits voll abgeschrieben — kein Restbuchwert."
        )

    return {
        "anlagegut_id": str(anlagegut_id),
        "afa_abgangsjahr": lauf["summe"],
        "restbuchwert": str(rest),
        "abgang_buchung_id": str(buchung_id) if buchung_id else None,
        "hinweise": hinweise + _vorbehalt(db, g["verifiziert"]),
    }


def abgang_zuruecknehmen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    anlagegut_id: UUID,
    grund: str,
    ip: str | None = None,
) -> dict:
    """Nimmt einen irrtuemlich erfassten Abgang zurueck.

    Buchungen sind unveraenderbar; zurueckgenommen wird per Storno. Storniert
    werden die Restbuchwert-Buchung und — bei der linearen AfA — die
    zeitanteilige AfA des Abgangsjahres, denn ohne Abgang waere dort das volle
    Jahr abzuschreiben. Danach ist das Gut wieder im Bestand, und der AfA-Lauf
    bucht das Jahr neu.
    """
    from app.services import storno as storno_dienst

    if not (grund or "").strip():
        raise BuchungsFehler("Bitte einen Grund für die Rücknahme angeben.")
    sperre.jahresvorgang(db, mandant_id)
    g = _gut(db, mandant_id, anlagegut_id)
    if g["abgang_datum"] is None:
        raise BuchungsFehler(f"„{g['bezeichnung']}“ ist nicht ausgeschieden.")

    storniert: list[str] = []
    if _abgang_restbuchwert(db, g["abgang_buchung_id"]) > 0:
        storniert.append(
            str(
                storno_dienst.stornieren(
                    db,
                    mandant_id=mandant_id,
                    benutzer_id=benutzer_id,
                    buchung_id=g["abgang_buchung_id"],
                    grund=f"Abgang zurückgenommen: {grund}",
                    ip=ip,
                )
            )
        )
    lauf = _wirksame_laeufe(db, anlagegut_id).get(g["abgang_datum"].year)
    if lauf is not None and g["pro_rata"] and g["methode"] != SAMMELPOSTEN:
        storniert.append(
            str(
                storno_dienst.stornieren(
                    db,
                    mandant_id=mandant_id,
                    benutzer_id=benutzer_id,
                    buchung_id=lauf[1],
                    grund=f"Abgang zurückgenommen: {grund}",
                    ip=ip,
                )
            )
        )

    db.execute(
        text(
            "UPDATE anlagegut SET abgang_datum = NULL, abgang_grund = NULL,"
            " abgang_buchung_id = NULL, abgang_eigenbeleg_id = NULL"
            " WHERE id = :id AND mandant_id = :m"
        ),
        {"id": anlagegut_id, "m": mandant_id},
    )
    return {"anlagegut_id": str(anlagegut_id), "stornobuchungen": storniert}

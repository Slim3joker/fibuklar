"""Unentgeltliche Wertabgaben — die manuelle Maske (S6.11).

Wer Waren aus dem eigenen Regal nimmt, den Firmenwagen privat faehrt oder den
betrieblichen Anschluss privat nutzt, hat eine **Betriebseinnahme**. Ertragsteuerlich
ist das eine Entnahme (§ 4 Abs. 1 S. 2, § 6 Abs. 1 Nr. 4 EStG), umsatzsteuerlich
eine unentgeltliche Wertabgabe (§ 3 Abs. 1b und Abs. 9a UStG). In der Anlage EUeR
stehen dafuer die Zeilen 20 (private Kfz-Nutzung) und 21 (sonstige Sach-, Nutzungs-
und Leistungsentnahmen).

**Warum diese Maske in MVP0 verbindlich ist:** Ohne sie bleiben die Zeilen still
leer. Das Formular sieht vollstaendig aus, die Summe wirkt plausibel — und eine
Betriebseinnahme fehlt. Genau das Fehlermuster, dessen Vermeidung `CLAUDE.md`
zur obersten Regel erklaert. EUR_MVP0.md S6.11 laesst deshalb nur die
1-%-Automatik nach MVP1 rutschen, nicht die Maske.

Vier Dinge, an denen die Sache falsch wuerde:

**Die App rechnet den Wert nicht aus.** Weder die 1-%-Regelung noch den
Telefon-Privatanteil. Der Nutzer traegt die Bemessungsgrundlage ein und haelt
im Freitext fest, wie er darauf gekommen ist. Eine erfundene Prozentzahl waere
genau die Sorte Zahl, die dieses Projekt nicht erzeugt.

**Eingeben kann man brutto oder netto; gerechnet wird mit dem Nettowert.**
Bemessungsgrundlage einer Wertabgabe ist der Nettowert (§ 10 Abs. 4 UStG), und
nur er steht spaeter in der Anlage EUeR. Weil es aber keine Rechnung gibt, hat
der Nutzer je nach Vorgang die eine oder die andere Zahl im Kopf:

    brutto  der Normalfall und die Vorgabe. Dieselbe Lesart wie in der
            Buchungsmaske; die Steuer wird herausgerechnet.
    netto   fuer die amtlichen Pauschbetraege (BMF, je Gewerbezweig getrennt
            nach 7 % und 19 %) und fuer den Einkaufspreis nach § 10 Abs. 4
            S. 1 Nr. 1 UStG. Beide stehen netto in der Quelle. Die Steuer
            kommt dann obendrauf.

Wer einen Nettowert in das Bruttofeld tippt, setzt eine zu niedrige
Betriebseinnahme an und meldet zu wenig Umsatzsteuer — lautlos. Deshalb steht
die Eingabeart als Schalter da und nicht als Annahme, die Vorschau zeigt immer
beide Zahlen, und der Eigenbeleg haelt fest, was eingegeben wurde.

Auf dem Nettoweg prueft `_betrag_ermitteln` den Rueckweg: Was `steuerlogik`
gleich aus dem erzeugten Bruttobetrag herausrechnen wird, muss dieselbe Steuer
ergeben. Tut es das nicht, bricht die Buchung ab, statt einen Cent still zu
verschieben. Auf dem Bruttoweg kann das nicht passieren — dort rechnet dieselbe
Funktion, die auch `steuerlogik` benutzt.

**Mehrfachbuchung ist der Normalfall.** Die private Kfz-Nutzung wird monatlich
angesetzt, Warenentnahmen fallen laufend an. Anders als bei den
Abschlusspauschalen (S6.13) gibt es hier deshalb keine Doppelungssperre.

**Das Datum ist frei und nicht der 31.12.** Die Umsatzsteuer auf eine Wertabgabe
entsteht im Zeitraum der Entnahme. Alles auf den Jahresletzten zu buchen, brächte
zwölf Monatswerte in die Dezember-Voranmeldung — zwoelf falsche Voranmeldungen,
von denen elf zu niedrig sind.

Gebucht wird: **Privatkonto an Erloeskonto**, brutto, mit dem Steuerschluessel
auf der Habenseite. Die Steuer entsteht damit am Erloeskonto und landet in der
Voranmeldung; ein Schluessel auf der Privatseite wuerde sie dort verschwinden
lassen. Zu jeder Buchung erzeugt die App einen **Eigenbeleg** als PDF und legt
ihn unveraenderbar mit Pruefsumme ab (§ 146 AO, GoBD) — es gibt keine Rechnung,
und eine Buchung ohne Zahlungsfluss und ohne Beleg ist ein GoBD-Mangel.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sicherheit as sec
from app.services import belege as beleg_dienst
from app.services import berichte
from app.services import buchen as buch
from app.services import pdf
from app.services import steuerlogik
from app.services.buchen import BuchungsFehler

CENT = Decimal("0.01")

# Mehr als das ist keine Entnahme mehr, sondern ein Tippfehler. Die Grenze
# steht hier und nicht in der Datenbank, weil sie keine Rechtsgroesse ist,
# sondern ein Fangnetz gegen die verrutschte Kommastelle.
OBERGRENZE = Decimal("1000000.00")


@dataclass(frozen=True)
class Entnahmeart:
    art: str
    bezeichnung: str
    gruppe: str
    ertragskonto: str
    privatkonto: str
    steuerschluessel: str
    eur_zeile: str
    paragraph: str
    rechtsgrundlage: str
    erlaeuterung: str | None
    reihenfolge: int
    verifiziert: bool


_SPALTEN = (
    "art, bezeichnung, gruppe, ertragskonto, privatkonto, steuerschluessel,"
    " eur_zeile, paragraph, rechtsgrundlage, erlaeuterung, reihenfolge, verifiziert"
)


def _als_art(zeile) -> Entnahmeart:
    return Entnahmeart(
        art=zeile[0],
        bezeichnung=zeile[1],
        gruppe=zeile[2],
        ertragskonto=zeile[3],
        privatkonto=zeile[4],
        steuerschluessel=zeile[5],
        eur_zeile=zeile[6],
        paragraph=zeile[7],
        rechtsgrundlage=zeile[8],
        erlaeuterung=zeile[9],
        reihenfolge=zeile[10],
        verifiziert=zeile[11],
    )


def _art_laden(db: Session, art: str, stichtag: date) -> Entnahmeart:
    zeile = db.execute(
        text(
            f"SELECT {_SPALTEN} FROM wertabgabe_art"
            " WHERE art = :a AND gueltig_ab <= :t"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"a": art, "t": stichtag},
    ).first()
    if not zeile:
        raise BuchungsFehler(
            f"Für „{art}“ ist zum {stichtag.isoformat()} keine Entnahmeart "
            "hinterlegt. Bitte app/seed/wertabgabe_art.csv ergänzen und laden."
        )
    return _als_art(zeile)


def arten(db: Session, stichtag: date) -> list[dict]:
    """Die zum Stichtag geltenden Entnahmearten — fuer die Maske.

    Der Steuersatz kommt aus dem Steuerschluessel und wird mitgegeben, damit die
    Maske die Umsatzsteuer schon in der Vorschau zeigen kann. Gebucht wird
    trotzdem mit dem, was der Server rechnet.
    """
    zeilen = db.execute(
        text(
            f"SELECT {_SPALTEN} FROM wertabgabe_art"
            " WHERE gueltig_ab <= :t AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY reihenfolge, art"
        ),
        {"t": stichtag},
    ).all()

    ergebnis = []
    for z in zeilen:
        a = _als_art(z)
        schluessel = buch.steuerschluessel_laden(db, a.steuerschluessel, stichtag)
        ertrag_bez, _ = buch.konto_pruefen(db, a.ertragskonto)
        ergebnis.append(
            {
                "art": a.art,
                "bezeichnung": a.bezeichnung,
                "gruppe": a.gruppe,
                "ertragskonto": a.ertragskonto,
                "ertrag_bezeichnung": ertrag_bez,
                "privatkonto": a.privatkonto,
                "steuersatz": str(schluessel.steuersatz) if schluessel.steuersatz else None,
                "eur_zeile": a.eur_zeile,
                "paragraph": a.paragraph,
                "erlaeuterung": a.erlaeuterung,
                "verifiziert": a.verifiziert and schluessel.verifiziert,
            }
        )
    return ergebnis


def _wirksame(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Die im Jahr wirksamen (nicht stornierten) Wertabgaben.

    Wirksamkeit wird abgeleitet, nicht gespeichert — ueber `buchung_status`,
    wie ueberall im Projekt.
    """
    zeilen = db.execute(
        text(
            """
            SELECT w.id, w.art, w.datum, w.bemessungsgrundlage, w.umsatzsteuer,
                   w.betrag, w.beschreibung, w.buchung_id, w.eigenbeleg_id,
                   w.created_at, a.bezeichnung, a.eur_zeile
              FROM wertabgabe w
              JOIN buchung_status s ON s.id = w.buchung_id
              LEFT JOIN LATERAL (
                   SELECT bezeichnung, eur_zeile FROM wertabgabe_art
                    WHERE art = w.art AND gueltig_ab <= w.datum
                      AND (gueltig_bis IS NULL OR gueltig_bis >= w.datum)
                    ORDER BY gueltig_ab DESC LIMIT 1
              ) a ON TRUE
             WHERE w.mandant_id = :m AND w.jahr = :j
               AND NOT s.storniert AND NOT s.ist_stornobuchung
             ORDER BY w.datum, w.created_at
            """
        ),
        {"m": mandant_id, "j": jahr},
    ).all()
    return [
        {
            "id": str(z[0]),
            "art": z[1],
            # Die Bezeichnung kann fehlen, wenn eine Art spaeter aus dem Seed
            # genommen wurde. Die Buchung bleibt trotzdem sichtbar — sie ist
            # unveraenderbar und darf nicht aus der Uebersicht verschwinden.
            "bezeichnung": z[10] or z[1],
            "eur_zeile": z[11],
            "datum": z[2].isoformat(),
            "bemessungsgrundlage": str(Decimal(z[3]).quantize(CENT)),
            "umsatzsteuer": str(Decimal(z[4]).quantize(CENT)),
            "betrag": str(Decimal(z[5]).quantize(CENT)),
            "beschreibung": sec.feld_entschluesseln(z[6]),
            "buchung_id": str(z[7]),
            "eigenbeleg_id": str(z[8]),
            "gebucht_am": z[9].isoformat(),
        }
        for z in zeilen
    ]


def stand(db: Session, mandant_id: UUID, jahr: int) -> dict:
    """Was ist fuer das Jahr gebucht, je Formularzeile summiert — fuer die Maske.

    Die Summe je Zeile steht dabei, weil sie die Frage beantwortet, mit der ein
    Nutzer hierherkommt: „Was steht am Ende in Zeile 20 und 21?" Summiert wird
    die **Bemessungsgrundlage**, nicht der Bruttobetrag — in der Anlage EUeR
    steht die Entnahme netto, die Umsatzsteuer darauf laeuft ueber die
    Umsatzsteuerzeilen.
    """
    gebucht = _wirksame(db, mandant_id, jahr)
    je_zeile: dict[str, Decimal] = {}
    for g in gebucht:
        zeile = g["eur_zeile"] or "—"
        je_zeile[zeile] = je_zeile.get(zeile, Decimal("0.00")) + Decimal(
            g["bemessungsgrundlage"]
        )
    return {
        "jahr": jahr,
        "gebucht": gebucht,
        "je_eur_zeile": [
            {"eur_zeile": z, "summe": str(s.quantize(CENT))}
            for z, s in sorted(je_zeile.items())
        ],
    }


# Die beiden Lesarten des eingegebenen Betrags.
#
# BRUTTO ist die Vorgabe: Das ist die Zahl, die ein Mensch im Kopf hat, und es
# ist dieselbe Lesart wie in der Buchungsmaske und auf jeder Rechnung.
# NETTO gibt es trotzdem, und es ist nicht die exotische Variante: Die
# amtlichen Pauschbetraege fuer unentgeltliche Wertabgaben (BMF, jaehrlich, je
# Gewerbezweig getrennt nach 7 % und 19 %) stehen **netto** in der Tabelle, und
# der Einkaufspreis nach § 10 Abs. 4 S. 1 Nr. 1 UStG ist ebenfalls der
# Nettopreis. Wer so einen Wert in ein Bruttofeld tippt, setzt eine zu
# niedrige Betriebseinnahme an und meldet zu wenig Umsatzsteuer — lautlos.
EINGABEARTEN = ("BRUTTO", "NETTO")


def _betrag_ermitteln(
    schluessel: steuerlogik.Steuerschluessel,
    betrag: Decimal,
    eingabeart: str,
) -> tuple[Decimal, Decimal, Decimal]:
    """(Bemessungsgrundlage, Umsatzsteuer, Bruttobetrag) aus einem Betrag.

    Gespeichert und in die Anlage EUeR gerechnet wird immer die
    **Bemessungsgrundlage** — der Nettowert (§ 10 Abs. 4 UStG). Die Eingabeart
    entscheidet nur, wie man dorthin kommt:

    **BRUTTO** — die Steuer wird herausgerechnet, mit genau der Funktion, die
    `steuerlogik` beim Buchen ebenfalls benutzt. Beide Wege koennen deshalb gar
    nicht auseinandergehen.

    **NETTO** — die Steuer kommt obendrauf. Hier wird der Rueckweg geprueft:
    `steuerlogik` rechnet beim Buchen aus dem erzeugten Bruttobetrag wieder
    heraus, und ergaebe das eine andere Steuer, stuende auf dem Eigenbeleg ein
    anderer Nettobetrag als in der Buchung — ein stiller Cent in der
    Voranmeldung. Lieber ein lauter Abbruch.
    """
    if eingabeart not in EINGABEARTEN:
        raise BuchungsFehler(
            f"Unbekannte Eingabeart „{eingabeart}“. Zulässig sind "
            f"{' und '.join(EINGABEARTEN)}."
        )
    if betrag <= 0:
        raise BuchungsFehler("Der Betrag muss größer als null sein.")
    if betrag != betrag.quantize(CENT):
        raise BuchungsFehler("Der Betrag hat mehr als zwei Nachkommastellen.")
    if betrag > OBERGRENZE:
        raise BuchungsFehler(
            f"{pdf.betrag(betrag)} € als Entnahme — das ist vermutlich eine "
            "verrutschte Kommastelle. Bitte prüfen."
        )

    satz = schluessel.steuersatz
    if not satz:
        # Ohne Umsatzsteuer sind netto und brutto dasselbe. Die Eingabeart ist
        # dann gegenstandslos und wird nicht zum Sonderfall aufgeblasen.
        return betrag, Decimal("0.00"), betrag

    if eingabeart == "BRUTTO":
        steuer = steuerlogik.steuer_aus_brutto(betrag, satz)
        bemessungsgrundlage = betrag - steuer
        if bemessungsgrundlage <= 0:
            raise BuchungsFehler(
                "Nach Abzug der Umsatzsteuer bleibt kein Wert übrig. Bitte den "
                "Betrag prüfen."
            )
        return bemessungsgrundlage, steuer, betrag

    steuer = (betrag * satz / Decimal(100)).quantize(CENT, rounding=ROUND_HALF_UP)
    brutto = betrag + steuer
    rueckweg = steuerlogik.steuer_aus_brutto(brutto, satz)
    if rueckweg != steuer:
        raise BuchungsFehler(
            "Bei diesem Betrag gehen Aufschlag und Herausrechnen der "
            f"Umsatzsteuer um {abs(rueckweg - steuer)} € auseinander "
            f"({pdf.betrag(betrag)} € zu {satz} %). Bitte den Wert um einen "
            "Cent ändern — sonst stünde auf dem Eigenbeleg ein anderer "
            "Nettobetrag als in der Buchung."
        )
    return betrag, steuer, brutto


def buchen_wertabgabe(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    art: str,
    datum: date,
    betrag: Decimal,
    eingabeart: str = "BRUTTO",
    beschreibung: str | None = None,
    ip: str | None = None,
) -> dict:
    """Bucht eine unentgeltliche Wertabgabe samt Pflicht-Eigenbeleg.

    Reihenfolge wie bei der Abschlussbuchung: erst rechnen und pruefen, dann den
    Eigenbeleg erzeugen und ablegen, dann buchen, dann protokollieren. Der
    Eigenbeleg entsteht VOR der Buchung, weil die Buchung ihn referenziert und
    `buchung.beleg_id` danach unveraenderbar ist.
    """
    a = _art_laden(db, art, datum)
    # Das Wirtschaftsjahr entsteht bei Bedarf — wie in der Buchungsmaske. Wer
    # im Januar die Dezember-Entnahme des Vorjahres nachtraegt, soll nicht an
    # einem fehlenden Jahr scheitern.
    wj_id = buch.aktuelles_wirtschaftsjahr(db, mandant_id, datum.year)

    schluessel = buch.steuerschluessel_laden(db, a.steuerschluessel, datum)
    if schluessel.art not in {"UST", "OHNE"}:
        # Fangnetz fuer den Fall, dass jemand am Lader vorbei in die Tabelle
        # schreibt. Der Lader prueft dasselbe (lade_wertabgabe.py).
        raise BuchungsFehler(
            f"Die Entnahmeart „{a.bezeichnung}“ verweist auf den "
            f"Steuerschlüssel {a.steuerschluessel} der Art {schluessel.art}. "
            "Eine unentgeltliche Wertabgabe ist ein Umsatz — zulässig sind nur "
            "UST und OHNE."
        )

    bemessungsgrundlage, steuer, brutto = _betrag_ermitteln(
        schluessel, betrag, eingabeart
    )

    # Konten samt Bezeichnung. konto_pruefen wirft, wenn eines im SKR03 fehlt —
    # dann lieber hier als beim Buchen.
    ertrag_bez, _ = buch.konto_pruefen(db, a.ertragskonto)
    privat_bez, _ = buch.konto_pruefen(db, a.privatkonto)

    mandant_name = db.execute(
        text("SELECT name FROM mandant WHERE id = :m"), {"m": mandant_id}
    ).scalar() or "Mandant"

    # Der Buchungstext traegt bewusst NICHT die Freitextbeschreibung: `buchung`
    # speichert ihn im Klartext, die Beschreibung ist verschluesselt abgelegt.
    # Sie ueber den Buchungstext wieder im Klartext danebenzulegen, haette die
    # Verschluesselung zur Dekoration gemacht.
    buchungstext = f"{a.bezeichnung} {datum.strftime('%m/%Y')}"[:500]

    # --- Eigenbeleg erzeugen und ablegen -------------------------------
    pdf_bytes = berichte.eigenbeleg_wertabgabe(
        berichte.EigenbelegWertabgabeDaten(
            mandant_name=mandant_name,
            jahr=datum.year,
            buchungsdatum=datum.isoformat(),
            buchungstext=buchungstext,
            art_bezeichnung=a.bezeichnung,
            paragraph=a.paragraph,
            rechtsgrundlage=a.rechtsgrundlage,
            ermittlung=beschreibung,
            eingabeart=eingabeart,
            eingegeben=str(betrag),
            bemessungsgrundlage=str(bemessungsgrundlage),
            steuersatz=str(schluessel.steuersatz) if schluessel.steuersatz else None,
            umsatzsteuer=str(steuer),
            betrag=str(brutto),
            soll_konto=a.privatkonto,
            soll_bezeichnung=privat_bez,
            haben_konto=a.ertragskonto,
            haben_bezeichnung=ertrag_bez,
            eur_zeile=a.eur_zeile,
            verifiziert=a.verifiziert and schluessel.verifiziert,
        )
    )
    beleg = beleg_dienst.eigenbeleg_ablegen(
        db,
        mandant_id=mandant_id,
        inhalt=pdf_bytes,
        dateiname=f"Eigenbeleg_Wertabgabe_{art}_{datum.isoformat()}.pdf",
        wj=datum.year,
        erfasst_von=benutzer_id,
    )

    # --- Buchen: Privatkonto an Erloeskonto, brutto --------------------
    ergebnis = buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=a.privatkonto,
        haben_konto=a.ertragskonto,
        brutto=brutto,
        steuerschluessel=a.steuerschluessel,
        datum=datum,
        buchungstext=buchungstext,
        beleg_id=beleg.id,
        ip=ip,
    )

    # --- Protokollieren -------------------------------------------------
    db.execute(
        text(
            "INSERT INTO wertabgabe (mandant_id, wj_id, jahr, art, datum,"
            " bemessungsgrundlage, umsatzsteuer, betrag, beschreibung,"
            " buchung_id, eigenbeleg_id, created_by)"
            " VALUES (:m, :wj, :j, :a, :d, :bmg, :ust, :b, :besch, :bu, :bel, :u)"
        ),
        {
            "m": mandant_id,
            "wj": wj_id,
            "j": datum.year,
            "a": art,
            "d": datum,
            "bmg": bemessungsgrundlage,
            "ust": steuer,
            "b": brutto,
            "besch": sec.feld_verschluesseln(beschreibung),
            "bu": ergebnis.buchung_id,
            "bel": beleg.id,
            "u": benutzer_id,
        },
    )

    warnungen = list(ergebnis.warnungen)
    if not (a.verifiziert and schluessel.verifiziert):
        warnungen.append(
            f"Konto, Steuerschlüssel und Formularzeile dieser Entnahmeart "
            f"({a.paragraph}) sind noch nicht gegen DATEV und die amtliche "
            "Anleitung geprüft. Der Eigenbeleg ist entsprechend gekennzeichnet."
        )
    if not beschreibung:
        warnungen.append(
            "Es ist nicht festgehalten, wie der Wert ermittelt wurde. Der Wert "
            "einer Entnahme ist eine Schätzung; ohne festgehaltene Grundlage "
            "lässt sie sich in einer Prüfung nicht verteidigen (§ 162 AO)."
        )
    warnungen.append(
        "Diese Buchung ist unveränderbar. Stimmt etwas nicht, hilft nur ein "
        "Storno — danach lässt sich die Wertabgabe neu buchen."
    )

    return {
        "buchung_id": str(ergebnis.buchung_id),
        "eigenbeleg_id": str(beleg.id),
        "art": art,
        "datum": datum.isoformat(),
        "eingabeart": eingabeart,
        "eingegeben": str(betrag),
        "bemessungsgrundlage": str(bemessungsgrundlage),
        "umsatzsteuer": str(steuer),
        "betrag": str(brutto),
        "eur_zeile": a.eur_zeile,
        "verifiziert": a.verifiziert and schluessel.verifiziert,
        "warnungen": warnungen,
        "hinweis": f"{a.bezeichnung} gebucht: {pdf.betrag(bemessungsgrundlage)} € "
        f"zuzüglich {pdf.betrag(steuer)} € Umsatzsteuer "
        f"(Anlage EÜR Zeile {a.eur_zeile}).",
    }

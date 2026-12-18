"""Abschlussbuchungen ohne Zahlungsfluss (S6.13).

Am Jahresende gibt es Betriebsausgaben, denen kein Zahlungsfluss zugrunde
liegt. Zwei davon deckt MVP0 ab:

    Homeoffice-Tagespauschale   § 4 Abs. 5 S. 1 Nr. 6c EStG   Konto 4287
    Arbeitszimmer-Jahrespauschale § 4 Abs. 5 S. 1 Nr. 6b EStG Konto 4288

Beide werden gebucht wie jede andere Ausgabe — Aufwand an Gegenkonto —, nur
dass das Gegenkonto kein Bankkonto ist, sondern ein Verrechnungskonto
(§ 4 Abs. 3 EStG, nicht ergebniswirksam). Weil keine Rechnung existiert,
erzeugt die App zu jeder Buchung einen **Eigenbeleg** als PDF und legt ihn
unveraenderbar mit Pruefsumme ab (§ 146 AO, GoBD). Das ist die eigentliche
Pflicht aus S6.13.

Drei Dinge, an denen die Sache falsch wuerde:

**Der Betrag ist gedeckelt.** Die Tagespauschale ist 6 € je Tag, aber
hoechstens 1.260 € im Jahr. Wer 220 Tage ansetzt, bekommt nicht 1.320 €,
sondern 1.260 €. Der Deckel steht als Datum in `abschluss_pauschale`, nicht
als Zahl im Code.

**6b und 6c schliessen sich aus.** Fuer denselben Zeitraum gibt es entweder die
Arbeitszimmer-Jahrespauschale ODER die Homeoffice-Tagespauschale, nicht beide
(§ 4 Abs. 5 S. 1 Nr. 6c S. 3 EStG). Ist die eine im Jahr schon gebucht und
nicht storniert, weist der Dienst die andere ab.

**Nichts erfinden.** Betraege, Konten und Formularzeilen stehen in
`abschluss_pauschale` mit `verifiziert = false`, bis sie in der Kanzlei gegen
DATEV und die amtliche Anleitung geprueft sind. Der Vorbehalt wird bis auf den
Eigenbeleg und in die Antwort durchgereicht.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sperre
from app.services import belege as beleg_dienst
from app.services import berichte
from app.services import buchen as buch
from app.services import pdf
from app.services.buchen import BuchungsFehler

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Pauschale:
    art: str
    bezeichnung: str
    betrag_pro_tag: Decimal | None
    hoechstbetrag: Decimal | None
    aufwandskonto: str
    gegenkonto: str
    eur_zeile: str
    paragraph: str
    rechtsgrundlage: str
    erlaeuterung: str | None
    verifiziert: bool


def _pauschale_laden(db: Session, art: str, stichtag: date) -> Pauschale:
    zeile = db.execute(
        text(
            "SELECT art, bezeichnung, betrag_pro_tag, hoechstbetrag, aufwandskonto,"
            "       gegenkonto, eur_zeile, paragraph, rechtsgrundlage, erlaeuterung,"
            "       verifiziert"
            "  FROM abschluss_pauschale"
            " WHERE art = :a AND gueltig_ab <= :t"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY gueltig_ab DESC LIMIT 1"
        ),
        {"a": art, "t": stichtag},
    ).first()
    if not zeile:
        raise BuchungsFehler(
            f"Für „{art}“ ist zum {stichtag.isoformat()} keine Pauschale hinterlegt. "
            "Bitte app/seed/abschluss_pauschale.csv ergänzen und laden."
        )
    return Pauschale(
        art=zeile[0],
        bezeichnung=zeile[1],
        betrag_pro_tag=Decimal(zeile[2]) if zeile[2] is not None else None,
        hoechstbetrag=Decimal(zeile[3]) if zeile[3] is not None else None,
        aufwandskonto=zeile[4],
        gegenkonto=zeile[5],
        eur_zeile=zeile[6],
        paragraph=zeile[7],
        rechtsgrundlage=zeile[8],
        erlaeuterung=zeile[9],
        verifiziert=zeile[10],
    )


def pauschalen(db: Session, jahr: int) -> list[dict]:
    """Die zum Jahresende geltenden Pauschalen — fuer die Maske."""
    stichtag = date(jahr, 12, 31)
    zeilen = db.execute(
        text(
            "SELECT art FROM abschluss_pauschale"
            " WHERE gueltig_ab <= :t AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY art"
        ),
        {"t": stichtag},
    ).scalars().all()
    ergebnis = []
    for art in zeilen:
        p = _pauschale_laden(db, art, stichtag)
        _, aufwand_bez, _ = _konto(db, p.aufwandskonto)
        ergebnis.append(
            {
                "art": p.art,
                "bezeichnung": p.bezeichnung,
                "tagesbezogen": p.betrag_pro_tag is not None,
                "betrag_pro_tag": str(p.betrag_pro_tag) if p.betrag_pro_tag else None,
                "hoechstbetrag": str(p.hoechstbetrag) if p.hoechstbetrag else None,
                "aufwandskonto": p.aufwandskonto,
                "aufwand_bezeichnung": aufwand_bez,
                "eur_zeile": p.eur_zeile,
                "paragraph": p.paragraph,
                "erlaeuterung": p.erlaeuterung,
                "verifiziert": p.verifiziert,
            }
        )
    return ergebnis


def _konto(db: Session, nummer: str) -> tuple[str, str, bool]:
    """(Nummer, Bezeichnung, verifiziert) aus dem SKR03. Wirft, wenn es fehlt."""
    bez, ok = buch.konto_pruefen(db, nummer)
    return nummer, bez, ok


def _wj_id(db: Session, mandant_id: UUID, jahr: int) -> UUID:
    wj = db.execute(
        text("SELECT id FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = :j"),
        {"m": mandant_id, "j": jahr},
    ).scalar()
    if wj is None:
        raise BuchungsFehler(
            f"Für {jahr} ist kein Wirtschaftsjahr angelegt. Bitte zuerst im "
            "gewünschten Jahr eine Buchung anlegen oder das Jahr einrichten."
        )
    return wj


def _wirksame(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Die im Jahr wirksamen (nicht stornierten) Abschlussbuchungen.

    Wirksamkeit wird abgeleitet, nicht gespeichert — ueber `buchung_status`,
    wie ueberall im Projekt. Eine stornierte Abschlussbuchung zaehlt nicht und
    gibt die Art fuer eine Neubuchung wieder frei.
    """
    zeilen = db.execute(
        text(
            """
            SELECT a.id, a.art, a.betrag, a.tage, a.buchung_id, a.eigenbeleg_id,
                   a.created_at
              FROM abschlussbuchung a
              JOIN buchung_status s ON s.id = a.buchung_id
             WHERE a.mandant_id = :m AND a.jahr = :j
               AND NOT s.storniert AND NOT s.ist_stornobuchung
             ORDER BY a.created_at
            """
        ),
        {"m": mandant_id, "j": jahr},
    ).all()
    return [
        {
            "id": str(z[0]),
            "art": z[1],
            "betrag": str(Decimal(z[2]).quantize(CENT, rounding=ROUND_HALF_UP)),
            "tage": z[3],
            "buchung_id": str(z[4]),
            "eigenbeleg_id": str(z[5]),
            "gebucht_am": z[6].isoformat(),
        }
        for z in zeilen
    ]


# Die beiden Arten, die sich gegenseitig ausschliessen (§ 4 Abs. 5 S. 1 Nr. 6c
# S. 3 EStG: fuer denselben Zeitraum nicht neben dem Arbeitszimmer).
_AUSSCHLUSS = {
    "HOMEOFFICE_TAGESPAUSCHALE": "ARBEITSZIMMER_JAHRESPAUSCHALE",
    "ARBEITSZIMMER_JAHRESPAUSCHALE": "HOMEOFFICE_TAGESPAUSCHALE",
}


def stand(db: Session, mandant_id: UUID, jahr: int) -> dict:
    """Was ist fuer das Jahr schon gebucht — fuer die Maske."""
    return {"jahr": jahr, "gebucht": _wirksame(db, mandant_id, jahr)}


def _betrag_ermitteln(
    p: Pauschale, tage: int | None
) -> tuple[Decimal, list[tuple[str, str]]]:
    """Rechnet den anzusetzenden Betrag und die Herleitung fuer den Eigenbeleg.

    Gibt (Betrag, Berechnungszeilen) zurueck. Die Zeilen sind schon als Text
    formatiert — derselbe Formatierer wie im PDF, damit auf dem Beleg dieselbe
    Schreibweise steht.
    """
    if p.betrag_pro_tag is not None:
        # Tagesbezogen (Homeoffice).
        if tage is None or tage <= 0:
            raise BuchungsFehler(
                "Für die Tagespauschale wird die Zahl der Tage überwiegend "
                "häuslicher Tätigkeit gebraucht."
            )
        if tage > 366:
            raise BuchungsFehler("Ein Jahr hat höchstens 366 Tage.")
        roh = (p.betrag_pro_tag * Decimal(tage)).quantize(CENT, rounding=ROUND_HALF_UP)
        betrag = roh
        zeilen = [
            ("Kalendertage überwiegend häuslicher Tätigkeit", str(tage)),
            (f"Betrag je Tag ({p.paragraph})", f"{pdf.betrag(p.betrag_pro_tag)} €"),
            ("Tage × Betrag", f"{pdf.betrag(roh)} €"),
        ]
        if p.hoechstbetrag is not None and roh > p.hoechstbetrag:
            betrag = p.hoechstbetrag
            zeilen.append(
                (f"Höchstbetrag im Jahr ({p.paragraph})", f"{pdf.betrag(p.hoechstbetrag)} €")
            )
        return betrag, zeilen

    # Fester Jahresbetrag (Arbeitszimmer-Jahrespauschale).
    if p.hoechstbetrag is None:
        raise BuchungsFehler(
            f"Die Pauschale „{p.art}“ ist unvollständig konfiguriert (weder "
            "Tagessatz noch Jahresbetrag)."
        )
    if tage is not None:
        raise BuchungsFehler(
            "Die Arbeitszimmer-Jahrespauschale ist ein fester Jahresbetrag und "
            "kennt keine Tage."
        )
    betrag = p.hoechstbetrag.quantize(CENT, rounding=ROUND_HALF_UP)
    zeilen = [(f"Jahrespauschale ({p.paragraph})", f"{pdf.betrag(betrag)} €")]
    return betrag, zeilen


def buchen_pauschale(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    art: str,
    jahr: int,
    tage: int | None = None,
    ip: str | None = None,
) -> dict:
    """Bucht eine Abschlusspauschale samt Pflicht-Eigenbeleg.

    Reihenfolge: erst pruefen (Ausschluss, Doppelung), dann den Eigenbeleg
    erzeugen und ablegen, dann buchen, dann protokollieren. Der Eigenbeleg
    entsteht VOR der Buchung, weil die Buchung ihn als Beleg referenziert und
    `buchung.beleg_id` danach unveraenderbar ist.
    """
    if art not in _AUSSCHLUSS:
        raise BuchungsFehler(f"Unbekannte Abschlussart „{art}“.")

    sperre.jahresvorgang(db, mandant_id)
    stichtag = date(jahr, 12, 31)
    wj_id = _wj_id(db, mandant_id, jahr)
    p = _pauschale_laden(db, art, stichtag)

    # Ausschluss und Doppelung gegen die wirksamen Buchungen des Jahres.
    wirksam = _wirksame(db, mandant_id, jahr)
    for w in wirksam:
        if w["art"] == art:
            raise BuchungsFehler(
                f"Für {jahr} ist „{p.bezeichnung}“ bereits gebucht. Eine erneute "
                "Buchung würde den Betrag verdoppeln. Wenn etwas nicht stimmt, "
                "zuerst die bestehende Buchung stornieren."
            )
        if w["art"] == _AUSSCHLUSS[art]:
            raise BuchungsFehler(
                f"Für {jahr} ist bereits die andere Pauschale gebucht. Homeoffice-"
                "Tagespauschale und Arbeitszimmer-Jahrespauschale schließen sich für "
                "denselben Zeitraum aus (§ 4 Abs. 5 S. 1 Nr. 6c EStG). Zum Wechseln "
                "die bestehende Buchung stornieren."
            )

    betrag, berechnung = _betrag_ermitteln(p, tage)

    # Konten und ihre Bezeichnungen (auch fuer den Beleg). konto_pruefen wirft,
    # wenn ein Konto im SKR03 fehlt — dann lieber hier als beim Buchen.
    _, aufwand_bez, _ = _konto(db, p.aufwandskonto)
    _, gegen_bez, _ = _konto(db, p.gegenkonto)

    mandant_name = db.execute(
        text("SELECT name FROM mandant WHERE id = :m"), {"m": mandant_id}
    ).scalar() or "Mandant"

    buchungstext = f"{p.bezeichnung} {jahr}"[:500]

    # --- Eigenbeleg erzeugen und ablegen -------------------------------
    pdf_bytes = berichte.eigenbeleg_abschlussbuchung(
        berichte.EigenbelegDaten(
            mandant_name=mandant_name,
            art_bezeichnung=p.bezeichnung,
            paragraph=p.paragraph,
            rechtsgrundlage=p.rechtsgrundlage,
            jahr=jahr,
            buchungsdatum=stichtag.isoformat(),
            buchungstext=buchungstext,
            berechnung=berechnung,
            soll_konto=p.aufwandskonto,
            soll_bezeichnung=aufwand_bez,
            haben_konto=p.gegenkonto,
            haben_bezeichnung=gegen_bez,
            betrag=str(betrag),
            eur_zeile=p.eur_zeile,
            verifiziert=p.verifiziert,
        )
    )
    beleg = beleg_dienst.eigenbeleg_ablegen(
        db,
        mandant_id=mandant_id,
        inhalt=pdf_bytes,
        dateiname=f"Eigenbeleg_{art}_{jahr}.pdf",
        wj=jahr,
        erfasst_von=benutzer_id,
    )

    # --- Buchen (Kurzform, ueber den gehaerteten Weg mit Hash-Kette) ----
    ergebnis = buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto=p.aufwandskonto,
        haben_konto=p.gegenkonto,
        brutto=betrag,
        # Kein Umsatz, keine Steuer — wie die AfA.
        steuerschluessel="0",
        datum=stichtag,
        buchungstext=buchungstext,
        beleg_id=beleg.id,
        ip=ip,
    )

    # --- Protokollieren -------------------------------------------------
    db.execute(
        text(
            "INSERT INTO abschlussbuchung (mandant_id, wj_id, jahr, art, betrag,"
            " tage, buchung_id, eigenbeleg_id, created_by)"
            " VALUES (:m, :wj, :j, :a, :b, :tage, :bu, :bel, :u)"
        ),
        {
            "m": mandant_id,
            "wj": wj_id,
            "j": jahr,
            "a": art,
            "b": betrag,
            "tage": tage if p.betrag_pro_tag is not None else None,
            "bu": ergebnis.buchung_id,
            "bel": beleg.id,
            "u": benutzer_id,
        },
    )

    warnungen = list(ergebnis.warnungen)
    if not p.verifiziert:
        warnungen.append(
            f"Betrag, Konten und Formularzeile dieser Pauschale ({p.paragraph}) "
            "sind noch nicht gegen DATEV und die amtliche Anleitung geprüft. Der "
            "Eigenbeleg ist entsprechend gekennzeichnet."
        )
    warnungen.append(
        "Diese Buchung ist unveränderbar. Stimmt etwas nicht, hilft nur ein "
        "Storno — danach lässt sich die Pauschale neu buchen."
    )

    return {
        "buchung_id": str(ergebnis.buchung_id),
        "eigenbeleg_id": str(beleg.id),
        "art": art,
        "jahr": jahr,
        "betrag": str(betrag),
        "eur_zeile": p.eur_zeile,
        "verifiziert": p.verifiziert,
        "warnungen": warnungen,
        "hinweis": f"{p.bezeichnung} {jahr} gebucht: {pdf.betrag(betrag)} € "
        f"(Anlage EÜR Zeile {p.eur_zeile}).",
    }

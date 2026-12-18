"""E-Rechnung entgegennehmen, ablegen, auslesen und einen Buchungsvorschlag bilden.

Der Ablauf ist bewusst dreistufig getrennt:

1. Die Datei wird als ganz normaler BELEG abgelegt — mit Prüfsumme,
   Dublettenerkennung und Aufbewahrung. Das Original bleibt unangetastet,
   auch wenn das Auslesen misslingt. Genau das verlangt die Aufbewahrungs-
   pflicht: Nicht die extrahierten Daten sind der Beleg, sondern die Datei.

2. Die Daten werden ausgelesen und gespeichert. Was nicht gelesen werden
   konnte, steht in `fehlende_felder` — sichtbar, nicht stillschweigend leer.

3. Ein Buchungsvorschlag wird gebildet — als Kopf plus **eine Zeile je
   Steuersatz** (S2.4). Er wird NICHT gebucht. Ein Mensch sieht ihn, ergänzt
   je Zeile das Aufwandskonto und bestätigt. Eine Rechnung ist maschinen-
   lesbar, aber deshalb nicht automatisch richtig kontiert — und Buchungen
   sind unveränderbar.

Bis zum 31.08.2026 nahm der Vorschlag per `max()` den Steuersatz mit der
größten Bemessungsgrundlage und warnte, der Rest sei gesondert zu erfassen.
Das war ehrlich, solange die Buchungsmaske nur ein Kontenpaar konnte — aber
es hiess, dass eine Rechnung mit 19 % und 7 % zwei Buchungen brauchte, obwohl
sie ein Geschäftsvorfall ist. Seit S1.2 kann der Buchungsweg n Positionen,
und der Vorschlag nutzt das.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sicherheit as sec
from app.services import belege as beleg_dienst
from app.services import erechnung as parser
from app.services.buchen import BuchungsFehler


@dataclass
class Vorschlagszeile:
    """Eine vorgeschlagene Buchungszeile — je Steuersatz der Rechnung eine.

    `konto` fehlt mit Absicht: Ob eine Rechnung Bürobedarf, Fachliteratur oder
    Fremdleistung ist, steht in keinem E-Rechnungsformat. Das entscheidet der
    Mensch, und zwar je Zeile — genau deshalb ist die Aufteilung überhaupt
    nötig. Zwei Steuersätze bedeuten fast immer zwei verschiedene Aufwandsarten.

    `betrag` ist der Bruttobetrag dieses Steuersatz-Blocks, also Bemessung plus
    Steuer. `bemessung` und `steuerbetrag` stehen daneben, damit der Nutzer den
    Block auf der Rechnung wiederfindet, ohne nachzurechnen.
    """

    soll_haben: str
    betrag: str
    bemessung: str | None
    steuerbetrag: str | None
    satz: str | None
    kategorie: str | None
    steuerschluessel: str | None
    steuerschluessel_bezeichnung: str | None
    bezeichnung: str


@dataclass
class Vorschlag:
    """Was aus der Rechnung abgeleitet werden konnte."""

    erech_id: UUID
    beleg_id: UUID
    ist_erechnung: bool | None
    begruendung: str | None
    rechnungsnummer: str | None
    rechnungsdatum: str | None
    buchungsdatum: str
    verkaeufer: str | None
    betrag_brutto: str | None
    zeilen: list[Vorschlagszeile]
    gegenkonto: str
    gegenkonto_seite: str
    gegenkonto_betrag: str | None
    buchungstext: str
    warnungen: list[str]
    fehlende_felder: list[str]


# Die Steuerkategorie der Rechnung sagt, WAS für ein Umsatz vorliegt; der
# Steuersatz sagt, WIE VIEL. Aus beidem zusammen ergibt sich der Schlüssel.
# Gesucht wird in den Stammdaten, damit die Zuordnung nicht im Code klebt.
def _schluessel_finden(
    db: Session, kategorie: str | None, satz: Decimal | None, datum
) -> tuple[str | None, str | None, str | None]:
    """Sucht den passenden Steuerschlüssel für die Eingangsseite.

    Gibt (schluessel, bezeichnung, warnung) zurück. Findet sich keiner, ist das
    kein Fehler — der Nutzer wählt dann selbst. Ein geratener Schlüssel wäre
    schlimmer als gar keiner.
    """
    if kategorie == "AE":
        return None, None, (
            "Diese Rechnung weist Reverse Charge nach § 13b UStG aus. Der passende "
            "Steuerschlüssel ist noch nicht hinterlegt — bitte selbst wählen und den "
            "Schlüssel in den Stammdaten ergänzen."
        )
    if kategorie in ("K", "G"):
        return None, None, (
            "Diese Rechnung ist steuerfrei ausgewiesen "
            f"(Kategorie {kategorie}: {parser.KATEGORIEN.get(kategorie, '')}). "
            "Bitte den passenden Schlüssel selbst wählen."
        )
    if satz is None:
        # Kein Steuersatz lesbar heisst NICHT "keine Umsatzsteuer". Die Profile
        # MINIMUM und BASIC WL enthalten ueberhaupt keine Steueraufteilung, und
        # auch ein fehlerhaft erzeugtes Dokument liefert hier None. Wuerde hier
        # Schluessel "0" vorbelegt, saehe der Vorschlag vollstaendig aus,
        # waere aber still falsch: der Vorsteuerabzug ginge verloren und die
        # Voranmeldung wuerde zu niedrig. Deshalb dieselbe Regel wie bei den
        # Kategorien oben — lieber kein Schluessel als ein geratener.
        kat_zusatz = (
            f" (Steuerkategorie {kategorie}: {parser.KATEGORIEN.get(kategorie, '')})"
            if kategorie
            else ""
        )
        return None, None, (
            f"Aus dieser Rechnung liess sich kein Steuersatz auslesen{kat_zusatz}. "
            "Es wird deshalb kein Steuerschluessel vorbelegt — bitte selbst waehlen. "
            "Das bedeutet ausdruecklich nicht, dass die Rechnung keine Umsatzsteuer "
            "enthaelt: Die Profile MINIMUM und BASIC WL fuehren keine Steuerangaben."
        )
    if satz == 0:
        return "0", "Ohne Umsatzsteuer", None

    zeile = db.execute(
        text(
            "SELECT schluessel, bezeichnung FROM steuerschluessel"
            " WHERE art = 'VST' AND steuersatz = :satz AND gueltig_ab <= :t"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
            " ORDER BY verifiziert DESC, gueltig_ab DESC LIMIT 1"
        ),
        {"satz": satz, "t": datum},
    ).first()
    if not zeile:
        return None, None, (
            f"Für den Steuersatz {satz} % ist kein Vorsteuer-Schlüssel hinterlegt. "
            "Bitte selbst wählen."
        )
    return zeile[0], zeile[1], None


def _zeilenbezeichnung(satz, kategorie) -> str:
    """Wie der Block auf der Rechnung heisst — zum Wiederfinden, nicht als Beleg."""
    teile = []
    if satz is not None:
        teile.append(f"{satz} %")
    if kategorie:
        teile.append(parser.KATEGORIEN.get(kategorie, kategorie))
    return " · ".join(teile) or "ohne Steuerangabe"


def _zeilen_bilden(db: Session, r, datum) -> tuple[list[Vorschlagszeile], list[str]]:
    """Aus der Steueraufteilung der Rechnung je Satz eine Buchungszeile.

    Die Richtung kommt aus dem Rechnungstyp: Eine Gutschrift (UNTDID 381)
    mindert den Aufwand, ihre Zeilen gehoeren also ins Haben und das
    Gegenkonto ins Soll. Der Parser hat den Typcode bereits ausgewertet; hier
    wird er nur noch angewandt — geraten wird nichts.

    Was sich nicht in eine Zeile bringen laesst, wird uebersprungen und
    gemeldet, nicht geschaetzt. Eine uebersprungene Zeile faellt beim Buchen
    sofort auf, weil die Summe dann nicht zum Rechnungsbetrag passt; ein
    geschaetzter Betrag faellt nie auf.
    """
    seite = "H" if r.richtungsfaktor < 0 else "S"
    zeilen: list[Vorschlagszeile] = []
    warnungen: list[str] = []

    if not r.steueraufteilung:
        # Keine Steueraufteilung: MINIMUM und BASIC WL fuehren keine, und ein
        # fehlerhaft erzeugtes Dokument liefert hier ebenfalls nichts. Der
        # Gesamtbetrag ergibt dann eine einzige Zeile ohne Schluessel — mit
        # derselben Warnung wie bisher, damit niemand "kein Satz lesbar" als
        # "keine Umsatzsteuer" missversteht.
        _, _, warnung = _schluessel_finden(db, None, None, datum)
        if warnung:
            warnungen.append(warnung)
        if r.betrag_brutto is not None and r.betrag_brutto > 0:
            zeilen.append(
                Vorschlagszeile(
                    soll_haben=seite,
                    betrag=str(r.betrag_brutto),
                    bemessung=None,
                    steuerbetrag=None,
                    satz=None,
                    kategorie=None,
                    steuerschluessel=None,
                    steuerschluessel_bezeichnung=None,
                    bezeichnung="Gesamtbetrag der Rechnung",
                )
            )
        return zeilen, warnungen

    for s in r.steueraufteilung:
        bezeichnung = _zeilenbezeichnung(s.satz, s.kategorie)
        if s.bemessung is None:
            warnungen.append(
                f"Zum Steuersatz-Block „{bezeichnung}“ fehlt die "
                "Bemessungsgrundlage. Dieser Teil der Rechnung ist nicht "
                "vorbelegt — bitte selbst als eigene Zeile erfassen."
            )
            continue

        steuer = s.steuerbetrag if s.steuerbetrag is not None else Decimal("0.00")
        brutto = s.bemessung + steuer
        if brutto <= 0:
            # Positionen muessen groesser als null sein (CHECK betrag > 0).
            # Ein Null-Block ist keine Buchungszeile, sondern eine Angabe.
            warnungen.append(
                f"Der Steuersatz-Block „{bezeichnung}“ ergibt {brutto} € und "
                "wird deshalb nicht als Buchungszeile vorgeschlagen."
            )
            continue

        schluessel, schluessel_bez, warnung = _schluessel_finden(
            db, s.kategorie, s.satz, datum
        )
        if warnung:
            warnungen.append(warnung)

        zeilen.append(
            Vorschlagszeile(
                soll_haben=seite,
                betrag=str(brutto),
                bemessung=str(s.bemessung),
                steuerbetrag=str(steuer),
                satz=str(s.satz) if s.satz is not None else None,
                kategorie=s.kategorie,
                steuerschluessel=schluessel,
                steuerschluessel_bezeichnung=schluessel_bez,
                bezeichnung=bezeichnung,
            )
        )

    return zeilen, warnungen


def verarbeiten(
    db: Session, *, mandant_id: UUID, inhalt: bytes, dateiname: str
) -> Vorschlag:
    """Nimmt eine E-Rechnung entgegen und liefert einen Buchungsvorschlag."""
    # Schritt 1: Das Original als Beleg ablegen — vor dem Auslesen.
    # Misslingt das Auslesen, ist die Datei trotzdem archiviert.
    typ_erkannt = True
    try:
        beleg_dienst.typ_erkennen(inhalt)
    except beleg_dienst.BelegFehler:
        typ_erkannt = False

    if typ_erkannt:
        beleg = beleg_dienst.hochladen(
            db, mandant_id=mandant_id, inhalt=inhalt, dateiname=dateiname
        )
        beleg_id = beleg.id
    else:
        # Reines XML ist kein PDF und kein Bild — das Belegarchiv nimmt nur
        # diese drei Typen. XML wird deshalb hier direkt abgelegt.
        import hashlib

        hash_wert = hashlib.sha256(inhalt).hexdigest()
        vorhanden = db.execute(
            text("SELECT id FROM beleg WHERE mandant_id = :m AND datei_hash = :h"),
            {"m": mandant_id, "h": hash_wert},
        ).scalar()
        if vorhanden:
            beleg_id = vorhanden
        else:
            from app.services.belege import _bucket_sicherstellen, _minio

            pfad = f"{mandant_id}/erechnung/{hash_wert}.xml"
            klient = _minio()
            klient.put_object(
                Bucket=_bucket_sicherstellen(klient),
                Key=pfad,
                Body=inhalt,
                ContentType="application/xml",
                Metadata={"urspruenglicher_name": dateiname[:120]},
            )
            beleg_id = db.execute(
                text(
                    # erfassungsart ab Migration 0021: Der Beleg kam als
                    # E-Rechnung herein. Beim Anlegen gesetzt, weil der
                    # Trigger ein spaeteres UPDATE nicht zulaesst.
                    "INSERT INTO beleg (mandant_id, datei_hash, original_datei, typ,"
                    " aufbewahrungsklasse, erfassungsart)"
                    " VALUES (:m, :h, :p, 'XRECHNUNG', 'BELEG_8J', 'E_RECHNUNG')"
                    " RETURNING id"
                ),
                {"m": mandant_id, "h": hash_wert, "p": pfad},
            ).scalar_one()

    # Schon einmal verarbeitet?
    bereits = db.execute(
        text("SELECT id FROM erech_rechnung WHERE mandant_id = :m AND beleg_id = :b"),
        {"m": mandant_id, "b": beleg_id},
    ).scalar()
    if bereits:
        raise BuchungsFehler(
            "Diese Rechnung wurde bereits eingelesen. Sie steht in der Liste der "
            "offenen E-Rechnungen."
        )

    # Schritt 2: Auslesen
    r = parser.lesen(inhalt)
    warnungen = parser.summen_pruefen(r)

    if r.ist_erechnung is False:
        warnungen.insert(0, r.erechnung_begruendung or "")
    elif r.ist_erechnung is None and r.erechnung_begruendung:
        warnungen.insert(0, r.erechnung_begruendung)

    erech_id = db.execute(
        text(
            """
            INSERT INTO erech_rechnung (
                mandant_id, beleg_id, richtung, syntax, profil_urn, profil_name,
                ist_erechnung, erechnung_begruendung, rechnungsnummer, rechnungsdatum,
                leistungsdatum, leistung_von, leistung_bis, faellig_am,
                verkaeufer_name, verkaeufer_ustid_enc, verkaeufer_land,
                kaeufer_name, kaeufer_referenz,
                betrag_netto, betrag_ust, betrag_brutto, waehrung, fehlende_felder)
            VALUES (:m, :b, 'EMPFANG', :syntax, :purn, :pname, :ist, :begr, :nr, :rdat,
                    :ldat, :lvon, :lbis, :faellig, :vname, :vustid, :vland,
                    :kname, :kref, :netto, :ust, :brutto, :waehrung, :fehlend)
            RETURNING id
            """
        ),
        {
            "m": mandant_id,
            "b": beleg_id,
            "syntax": r.syntax,
            "purn": r.profil_urn,
            "pname": r.profil_name,
            "ist": r.ist_erechnung,
            "begr": r.erechnung_begruendung,
            "nr": r.rechnungsnummer,
            "rdat": r.rechnungsdatum,
            "ldat": r.leistungsdatum,
            "lvon": r.leistung_von,
            "lbis": r.leistung_bis,
            "faellig": r.faellig_am,
            "vname": r.verkaeufer_name,
            # USt-IdNr verschluesselt wie alle Steuerkennungen (SECURITY.md §1)
            "vustid": sec.feld_verschluesseln(r.verkaeufer_ustid),
            "vland": r.verkaeufer_land,
            "kname": r.kaeufer_name,
            "kref": r.kaeufer_referenz,
            "netto": r.betrag_netto,
            "ust": r.betrag_ust,
            "brutto": r.betrag_brutto,
            "waehrung": r.waehrung,
            "fehlend": r.fehlende_felder or None,
        },
    ).scalar_one()

    for s in r.steueraufteilung:
        db.execute(
            text(
                "INSERT INTO erech_steuersatz (rechnung_id, kategorie, satz, bemessung,"
                " steuerbetrag, befreiungsgrund) VALUES (:r, :k, :s, :b, :st, :g)"
            ),
            {
                "r": erech_id,
                "k": s.kategorie,
                "s": s.satz,
                "b": s.bemessung,
                "st": s.steuerbetrag,
                "g": s.befreiungsgrund,
            },
        )
    for p in r.positionen:
        db.execute(
            text(
                "INSERT INTO erech_position (rechnung_id, position_nr, bezeichnung,"
                " menge, einheit, einzelpreis, zeilenbetrag, steuer_kategorie, steuersatz)"
                " VALUES (:r, :nr, :bez, :menge, :einheit, :preis, :betrag, :kat, :satz)"
            ),
            {
                "r": erech_id,
                "nr": p.position_nr,
                "bez": p.bezeichnung,
                "menge": p.menge,
                "einheit": p.einheit,
                "preis": p.einzelpreis,
                "betrag": p.zeilenbetrag,
                "kat": p.steuer_kategorie,
                "satz": p.steuersatz,
            },
        )

    # Schritt 3: Vorschlag bilden — je Steuersatz eine eigene Zeile (S2.4).
    zeilen, zeilen_warnungen = _zeilen_bilden(
        db, r, r.rechnungsdatum or __import__("datetime").date.today()
    )
    warnungen.extend(zeilen_warnungen)

    # Das Gegenkonto traegt die Summe der Zeilen, nicht den ausgewiesenen
    # Rechnungsbetrag. Sonst ginge der Vorschlag nicht auf, sobald ein Block
    # uebersprungen werden musste — und ein Vorschlag, der sich nicht buchen
    # laesst, ist keiner. Weicht die Summe vom Rechnungsbetrag ab, steht das
    # als Warnung daneben.
    summe = sum((Decimal(z.betrag) for z in zeilen), Decimal("0.00"))
    if zeilen and r.betrag_brutto is not None and summe != r.betrag_brutto:
        warnungen.append(
            f"Die vorgeschlagenen Zeilen ergeben zusammen {summe} €, die Rechnung "
            f"weist {r.betrag_brutto} € aus. Bitte prüfen, welcher Betrag stimmt, "
            "bevor gebucht wird."
        )

    if r.richtungsfaktor < 0:
        warnungen.append(
            f"Es handelt sich um eine {r.typ_bezeichnung}. Der Vorschlag dreht die "
            "Buchungsrichtung deshalb um: Die Zeilen stehen im Haben, das "
            "Gegenkonto im Soll. Bitte besonders prüfen."
        )

    # Buchungsdatum: NICHT blind das Rechnungsdatum. Bei der EUeR zaehlt der
    # Zahlungszeitpunkt (§ 11 EStG) — eine aeltere Rechnung, die heute erfasst
    # und bezahlt wird, gehoert ins laufende Jahr. Liegt das Rechnungsdatum in
    # einem Jahr ohne angelegtes Wirtschaftsjahr, wuerde die Buchung ausserdem
    # schlicht scheitern. Vorgeschlagen wird deshalb das Rechnungsdatum nur,
    # wenn dafuer ein Wirtschaftsjahr existiert; sonst heute, mit Hinweis.
    import datetime as _dt

    heute = _dt.date.today()
    buchungsdatum = heute
    if r.rechnungsdatum:
        wj_vorhanden = db.execute(
            text(
                "SELECT 1 FROM wirtschaftsjahr WHERE mandant_id = :m AND jahr = :j"
            ),
            {"m": mandant_id, "j": r.rechnungsdatum.year},
        ).scalar()
        if wj_vorhanden:
            buchungsdatum = r.rechnungsdatum
        else:
            warnungen.append(
                f"Die Rechnung datiert vom {r.rechnungsdatum.isoformat()}, für "
                f"{r.rechnungsdatum.year} ist aber kein Wirtschaftsjahr angelegt. "
                "Als Buchungsdatum wird deshalb heute vorgeschlagen — bei der "
                "Einnahmen-Überschuss-Rechnung zählt ohnehin der Zahlungszeitpunkt, "
                "nicht das Rechnungsdatum (§ 11 EStG)."
            )

    text_teile = [t for t in (r.verkaeufer_name, r.rechnungsnummer) if t]

    # Gleiche Warnung mehrfach ist keine doppelte Information, sondern Laerm —
    # zwei Bloecke derselben Kategorie erzeugen sonst denselben Satz zweimal.
    ohne_dubletten: list[str] = []
    for w in warnungen:
        if w and w not in ohne_dubletten:
            ohne_dubletten.append(w)

    return Vorschlag(
        erech_id=erech_id,
        beleg_id=beleg_id,
        ist_erechnung=r.ist_erechnung,
        begruendung=r.erechnung_begruendung,
        rechnungsnummer=r.rechnungsnummer,
        rechnungsdatum=r.rechnungsdatum.isoformat() if r.rechnungsdatum else None,
        buchungsdatum=buchungsdatum.isoformat(),
        verkaeufer=r.verkaeufer_name,
        betrag_brutto=str(r.betrag_brutto) if r.betrag_brutto is not None else None,
        zeilen=zeilen,
        # 1200 Bank als Gegenkonto ist der haeufigste Fall bei der EUeR, wo
        # nach Zahlung gebucht wird. Der Nutzer kann es aendern.
        gegenkonto="1200",
        gegenkonto_seite="S" if r.richtungsfaktor < 0 else "H",
        gegenkonto_betrag=str(summe) if zeilen else None,
        buchungstext=" ".join(text_teile)[:200] or "E-Rechnung",
        warnungen=ohne_dubletten,
        fehlende_felder=r.fehlende_felder,
    )


def offene_rechnungen(db: Session, mandant_id: UUID) -> list[dict]:
    """E-Rechnungen, die noch nicht gebucht sind."""
    zeilen = db.execute(
        text(
            """
            SELECT id, rechnungsnummer, rechnungsdatum, verkaeufer_name,
                   betrag_brutto, waehrung, profil_name, ist_erechnung,
                   faellig_am, beleg_id, fehlende_felder
              FROM erech_rechnung
             WHERE mandant_id = :m AND gebucht_als IS NULL
             ORDER BY rechnungsdatum DESC NULLS LAST, created_at DESC
             LIMIT 100
            """
        ),
        {"m": mandant_id},
    ).all()
    return [
        {
            "id": str(z[0]),
            "rechnungsnummer": z[1],
            "rechnungsdatum": z[2].isoformat() if z[2] else None,
            "verkaeufer": z[3],
            "betrag_brutto": str(z[4]) if z[4] is not None else None,
            "waehrung": z[5],
            "profil": z[6],
            "ist_erechnung": z[7],
            "faellig_am": z[8].isoformat() if z[8] else None,
            "beleg_id": str(z[9]),
            "fehlende_felder": list(z[10]) if z[10] else [],
        }
        for z in zeilen
    ]


def als_gebucht_vermerken(
    db: Session, *, mandant_id: UUID, erech_id: UUID, buchung_id: UUID
) -> None:
    """Verbindet die E-Rechnung mit der Buchung, die aus ihr entstanden ist.

    Die ID kommt aus der Anfrage. Ohne den Mandanten in der Bedingung liess
    sich damit die offene Rechnung eines ANDEREN als gebucht markieren
    (AUDIT-01); der Fremdschluessel kennt den Mandanten nicht. Wie beim
    Bankumsatz faellt die Buchung mit, wenn es nichts zu verbinden gibt.
    """
    getroffen = db.execute(
        text(
            "UPDATE erech_rechnung SET gebucht_als = :b"
            " WHERE id = :e AND mandant_id = :m AND gebucht_als IS NULL"
        ),
        {"b": buchung_id, "e": erech_id, "m": mandant_id},
    ).rowcount
    if not getroffen:
        raise parser.ERechnungFehler(
            "Diese E-Rechnung ist nicht mehr offen — sie wurde bereits gebucht."
        )

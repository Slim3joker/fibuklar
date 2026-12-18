"""Stornobuchungen und Auswertungen je Konto.

Storno ist bei unveraenderbaren Buchungen der EINZIGE Weg zur Korrektur. Es
wird nichts geloescht und nichts ueberschrieben: Es entsteht eine zweite
Buchung, die die erste spiegelt, und beide bleiben im Journal sichtbar. Genau
das verlangen die GoBD — eine verschwundene Fehlbuchung waere der Mangel, den
die Unveraenderbarkeit verhindern soll.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import sperre
from app.services import kette as kette_dienst
from app.services.buchen import BuchungsFehler


def stornieren(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    buchung_id: UUID,
    grund: str,
    ip: str | None = None,
) -> UUID:
    """Erzeugt die Gegenbuchung.

    Der Stornosatz ist die spiegelbildliche Buchung: Was im Soll stand, steht
    jetzt im Haben und umgekehrt. Betraege bleiben positiv — eine Minusbuchung
    waere keine Korrektur, sondern eine Verfaelschung des Journals.
    """
    if not grund.strip():
        raise BuchungsFehler("Bitte einen Grund für das Storno angeben.")

    # Vor der Pruefung „schon storniert?", nicht erst beim Nummernkreis: Sonst
    # kommen zwei gleichzeitige Anfragen beide daran vorbei (AUDIT-01).
    sperre.storno(db, buchung_id)
    kopf = db.execute(
        text(
            "SELECT b.wj_id, b.buchungstext, b.buchungsdatum, s.storniert,"
            "       s.ist_stornobuchung, b.leistungsdatum"
            "  FROM buchung b JOIN buchung_status s ON s.id = b.id"
            " WHERE b.id = :id AND b.mandant_id = :m"
        ),
        {"id": buchung_id, "m": mandant_id},
    ).first()
    if not kopf:
        raise BuchungsFehler("Diese Buchung gibt es nicht.")
    (
        wj_id,
        alter_text,
        altes_datum,
        bereits_storniert,
        ist_storno,
        altes_leistungsdatum,
    ) = kopf

    if bereits_storniert:
        raise BuchungsFehler("Diese Buchung wurde bereits storniert.")
    if ist_storno:
        raise BuchungsFehler(
            "Eine Stornobuchung lässt sich nicht stornieren. Wenn das Storno "
            "falsch war, buche den Vorgang neu."
        )

    positionen = db.execute(
        text(
            "SELECT position_nr, konto_nr, soll_haben, betrag, steuerschluessel,"
            "       steuersatz, steuerbetrag"
            "  FROM buchungsposition WHERE buchung_id = :id ORDER BY position_nr"
        ),
        {"id": buchung_id},
    ).all()
    if not positionen:
        raise BuchungsFehler("Zu dieser Buchung gibt es keine Positionen.")

    beleg_nr = db.execute(
        text(
            "UPDATE nummernkreis SET naechste_nr = naechste_nr + 1"
            " WHERE wj_id = :wj AND art = 'BELEG' RETURNING naechste_nr - 1"
        ),
        {"wj": wj_id},
    ).scalar()

    # Das Storno wird auf HEUTE gebucht, nicht auf das Datum des Originals.
    # Ein Storno rueckwirkend in eine abgeschlossene Periode zu legen, wuerde
    # bereits gemeldete Zahlen nachtraeglich veraendern.
    #
    # Das LEISTUNGSDATUM ist davon ausgenommen und wird vom Original geerbt.
    # Heute wurde keine Leistung erbracht — das Storno bezieht sich auf
    # dieselbe Leistung wie die Buchung, die es aufhebt. Seit die UStVA nach
    # dem Leistungsdatum zuordnet, ist das nicht mehr nur genauer, sondern
    # notwendig: Stuende hier „heute", zerrisse das Storno den Ausgleich.
    # Original mit Leistungsdatum 30.06., erfasst und storniert am 03.07. —
    # der Juni meldete dann einen Umsatz, den es nie gab, der Juli eine
    # negative Bemessungsgrundlage. Der einzige zugelassene Korrekturweg
    # erzeugte damit selbst die Falschmeldung.
    #
    # NULL wird als NULL geerbt: Ein Original ohne erfasstes Leistungsdatum
    # faellt ueber COALESCE auf sein Buchungsdatum, das Storno auf seines.
    # Das ist derselbe Zustand wie vor dieser Aenderung.
    heute = date.today()

    # Die Kette des ORIGINALS wird fortgeschrieben, nicht die des laufenden
    # Jahres: wj_id ist oben vom Original geerbt. Ein 2025er Vorgang, der 2026
    # storniert wird, verlaengert damit die 2025er Kette. Genau deshalb laeuft
    # die Kette je (Mandant, Wirtschaftsjahr) und nicht je Mandant — sonst
    # haetten zwei gleichzeitig offene Ketten denselben Kopf gelesen.
    #
    # Reihenfolge wie im Buchungsdienst: erst 'BELEG' (oben), dann 'KETTE'.
    platz = kette_dienst.kette_vorbereiten(db, mandant_id=mandant_id, wj_id=wj_id)
    jetzt = db.execute(text("SELECT now()")).scalar_one()

    # Erst zusammensetzen, dann normalisieren, dann schneiden — NFC vor dem
    # Schnitt, weil die Kuerzung Codepoints zaehlt und NFD an anderer Stelle
    # schneidet als NFC.
    storno_text = kette_dienst.text_normalisieren(f"Storno zu Beleg — {alter_text}")

    positions_daten = [
        {
            "position_nr": p[0],
            "konto_nr": p[1],
            "soll_haben": "H" if p[2] == "S" else "S",  # gespiegelt
            "betrag": p[3],
            "steuerschluessel": p[4],
            "steuersatz": p[5],
            "steuerbetrag": p[6],
            "oss_land_code": None,
            # Das Storno erbt keinen Hint: Es ist keine Erfassung des Nutzers.
            # NULL wird als n0: kodiert, nicht ausgelassen.
            "hint_regel_id": None,
        }
        for p in positionen
    ]

    kopf_daten = {
        "mandant_id": mandant_id,
        "wj_id": wj_id,
        "beleg_nr": beleg_nr,
        "buchungsdatum": heute,
        "belegdatum": heute,
        "leistungsdatum": altes_leistungsdatum,
        "ust_periode": f"{heute.year:04d}-{heute.month:02d}",
        "wirtschaftliche_zuordnung_wj_id": None,
        "buchungstext": storno_text,
        "waehrung": "EUR",
        "betrag_waehrung": None,
        "umrechnungskurs": Decimal("1.000000"),
        "kursdatum": None,
        "kursquelle": None,
        "beleg_id": None,
        "stornobuchung_von_id": buchung_id,
        "erfasst_am": jetzt,
        "created_at": jetzt,
        "created_by": benutzer_id,
        "hash_algo": kette_dienst.FASSUNG,
        "kette_seq": platz.kette_seq,
    }
    kopf_daten["hash"] = kette_dienst.buchung_hash(
        platz.hash_prev, kopf_daten, positions_daten
    )
    kopf_daten["hash_prev"] = platz.hash_prev

    storno_id = db.execute(
        text(
            "INSERT INTO buchung (mandant_id, wj_id, beleg_nr, buchungsdatum, belegdatum,"
            " leistungsdatum, ust_periode, wirtschaftliche_zuordnung_wj_id, buchungstext,"
            " waehrung, betrag_waehrung, umrechnungskurs, kursdatum, kursquelle,"
            " beleg_id, stornobuchung_von_id, erfasst_am, created_at, created_by,"
            " created_ip, hash_prev, hash, hash_algo, kette_seq)"
            " VALUES (:m, :wj, :nr, :d, :d, :ld, :periode, :wzwj, :txt,"
            " :waehrung, :betrag_waehrung, :kurs, :kursdatum, :kursquelle,"
            " :beleg, :orig, :erfasst_am, :created_at, :u,"
            " :ip, :hash_prev, :hash, :hash_algo, :kette_seq)"
            " RETURNING id"
        ),
        {
            "m": mandant_id,
            "wj": wj_id,
            "nr": beleg_nr,
            "d": heute,
            "ld": altes_leistungsdatum,
            "periode": kopf_daten["ust_periode"],
            "wzwj": None,
            "txt": storno_text,
            "waehrung": "EUR",
            "betrag_waehrung": None,
            "kurs": kopf_daten["umrechnungskurs"],
            "kursdatum": None,
            "kursquelle": None,
            "beleg": None,
            "orig": buchung_id,
            "erfasst_am": jetzt,
            "created_at": jetzt,
            "u": benutzer_id,
            "ip": ip,
            "hash_prev": kopf_daten["hash_prev"],
            "hash": kopf_daten["hash"],
            "hash_algo": kopf_daten["hash_algo"],
            "kette_seq": kopf_daten["kette_seq"],
        },
    ).scalar_one()

    for pos_daten in positions_daten:
        db.execute(
            text(
                "INSERT INTO buchungsposition (buchung_id, position_nr, konto_nr,"
                " soll_haben, betrag, steuerschluessel, steuersatz, steuerbetrag,"
                " oss_land_code, hint_regel_id)"
                " VALUES (:b, :position_nr, :konto_nr, :soll_haben, :betrag,"
                " :steuerschluessel, :steuersatz, :steuerbetrag, :oss_land_code,"
                " :hint_regel_id)"
            ),
            {"b": storno_id, **pos_daten},
        )

    db.execute(
        text(
            # CAST(... AS text) statt ::text — die Doppelpunkt-Schreibweise
            # kollidiert mit der Parametersyntax von SQLAlchemy.
            "INSERT INTO audit_log (mandant_id, user_id, ip, aktion, objekt_typ,"
            " objekt_id, payload) VALUES (:m, :u, :ip, 'STORNO', 'BUCHUNG', :o,"
            # Beide Werte brauchen einen ausdruecklichen Typ: jsonb_build_object
            # ist variadisch, PostgreSQL kann den Typ eines nackten Parameters
            # dort nicht ableiten.
            " jsonb_build_object('storno_id', CAST(:s AS text), 'grund', CAST(:g AS text)))"
        ),
        {
            "m": mandant_id,
            "u": benutzer_id,
            "ip": ip,
            "o": buchung_id,
            "s": str(storno_id),
            "g": grund.strip()[:500],
        },
    )
    return storno_id


# ---------------------------------------------------------------------------
# Auswertungen
# ---------------------------------------------------------------------------
def abschlusswege(db: Session, nummern: list[str]) -> dict[str, dict]:
    """Was zum Jahresende mit jedem der Konten geschieht (KONTEN-02).

    Aus `konto_abschlussweg`, je Konto der ENGSTE Bereich, der es enthaelt —
    so ueberstimmt die Zeile fuer 1360 die fuer die ganze Klasse 1. Konten
    ohne passenden Bereich (etwa Personenkonten mit mehr als vier Stellen)
    fehlen im Ergebnis; die Oberflaeche zeigt dann "nicht zugeordnet" statt
    einer geratenen Angabe.
    """
    if not nummern:
        return {}
    zeilen = db.execute(
        text(
            """
            SELECT n.nr, a.weg, a.ziel_konto, zk.bezeichnung, a.erlaeuterung,
                   a.fundstelle, a.verifiziert
              FROM unnest(CAST(:nummern AS TEXT[])) AS n(nr)
              JOIN LATERAL (
                    SELECT *
                      FROM konto_abschlussweg a
                     WHERE n.nr ~ '^[0-9]{4}$'
                       AND n.nr BETWEEN a.konto_von AND a.konto_bis
                     ORDER BY CAST(a.konto_bis AS INTEGER) - CAST(a.konto_von AS INTEGER)
                     LIMIT 1
                   ) a ON TRUE
              LEFT JOIN konto zk ON zk.nummer = a.ziel_konto AND zk.mandant_id IS NULL
            """
        ),
        {"nummern": list(nummern)},
    ).all()
    return {
        z[0]: {
            "weg": z[1],
            "ziel_konto": z[2],
            "ziel_bezeichnung": z[3],
            "erlaeuterung": z[4],
            "fundstelle": z[5],
            "verifiziert": z[6],
        }
        for z in zeilen
    }


def _nicht_ausgeglichen(abschluss: dict | None, saldo: Decimal) -> bool:
    """Ein Verrechnungskonto, das nicht auf null steht. Nur fuer den Weg
    AUSGLEICHEN — ein Bankkonto mit Saldo ist kein Befund, sondern Alltag."""
    return bool(abschluss) and abschluss["weg"] == "AUSGLEICHEN" and saldo != 0


def saldenliste(db: Session, mandant_id: UUID, jahr: int | None = None) -> dict:
    """Alle bebuchten Konten eines Wirtschaftsjahres mit Soll, Haben und Saldo.

    Ohne `jahr` waeren die Buchungen aller Jahre in einer Liste addiert. Das
    sieht plausibel aus und ist trotzdem keine Saldenliste: Sie gehoert immer
    zu genau einem Wirtschaftsjahr (§ 4 Abs. 3 EStG rechnet je Jahr ab).
    Gefiltert wird ueber `wj_id`, nicht ueber das Buchungsdatum — bei einem
    abweichenden Wirtschaftsjahr faellt beides auseinander.

    Stornierte Buchungen bleiben enthalten, weil ihre Gegenbuchung ebenfalls
    enthalten ist — beide heben sich rechnerisch auf. Sie herauszufiltern waere
    falsch: Das Ergebnis waere dasselbe, aber die Nachvollziehbarkeit ginge
    verloren.

    Die Kontrollsumme "Soll gleich Haben" wird hier gebildet, nicht in der
    Oberflaeche. Im Browser gaebe es dafuer nur Gleitkomma — ausgerechnet die
    Zahl, die beweisen soll, dass nichts verrutscht ist, waere die einzige
    ungenaue.
    """
    zeilen = db.execute(
        text(
            """
            SELECT p.konto_nr,
                   k.bezeichnung,
                   k.art,
                   COALESCE(SUM(p.betrag) FILTER (WHERE p.soll_haben = 'S'), 0) AS soll,
                   COALESCE(SUM(p.betrag) FILTER (WHERE p.soll_haben = 'H'), 0) AS haben,
                   COUNT(*) AS anzahl
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              JOIN wirtschaftsjahr w ON w.id = b.wj_id
              LEFT JOIN konto k ON k.nummer = p.konto_nr AND k.mandant_id IS NULL
             WHERE b.mandant_id = :m
               AND (CAST(:jahr AS INTEGER) IS NULL OR w.jahr = CAST(:jahr AS INTEGER))
             GROUP BY p.konto_nr, k.bezeichnung, k.art
             ORDER BY p.konto_nr
            """
        ),
        {"m": mandant_id, "jahr": jahr},
    ).all()

    summe_soll = sum((z[3] for z in zeilen), Decimal("0.00"))
    summe_haben = sum((z[4] for z in zeilen), Decimal("0.00"))
    wege = abschlusswege(db, [z[0] for z in zeilen])
    ergebnis = [
        {
            "konto_nr": z[0],
            "bezeichnung": z[1] or "(unbekannt)",
            "art": z[2] or "NEUTRAL",
            "soll": str(z[3]),
            "haben": str(z[4]),
            "saldo": str(z[3] - z[4]),
            "anzahl": z[5],
            "abschluss": wege.get(z[0]),
            "nicht_ausgeglichen": _nicht_ausgeglichen(wege.get(z[0]), z[3] - z[4]),
        }
        for z in zeilen
    ]
    return {
        "jahr": jahr,
        "zeilen": ergebnis,
        # Die Verrechnungskonten, die zum Jahresende auf null stehen muessten
        # und es nicht tun — fuer den Hinweis oben auf der Seite.
        "nicht_ausgeglichen": [z["konto_nr"] for z in ergebnis if z["nicht_ausgeglichen"]],
        "summe_soll": str(summe_soll),
        "summe_haben": str(summe_haben),
        # Muss 0,00 sein. Ist sie es nicht, ist die doppelte Buchfuehrung
        # verletzt — dann stimmt etwas Grundsaetzliches nicht.
        "differenz": str(summe_soll - summe_haben),
    }


def kontenblatt(
    db: Session, mandant_id: UUID, konto_nr: str, jahr: int | None = None
) -> dict:
    """Ein Konto mit allen Bewegungen — die Grundlage der T-Konten-Darstellung.

    Wie die Saldenliste auf ein Wirtschaftsjahr eingegrenzt: Ein Kontenblatt
    ueber mehrere Jahre hinweg gibt es in der Buchfuehrung nicht.
    """
    kopf = db.execute(
        text(
            "SELECT bezeichnung, art, verifiziert FROM konto"
            " WHERE nummer = :n AND mandant_id IS NULL LIMIT 1"
        ),
        {"n": konto_nr},
    ).first()
    if not kopf:
        raise BuchungsFehler(f"Konto {konto_nr} gibt es nicht.")

    zeilen = db.execute(
        text(
            """
            SELECT b.beleg_nr, b.buchungsdatum, b.buchungstext, p.soll_haben,
                   p.betrag, s.storniert, s.ist_stornobuchung, b.id
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              JOIN buchung_status s ON s.id = b.id
              JOIN wirtschaftsjahr w ON w.id = b.wj_id
             WHERE b.mandant_id = :m AND p.konto_nr = :n
               AND (CAST(:jahr AS INTEGER) IS NULL OR w.jahr = CAST(:jahr AS INTEGER))
             ORDER BY b.buchungsdatum, b.beleg_nr, p.position_nr
            """
        ),
        {"m": mandant_id, "n": konto_nr, "jahr": jahr},
    ).all()

    soll = sum((z[4] for z in zeilen if z[3] == "S"), Decimal("0.00"))
    haben = sum((z[4] for z in zeilen if z[3] == "H"), Decimal("0.00"))
    abschluss = abschlusswege(db, [konto_nr]).get(konto_nr)

    return {
        "konto_nr": konto_nr,
        "bezeichnung": kopf[0],
        "art": kopf[1],
        "verifiziert": kopf[2],
        "abschluss": abschluss,
        "nicht_ausgeglichen": _nicht_ausgeglichen(abschluss, soll - haben),
        "summe_soll": str(soll),
        "summe_haben": str(haben),
        "saldo": str(soll - haben),
        # Auf welcher Seite der Saldo steht, sagt aus, ob das Konto einen
        # Bestand oder eine Schuld traegt — bei T-Konten steht er auf der
        # kleineren Seite, damit beide Seiten gleich hoch abschliessen.
        "saldo_seite": "H" if soll > haben else "S",
        "bewegungen": [
            {
                "beleg_nr": z[0],
                "datum": z[1].isoformat(),
                "text": z[2],
                "soll_haben": z[3],
                "betrag": str(z[4]),
                "storniert": z[5],
                "ist_stornobuchung": z[6],
                "buchung_id": str(z[7]),
            }
            for z in zeilen
        ],
    }

"""Bankregeln: aus einer bestätigten Zuordnung wird ein Vorschlag (BANK-REGEL-01).

**Eine Regel bucht nie.** Sie füllt die Maske vor; der Umsatz bleibt OFFEN, bis
ein Mensch bestätigt. Das ist keine Vorsicht aus Gewohnheit: Buchungen sind
unveränderbar, und wer eine Liste im Takt bestätigt, sieht den einen falschen
Vorschlag nicht (siehe `bank.vorschlag`).

**Wann eine Regel trifft:** Das Muster kommt in der Gegenpartei vor (Groß/Klein
und Mehrfach-Leerzeichen egal) und die Richtung stimmt. Eine Rückerstattung hat
die andere Richtung und trifft die Regel der Ausgabe deshalb nicht.

**Mehrere Treffer:** Das längste Muster gewinnt, es ist das genauere. Haben zwei
gleich lange Muster verschiedene Ziele, gibt es keinen Vorschlag — geraten wäre
schlimmer als nichts.

**Nur die Gegenpartei wird verglichen**, nicht der Verwendungszweck: Der
enthält Rechnungsnummern und Zeiträume und träfe mal ja, mal nein.
"""
from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


class RegelFehler(ValueError):
    pass


def normalisieren(wert: str | None) -> str:
    return " ".join((wert or "").split()).lower()


def muster_vorschlagen(gegenpartei: str | None) -> str:
    """Ein sinnvoller Anfang für das Muster, den der Nutzer ändern kann.

    Kartenzahlungen tragen oft eine wechselnde Endung hinter einem Schrägstrich
    („P.KURSPORTAL.COM/AB12C"). Die Endung wäre beim nächsten Mal eine andere, also
    wird dort abgeschnitten.
    """
    roh = normalisieren(gegenpartei)
    return roh.split("/")[0].strip()


def _kategorie(db: Session, schluessel: str, richtung: str) -> dict:
    z = db.execute(
        text(
            "SELECT schluessel, bezeichnung, konto_nr FROM kategorie"
            " WHERE schluessel = :s AND richtung = :r AND gueltig_ab <= :t"
            "   AND (gueltig_bis IS NULL OR gueltig_bis >= :t)"
        ),
        {"s": schluessel, "r": richtung, "t": date.today()},
    ).first()
    if not z:
        raise RegelFehler("Diese Kategorie gibt es für diese Richtung nicht (mehr).")
    return {"schluessel": z[0], "bezeichnung": z[1], "konto_nr": z[2]}


def anlegen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    muster: str,
    richtung: str,
    aktion: str,
    kategorie_schluessel: str | None = None,
    steuerschluessel: str | None = None,
    grund: str | None = None,
) -> dict:
    muster_n = normalisieren(muster)
    if len(muster_n) < 3:
        raise RegelFehler("Das Muster ist zu kurz — mindestens drei Zeichen.")
    if richtung not in ("AUSGABE", "EINNAHME"):
        raise RegelFehler("Richtung muss AUSGABE oder EINNAHME sein.")

    if aktion == "KATEGORIE":
        if not kategorie_schluessel:
            raise RegelFehler("Für diese Regel fehlt die Kategorie.")
        _kategorie(db, kategorie_schluessel, richtung)
        if richtung == "EINNAHME":
            steuerschluessel = None
        grund = None
    elif aktion == "ABLEGEN":
        if len((grund or "").strip()) < 3:
            raise RegelFehler("Bitte einen Grund angeben, zum Beispiel „privat“.")
        kategorie_schluessel = None
        steuerschluessel = None
        grund = grund.strip()[:500]
    else:
        raise RegelFehler("Aktion muss KATEGORIE oder ABLEGEN sein.")

    # Gibt es dieses Muster schon, wird die alte Regel deaktiviert und die neue
    # angelegt — die Änderung bleibt nachvollziehbar.
    alt = db.execute(
        text(
            "UPDATE bank_regel SET aktiv = FALSE, deaktiviert_am = now()"
            " WHERE mandant_id = :m AND aktiv AND richtung = :r"
            "   AND lower(btrim(muster)) = :p RETURNING id"
        ),
        {"m": mandant_id, "r": richtung, "p": muster_n},
    ).first()

    neu = db.execute(
        text(
            "INSERT INTO bank_regel (mandant_id, muster, richtung, aktion,"
            " kategorie_schluessel, steuerschluessel, grund, created_by)"
            " VALUES (:m, :p, :r, :a, :k, :s, :g, :b) RETURNING id"
        ),
        {
            "m": mandant_id, "p": muster_n, "r": richtung, "a": aktion,
            "k": kategorie_schluessel, "s": steuerschluessel or None,
            "g": grund, "b": benutzer_id,
        },
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ, objekt_id)"
            " VALUES (:m, :u, 'BANK_REGEL_ANGELEGT', 'BANK_REGEL', :o)"
        ),
        {"m": mandant_id, "u": benutzer_id, "o": neu},
    )
    return {"id": str(neu), "ersetzt": bool(alt)}


def deaktivieren(
    db: Session, *, mandant_id: UUID, benutzer_id: UUID, regel_id: UUID
) -> None:
    getroffen = db.execute(
        text(
            "UPDATE bank_regel SET aktiv = FALSE, deaktiviert_am = now()"
            " WHERE id = :i AND mandant_id = :m AND aktiv"
        ),
        {"i": regel_id, "m": mandant_id},
    ).rowcount
    if not getroffen:
        raise RegelFehler("Diese Regel gibt es nicht oder sie ist schon aus.")
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ, objekt_id)"
            " VALUES (:m, :u, 'BANK_REGEL_DEAKTIVIERT', 'BANK_REGEL', :o)"
        ),
        {"m": mandant_id, "u": benutzer_id, "o": regel_id},
    )


def liste(db: Session, mandant_id: UUID) -> list[dict]:
    zeilen = db.execute(
        text(
            "SELECT r.id, r.muster, r.richtung, r.aktion, r.kategorie_schluessel,"
            "       r.steuerschluessel, r.grund, k.bezeichnung"
            "  FROM bank_regel r"
            "  LEFT JOIN kategorie k ON k.schluessel = r.kategorie_schluessel"
            " WHERE r.mandant_id = :m AND r.aktiv"
            " ORDER BY r.richtung, r.muster"
        ),
        {"m": mandant_id},
    ).all()
    return [
        {
            "id": str(z[0]), "muster": z[1], "richtung": z[2], "aktion": z[3],
            "kategorie_schluessel": z[4], "steuerschluessel": z[5], "grund": z[6],
            "kategorie_bezeichnung": z[7],
        }
        for z in zeilen
    ]


def treffer(regeln: list[dict], umsatz: dict) -> dict | None:
    """Die Regel, die zu diesem Umsatz passt — oder keine."""
    gegenpartei = normalisieren(umsatz.get("gegenpartei"))
    if not gegenpartei:
        return None
    passend = [
        r for r in regeln
        if r["richtung"] == umsatz["richtung"] and r["muster"] in gegenpartei
    ]
    if not passend:
        return None
    laengste = max(len(r["muster"]) for r in passend)
    beste = [r for r in passend if len(r["muster"]) == laengste]
    ziele = {
        (r["aktion"], r["kategorie_schluessel"], r["steuerschluessel"], r["grund"])
        for r in beste
    }
    if len(ziele) > 1:
        return None  # zwei gleich genaue Regeln widersprechen sich
    return beste[0]


def vorschlaege(
    db: Session, mandant_id: UUID, umsaetze: list[dict]
) -> list[dict | None]:
    """Je Umsatz die passende Regel (oder None), mit einer einzigen Abfrage."""
    regeln = liste(db, mandant_id)
    return [treffer(regeln, u) for u in umsaetze]

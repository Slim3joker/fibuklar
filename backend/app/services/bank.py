"""Bankumsätze einlesen, führen und zu Buchungen machen (B1, B3, B5).

Der Umsatz ist ein **Vorschlag**, kein Geschäftsvorfall. Er wird erst zur
Buchung, wenn ein Mensch bestätigt hat — Buchungen sind unveränderbar, und ein
automatisch erzeugter Fehler wäre nur noch per Storno korrigierbar.

Gebucht wird über denselben Weg wie überall sonst (`buchen.buchen_zeilen`).
Dieser Dienst vermerkt danach nur, dass der Umsatz erledigt ist — genau wie
`erech_verarbeitung.als_gebucht_vermerken` es für E-Rechnungen tut.

**Der Dublettenabgleich ist der heikle Teil.** Zwei Exporte überschneiden sich
fast immer. Ein Vergleich über „gibt es diese Zeile schon?“ wäre falsch: Zwei
Zahlungen über 4,50 € am selben Tag an denselben Empfänger sind ein zulässiger
Vorgang, keine Dublette — zweimal Kaffee. Verglichen wird deshalb nicht
zeilenweise, sondern als Menge: Liegt ein Vergleichswert schon zweimal vor und
steht dreimal in der Datei, kommt genau einer dazu.
"""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import bank_csv


class BankFehler(ValueError):
    pass


def _vergleichswert(z: bank_csv.Zeile) -> str:
    """Was zwei Zeilen als denselben Vorgang ausweist.

    Bewusst ohne Währung und ohne Sachkonto: Beide stehen am Datensatz und
    werden getrennt verglichen. Der Verwendungszweck geht normalisiert ein —
    manche Exporte fügen Leerzeichen ein, wo vorher keine waren.
    """
    teile = [
        z.buchungstag.isoformat(),
        f"{z.betrag:.2f}",
        " ".join((z.verwendungszweck or "").split()).lower(),
        " ".join((z.gegenpartei or "").split()).lower(),
    ]
    return hashlib.sha256("|".join(teile).encode("utf-8")).hexdigest()


def analysieren(inhalt: bytes) -> dict:
    """Was in der Datei steht — ohne zu speichern.

    Vor dem Import muss sichtbar sein, wie die Spalten verstanden wurden. Die
    Zuordnung entscheidet, ob ein Betrag Einnahme oder Ausgabe ist.
    """
    try:
        a = bank_csv.analysieren(inhalt)
    except bank_csv.BankCSVFehler as fehler:
        raise BankFehler(str(fehler)) from fehler
    return {
        "kodierung": a.kodierung,
        "trennzeichen": a.trennzeichen,
        "spalten": a.spalten,
        "zuordnung": a.zuordnung,
        "zeilen_gesamt": a.zeilen_gesamt,
        "beispiele": a.beispiele,
        "fehler": a.fehler,
        "pflichtfelder": list(bank_csv.PFLICHTFELDER),
        "hinweis": (
            "Die Spaltenzuordnung ist ein Vorschlag aus den Überschriften der "
            "Datei, kein hinterlegtes Bankformat. Bitte prüfen, bevor importiert "
            "wird — sie entscheidet, ob ein Betrag als Einnahme oder als Ausgabe "
            "gilt."
        ),
    }


def importieren(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID,
    inhalt: bytes,
    dateiname: str,
    zuordnung: dict[str, str | None],
    sachkonto_nr: str = "1200",
) -> dict:
    """Liest die Datei in die Staging-Tabelle."""
    datei_hash = hashlib.sha256(inhalt).hexdigest()

    schon_da = db.execute(
        text(
            "SELECT dateiname, importiert_am FROM bank_import"
            " WHERE mandant_id = :m AND datei_hash = :h"
        ),
        {"m": mandant_id, "h": datei_hash},
    ).first()
    if schon_da:
        raise BankFehler(
            f"Diese Datei wurde bereits eingelesen ({schon_da[0]}, "
            f"{schon_da[1]:%d.%m.%Y}). Dieselbe Datei ein zweites Mal ist fast "
            "immer ein Versehen — bei einem überlappenden Zeitraum genügt der "
            "neue Export, doppelte Umsätze erkennt der Abgleich von selbst."
        )

    konto = db.execute(
        text(
            "SELECT bezeichnung FROM konto WHERE nummer = :n AND mandant_id IS NULL"
        ),
        {"n": sachkonto_nr},
    ).scalar()
    if not konto:
        raise BankFehler(f"Konto {sachkonto_nr} gibt es im SKR03 nicht.")

    try:
        zeilen, lesefehler, kodierung, trenner = bank_csv.alle_zeilen(inhalt, zuordnung)
    except bank_csv.BankCSVFehler as fehler:
        raise BankFehler(str(fehler)) from fehler

    if not zeilen and not lesefehler:
        raise BankFehler("Die Datei enthält keine Umsätze.")

    # Dublettenabgleich als Mengenvergleich, nicht zeilenweise.
    haeufigkeit: dict[str, int] = {}
    for z in zeilen:
        w = _vergleichswert(z)
        haeufigkeit[w] = haeufigkeit.get(w, 0) + 1

    vorhanden: dict[str, int] = {}
    if haeufigkeit:
        for w, anzahl in db.execute(
            text(
                "SELECT vergleichswert, count(*) FROM bank_umsatz"
                " WHERE mandant_id = :m AND sachkonto_nr = :k"
                "   AND vergleichswert = ANY(:werte)"
                " GROUP BY vergleichswert"
            ),
            {"m": mandant_id, "k": sachkonto_nr, "werte": list(haeufigkeit)},
        ).all():
            vorhanden[w] = anzahl

    import_id = db.execute(
        text(
            "INSERT INTO bank_import (mandant_id, dateiname, datei_hash,"
            " sachkonto_nr, spaltenzuordnung, trennzeichen, kodierung,"
            " zeilen_gelesen, importiert_von)"
            " VALUES (:m, :d, :h, :k, CAST(:z AS jsonb), :t, :e, :n, :u)"
            " RETURNING id"
        ),
        {
            "m": mandant_id,
            "d": dateiname[:200],
            "h": datei_hash,
            "k": sachkonto_nr,
            "z": _als_json(zuordnung),
            "t": trenner,
            "e": kodierung,
            "n": len(zeilen),
            "u": benutzer_id,
        },
    ).scalar_one()

    neu = 0
    dubletten = 0
    uebrig = {w: haeufigkeit[w] - vorhanden.get(w, 0) for w in haeufigkeit}
    for z in zeilen:
        w = _vergleichswert(z)
        if uebrig.get(w, 0) <= 0:
            dubletten += 1
            continue
        uebrig[w] -= 1
        db.execute(
            text(
                "INSERT INTO bank_umsatz (mandant_id, import_id, sachkonto_nr,"
                " buchungstag, betrag, waehrung, verwendungszweck, gegenpartei,"
                " vergleichswert)"
                " VALUES (:m, :i, :k, :tag, :b, :w, :vz, :gp, :cmp)"
            ),
            {
                "m": mandant_id,
                "i": import_id,
                "k": sachkonto_nr,
                "tag": z.buchungstag,
                "b": z.betrag,
                "w": z.waehrung,
                "vz": (z.verwendungszweck or None),
                "gp": (z.gegenpartei or None),
                "cmp": w,
            },
        )
        neu += 1

    db.execute(
        text(
            "UPDATE bank_import SET zeilen_neu = :n, zeilen_dublette = :d,"
            " zeilen_fehler = :f WHERE id = :i"
        ),
        {"n": neu, "d": dubletten, "f": len(lesefehler), "i": import_id},
    )
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ, objekt_id)"
            " VALUES (:m, :u, 'BANK_IMPORT', 'BANK_IMPORT', :o)"
        ),
        {"m": mandant_id, "u": benutzer_id, "o": import_id},
    )

    return {
        "import_id": str(import_id),
        "sachkonto_nr": sachkonto_nr,
        "sachkonto_bezeichnung": konto,
        "gelesen": len(zeilen),
        "neu": neu,
        "dubletten": dubletten,
        "fehler": lesefehler,
    }


def _als_json(zuordnung: dict[str, str | None]) -> str:
    import json

    return json.dumps(zuordnung, ensure_ascii=False)


def offene(db: Session, mandant_id: UUID, grenze: int = 200) -> list[dict]:
    """Umsätze, die noch auf einen Menschen warten — älteste zuerst.

    Älteste zuerst, weil die Einnahmen-Überschuss-Rechnung nach Zahlung
    zuordnet (§ 11 EStG): Wer der Reihe nach arbeitet, hält die Perioden
    zusammen.
    """
    zeilen = db.execute(
        text(
            """
            SELECT u.id, u.buchungstag, u.betrag, u.waehrung, u.verwendungszweck,
                   u.gegenpartei, u.sachkonto_nr, k.bezeichnung
              FROM bank_umsatz u
              LEFT JOIN konto k
                     ON k.nummer = u.sachkonto_nr AND k.mandant_id IS NULL
             WHERE u.mandant_id = :m AND u.status = 'OFFEN'
             ORDER BY u.buchungstag, u.created_at
             LIMIT :grenze
            """
        ),
        {"m": mandant_id, "grenze": grenze},
    ).all()
    return [
        {
            "id": str(z[0]),
            "buchungstag": z[1].isoformat(),
            "betrag": str(z[2]),
            # Die Richtung ausdrücklich benennen statt sie am Vorzeichen
            # ablesen zu lassen — in einer Liste übersieht man ein Minus.
            "richtung": "AUSGABE" if z[2] < 0 else "EINNAHME",
            "waehrung": z[3],
            "verwendungszweck": z[4],
            "gegenpartei": z[5],
            "sachkonto_nr": z[6],
            "sachkonto_bezeichnung": z[7],
        }
        for z in zeilen
    ]


def stand(db: Session, mandant_id: UUID) -> dict:
    """Wie viele Umsätze offen, gebucht, ignoriert sind."""
    zeilen = db.execute(
        text(
            "SELECT status, count(*) FROM bank_umsatz"
            " WHERE mandant_id = :m GROUP BY status"
        ),
        {"m": mandant_id},
    ).all()
    nach_status = {z[0]: z[1] for z in zeilen}
    return {
        "offen": nach_status.get("OFFEN", 0),
        "gebucht": nach_status.get("GEBUCHT", 0),
        "ignoriert": nach_status.get("IGNORIERT", 0),
    }


def umsatz(db: Session, mandant_id: UUID, umsatz_id: UUID) -> dict | None:
    z = db.execute(
        text(
            "SELECT id, buchungstag, betrag, waehrung, verwendungszweck,"
            " gegenpartei, sachkonto_nr, status FROM bank_umsatz"
            " WHERE id = :i AND mandant_id = :m"
        ),
        {"i": umsatz_id, "m": mandant_id},
    ).first()
    if not z:
        return None
    return {
        "id": str(z[0]),
        "buchungstag": z[1].isoformat(),
        "betrag": str(z[2]),
        "richtung": "AUSGABE" if z[2] < 0 else "EINNAHME",
        "waehrung": z[3],
        "verwendungszweck": z[4],
        "gegenpartei": z[5],
        "sachkonto_nr": z[6],
        "status": z[7],
    }


def als_gebucht_vermerken(
    db: Session, *, mandant_id: UUID, umsatz_id: UUID, buchung_id: UUID
) -> None:
    """Verbindet den Umsatz mit der Buchung, die aus ihm entstanden ist.

    Prüft Betrag und Datum bewusst NICHT gegen die Buchung: Ein Umsatz kann
    aus mehreren Rechnungen bestehen, und eine Zahlung kann in zwei Perioden
    fallen. Eine Prüfung hier wäre eine Annahme über die Buchhaltung des
    Nutzers, keine Kontrolle.
    """
    getroffen = db.execute(
        text(
            "UPDATE bank_umsatz SET status = 'GEBUCHT', buchung_id = :b"
            " WHERE id = :i AND mandant_id = :m AND status = 'OFFEN'"
        ),
        {"b": buchung_id, "i": umsatz_id, "m": mandant_id},
    ).rowcount
    if not getroffen:
        raise BankFehler(
            "Dieser Bankumsatz ist nicht mehr offen — er wurde bereits gebucht "
            "oder als nicht betrieblich abgelegt."
        )


def ignorieren(
    db: Session, *, mandant_id: UUID, benutzer_id: UUID, umsatz_id: UUID, grund: str
) -> dict:
    """Legt einen Umsatz weg, ohne ihn zu buchen.

    Der häufigste Fall ist die private Zahlung vom Geschäftskonto. Sie gehört
    nicht in die Gewinnermittlung (§ 12 Nr. 1 EStG) — aber sie soll auch nicht
    für immer als offener Posten stehen bleiben, sonst hört irgendwann niemand
    mehr auf die Liste.

    Der Grund ist Pflicht: „ignoriert, weil“ ist genau das, was eine Prüferin
    fragen würde.
    """
    if len(grund.strip()) < 3:
        raise BankFehler(
            "Bitte einen Grund angeben — zum Beispiel „privat“ oder "
            "„Umbuchung zwischen eigenen Konten“."
        )
    getroffen = db.execute(
        text(
            "UPDATE bank_umsatz SET status = 'IGNORIERT', ignoriert_grund = :g"
            " WHERE id = :i AND mandant_id = :m AND status = 'OFFEN'"
        ),
        {"g": grund.strip()[:500], "i": umsatz_id, "m": mandant_id},
    ).rowcount
    if not getroffen:
        raise BankFehler("Dieser Bankumsatz ist nicht mehr offen.")

    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ, objekt_id)"
            " VALUES (:m, :u, 'BANK_UMSATZ_IGNORIERT', 'BANK_UMSATZ', :o)"
        ),
        {"m": mandant_id, "u": benutzer_id, "o": umsatz_id},
    )
    return {"ignoriert": True}


def importe(db: Session, mandant_id: UUID, grenze: int = 20) -> list[dict]:
    """Die letzten Einlesevorgänge — mit der verwendeten Spaltenzuordnung."""
    zeilen = db.execute(
        text(
            "SELECT id, dateiname, sachkonto_nr, zeilen_gelesen, zeilen_neu,"
            " zeilen_dublette, zeilen_fehler, importiert_am, spaltenzuordnung"
            "  FROM bank_import WHERE mandant_id = :m"
            " ORDER BY importiert_am DESC LIMIT :grenze"
        ),
        {"m": mandant_id, "grenze": grenze},
    ).all()
    return [
        {
            "id": str(z[0]),
            "dateiname": z[1],
            "sachkonto_nr": z[2],
            "gelesen": z[3],
            "neu": z[4],
            "dubletten": z[5],
            "fehler": z[6],
            "importiert_am": z[7].isoformat(),
            "spaltenzuordnung": z[8],
        }
        for z in zeilen
    ]


def vorschlag(umsatz_daten: dict) -> dict:
    """Was sich aus einem Umsatz ohne Regelwerk ableiten lässt.

    Bewusst wenig: Richtung, Betrag als positiver Wert und ein Buchungstext.
    Eine Kategorie wird **nicht** vorgeschlagen — dafür gibt es die Regel-Engine
    (B4), und die ist nicht gebaut. Ein geratenes Konto wäre hier besonders
    teuer: Der Nutzer bestätigt eine Liste im Takt und sieht den einen falschen
    Vorschlag nicht.
    """
    betrag = Decimal(umsatz_daten["betrag"])
    teile = [
        t for t in (umsatz_daten.get("gegenpartei"), umsatz_daten.get("verwendungszweck"))
        if t
    ]
    return {
        "richtung": umsatz_daten["richtung"],
        "betrag": str(abs(betrag)),
        "datum": umsatz_daten["buchungstag"],
        "buchungstext": (" — ".join(teile))[:200] or "Bankumsatz",
        "zahlungsweg_konto": umsatz_daten["sachkonto_nr"],
    }


def _heute() -> date:
    return date.today()

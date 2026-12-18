"""Private Posten der Einkommensteuer — sammeln, was nicht gebucht wird.

Im Belegeingang liegt auch Privates, das in der Einkommensteuererklärung
zählt: das Fachbuch für die Ausbildung, die Spendenquittung, die Arztrechnung.
In die Buchhaltung gehört es nicht, weil es keine Betriebsausgabe ist — aber
„Aussortieren" wäre das falsche Ende: Dann fehlt es im Januar.

Dieser Dienst ordnet einen Beleg einem **Veranlagungszeitraum** und einem
**Ziel** zu. Das Ziel ist die Stelle in der Erklärung, an der die Ausgabe
zählt. Heraus kommt eine Sammlung mit Summen je Ziel — die Zahl, die man in
ELSTER einträgt.

**Was hier bewusst NICHT geschieht:**

- Es wird nichts gekürzt und nichts geprüft. Ob eine Ausgabe abziehbar ist,
  bis zu welchem Höchstbetrag, ob ein Pauschbetrag günstiger wäre und welcher
  Teil einer außergewöhnlichen Belastung zumutbar ist, steht in der genannten
  Vorschrift. Die Sammlung zeigt die gezahlten Beträge.
- Die Summen fließen nicht von selbst in die Aufstellung zum zu versteuernden
  Einkommen. Dort stehen abziehbare Beträge, hier gezahlte — das ist nicht
  dasselbe, und ein stiller Übertrag würde es gleichsetzen. Die Seite zeigt
  die Summe an der Zeile und bietet an, sie zu übernehmen.
- Die App entscheidet nicht, wohin ein Beleg gehört. Die Erläuterungen
  beschreiben die Ziele abstrakt (SPEC § 2, StBerG); gewählt wird vom Nutzer.

Die Texte zu den Zielen sind gegen den Gesetzestext auf
gesetze-im-internet.de geprüft (abgerufen am 12.10.2026): § 9 Abs. 1 und 6,
§ 10 Abs. 1 Nr. 7, § 33 Abs. 1, § 11 Abs. 2 EStG. Sie nennen keine Beträge.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

CENT = Decimal("0.01")
GROESSTER_BETRAG = Decimal("9999999999999.99")


class PostenFehler(ValueError):
    """Eine Zuordnung, die sich nicht anlegen oder zurücknehmen lässt."""


@dataclass(frozen=True)
class Ziel:
    """Eine Stelle der Einkommensteuererklärung, an der private Ausgaben zählen."""

    schluessel: str
    bezeichnung: str
    # Zeile der Aufstellung (`einkommensteuer.SCHEMA` bzw. Einkunftsart), bei
    # der die Summe angezeigt wird.
    zeile: str
    fundstelle: str
    erlaeuterung: str
    # Werbungskosten mindern Einnahmen einer Einkunftsart; die übrigen Ziele
    # sind eigene Abzugszeilen, in die sich die Summe übernehmen lässt.
    werbungskosten: bool = False


ZIELE: tuple[Ziel, ...] = (
    Ziel(
        "WERBUNGSKOSTEN_NICHTSELBSTAENDIG",
        "Werbungskosten zum Arbeitslohn",
        "NICHTSELBSTAENDIG",
        "§ 9 EStG",
        "Aufwendungen, um den Arbeitslohn zu erwerben, zu sichern und zu "
        "erhalten — zum Beispiel Fachliteratur, Arbeitsmittel, Fortbildung. "
        "Aufwendungen für eine Berufsausbildung oder ein Studium gehören nur "
        "hierher, wenn zuvor schon eine Erstausbildung abgeschlossen wurde oder "
        "die Ausbildung im Rahmen eines Dienstverhältnisses stattfindet "
        "(§ 9 Abs. 6 EStG). Abgezogen werden sie bei den Einkünften aus "
        "nichtselbständiger Arbeit.",
        werbungskosten=True,
    ),
    Ziel(
        "WERBUNGSKOSTEN_VERMIETUNG",
        "Werbungskosten bei Vermietung und Verpachtung",
        "VERMIETUNG",
        "§ 9 EStG",
        "Aufwendungen für ein vermietetes Objekt — zum Beispiel Reparaturen "
        "oder Schuldzinsen. Abgezogen werden sie bei den Einkünften aus "
        "Vermietung und Verpachtung.",
        werbungskosten=True,
    ),
    Ziel(
        "WERBUNGSKOSTEN_SONSTIGE",
        "Werbungskosten bei sonstigen Einkünften",
        "SONSTIGE",
        "§ 9 EStG",
        "Aufwendungen, die mit sonstigen Einkünften (§ 22 EStG) zusammenhängen. "
        "Werbungskosten werden bei der Einkunftsart abgezogen, bei der sie "
        "entstanden sind (§ 9 Abs. 1 Satz 2 EStG).",
        werbungskosten=True,
    ),
    Ziel(
        "SONDERAUSGABEN",
        "Sonderausgaben",
        "SONDERAUSGABEN",
        "§§ 10, 10a, 10b, 10c EStG",
        "Private Ausgaben, die das Gesetz zum Abzug zulässt — zum Beispiel "
        "Spenden, Kirchensteuer, Versicherungsbeiträge. Aufwendungen für die "
        "eigene Berufsausbildung gehören hierher (§ 10 Abs. 1 Nr. 7 EStG), "
        "wenn sie keine Werbungskosten sind. Für viele gelten Höchstbeträge.",
    ),
    Ziel(
        "AUSSERGEWOEHNLICHE_BELASTUNGEN",
        "Außergewöhnliche Belastungen",
        "AUSSERGEWOEHNLICHE_BELASTUNGEN",
        "§§ 33 bis 33b EStG",
        "Zwangsläufige Aufwendungen, die über das Übliche hinausgehen — zum "
        "Beispiel Krankheitskosten. Abgezogen wird nur der Teil, der die "
        "zumutbare Belastung übersteigt (§ 33 Abs. 1 EStG).",
    ),
)

_ZIEL = {z.schluessel: z for z in ZIELE}


def ziele() -> list[dict]:
    """Die wählbaren Ziele — für die Maske."""
    return [
        {
            "schluessel": z.schluessel,
            "bezeichnung": z.bezeichnung,
            "zeile": z.zeile,
            "fundstelle": z.fundstelle,
            "erlaeuterung": z.erlaeuterung,
            "werbungskosten": z.werbungskosten,
        }
        for z in ZIELE
    ]


def _audit(db: Session, mandant_id: UUID, benutzer_id: UUID | None, aktion: str,
           posten_id: UUID, payload: dict) -> None:
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, :a, 'EST_POSTEN', :o, CAST(:p AS JSONB))"
        ),
        {
            "m": mandant_id,
            "u": benutzer_id,
            "a": aktion,
            "o": posten_id,
            "p": json.dumps(payload, ensure_ascii=False),
        },
    )


def _aus_aussortiert_holen(
    db: Session, mandant_id: UUID, beleg_id: UUID, benutzer_id: UUID | None
) -> None:
    """Ein aussortierter Beleg, der zugeordnet wird, gehört nicht mehr nach
    „Aussortiert“. Typisch: das Rezept, das vor den Nachweisen keinen anderen
    Platz hatte. Geholt wird über denselben Weg wie „Zurück in den Eingang“,
    mit Protokolleintrag."""
    if db.execute(
        text("SELECT 1 FROM beleg_verworfen WHERE beleg_id = :b"), {"b": beleg_id}
    ).first():
        from app.services import belege as beleg_dienst

        beleg_dienst.verwerfen_zuruecknehmen(
            db, mandant_id=mandant_id, beleg_id=beleg_id, benutzer_id=benutzer_id
        )


def zuordnen(
    db: Session,
    *,
    mandant_id: UUID,
    jahr: int,
    ziel: str,
    bezeichnung: str,
    betrag: Decimal,
    beleg_id: UUID | None = None,
    benutzer_id: UUID | None = None,
) -> dict:
    """Legt einen Posten an — mit Beleg nimmt er ihn damit aus dem Eingang."""
    if ziel not in _ZIEL:
        raise PostenFehler("Dieses Ziel gibt es in der Einkommensteuer-Sammlung nicht.")
    if not 2000 <= jahr <= 2100:
        raise PostenFehler("Bitte das Jahr angeben, in dem gezahlt wurde.")
    bezeichnung = (bezeichnung or "").strip()
    if not bezeichnung:
        raise PostenFehler(
            "Bitte kurz angeben, was das ist — im Januar erkennt man den Posten "
            "sonst nicht wieder."
        )
    if not betrag.is_finite() or betrag <= 0 or betrag > GROESSTER_BETRAG:
        raise PostenFehler("Der Betrag muss größer als null sein.")
    if betrag != betrag.quantize(CENT):
        raise PostenFehler("Beträge haben höchstens zwei Nachkommastellen.")

    if beleg_id is not None:
        zeile = db.execute(
            text(
                # Gezaehlt wird nur, was noch gilt: Nach einem Storno steht der
                # Beleg nicht mehr im Gewinn und darf privat zugeordnet werden
                # (STORNO-BELEG-01).
                "SELECT (SELECT count(*) FROM buchung bu WHERE bu.beleg_id = b.id"
                "          AND NOT EXISTS (SELECT 1 FROM buchung s"
                "                           WHERE s.stornobuchung_von_id = bu.id))"
                "  FROM beleg b WHERE b.id = :b AND b.mandant_id = :m"
            ),
            {"b": beleg_id, "m": mandant_id},
        ).first()
        if zeile is None:
            raise PostenFehler("Diesen Beleg gibt es nicht.")
        # Entweder betrieblich oder privat. Ein gebuchter Beleg steht schon als
        # Betriebsausgabe im Gewinn; als Werbungskosten zählte er doppelt.
        if zeile[0] > 0:
            raise PostenFehler(
                "Dieser Beleg ist bereits gebucht und steht damit in der "
                "Buchhaltung. Privat zuordnen lässt er sich nur, solange er "
                "nicht gebucht ist."
            )
        if _ist_nachweis(db, beleg_id):
            raise PostenFehler(
                "Dieser Beleg ist schon als Nachweis zugeordnet. Erst die "
                "Zuordnung als Nachweis zurücknehmen."
            )

    posten_id = db.execute(
        text(
            "INSERT INTO est_posten (mandant_id, veranlagungszeitraum, ziel,"
            " bezeichnung, betrag, beleg_id, erfasst_von)"
            " VALUES (:m, :j, :z, :t, :b, :beleg, :u) RETURNING id"
        ),
        {
            "m": mandant_id,
            "j": jahr,
            "z": ziel,
            "t": bezeichnung[:300],
            "b": betrag,
            "beleg": beleg_id,
            "u": benutzer_id,
        },
    ).scalar_one()
    _audit(
        db, mandant_id, benutzer_id, "EST_POSTEN_ZUGEORDNET", posten_id,
        {"jahr": jahr, "ziel": ziel, "betrag": str(betrag),
         "beleg_id": str(beleg_id) if beleg_id else None},
    )
    if beleg_id is not None:
        _aus_aussortiert_holen(db, mandant_id, beleg_id, benutzer_id)
    return {"id": str(posten_id), "ziel": ziel, "jahr": jahr, "betrag": str(betrag)}


def zuruecknehmen(
    db: Session, *, mandant_id: UUID, posten_id: UUID, benutzer_id: UUID | None = None
) -> None:
    """Nimmt eine Zuordnung zurück. Ein Beleg steht danach wieder im Eingang."""
    geaendert = db.execute(
        text(
            "UPDATE est_posten SET zurueckgenommen_am = now(), zurueckgenommen_von = :u"
            " WHERE id = :p AND mandant_id = :m AND zurueckgenommen_am IS NULL"
        ),
        {"p": posten_id, "m": mandant_id, "u": benutzer_id},
    ).rowcount
    if not geaendert:
        raise PostenFehler("Diese Zuordnung gibt es nicht oder sie ist schon zurückgenommen.")
    _audit(db, mandant_id, benutzer_id, "EST_POSTEN_ZURUECKGENOMMEN", posten_id, {})


def liste(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Die geltenden Posten eines Jahres, in der Reihenfolge der Ziele —
    jeder mit den Nachweisen, die an ihm hängen."""
    zeilen = db.execute(
        text(
            "SELECT p.id, p.ziel, p.bezeichnung, p.betrag, p.beleg_id, p.erfasst_am"
            "  FROM est_posten p"
            " WHERE p.mandant_id = :m AND p.veranlagungszeitraum = :j"
            "   AND p.zurueckgenommen_am IS NULL"
            " ORDER BY p.erfasst_am, p.id"
        ),
        {"m": mandant_id, "j": jahr},
    ).all()
    rang = {z.schluessel: i for i, z in enumerate(ZIELE)}
    posten = [
        {
            "id": str(z.id),
            "ziel": z.ziel,
            "ziel_bezeichnung": _ZIEL[z.ziel].bezeichnung if z.ziel in _ZIEL else z.ziel,
            "bezeichnung": z.bezeichnung,
            "betrag": str(z.betrag),
            "beleg_id": str(z.beleg_id) if z.beleg_id else None,
            "erfasst_am": z.erfasst_am.isoformat(),
            "nachweise": [],
        }
        for z in zeilen
    ]
    je_posten = {p["id"]: p for p in posten}
    for n in _nachweise(db, mandant_id, jahr):
        if n["posten_id"] in je_posten:
            je_posten[n["posten_id"]]["nachweise"].append(n)
    posten.sort(key=lambda p: rang.get(p["ziel"], len(rang)))
    return posten


# ---------------------------------------------------------------------------
# Nachweise — Belege ohne Betrag (Migration 0039)
# ---------------------------------------------------------------------------
# Für Krankheitskosten verlangt § 64 Abs. 1 EStDV einen Nachweis, bei Arznei-,
# Heil- und Hilfsmitteln die Verordnung eines Arztes oder Heilpraktikers. Ein
# Rezept hat keinen Betrag; als Posten ließe es sich nicht anlegen. Ein
# Nachweis hängt deshalb an einem Posten (das Rezept an der Apothekenquittung)
# oder steht für sich im Jahr, bis die Quittung da ist.


def _ist_nachweis(db: Session, beleg_id: UUID) -> bool:
    return bool(
        db.execute(
            text(
                "SELECT 1 FROM est_nachweis WHERE beleg_id = :b"
                " AND zurueckgenommen_am IS NULL LIMIT 1"
            ),
            {"b": beleg_id},
        ).first()
    )


def _nachweise(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Alle geltenden Nachweise eines Jahres. Hängt einer an einem inzwischen
    zurückgenommenen Posten, gilt er als Nachweis ohne Posten — er ist nicht
    verloren, nur nicht mehr zugeordnet."""
    zeilen = db.execute(
        text(
            "SELECT n.id, n.ziel, n.bezeichnung, n.beleg_id, n.erfasst_am,"
            "       CASE WHEN p.zurueckgenommen_am IS NULL THEN n.posten_id END"
            "         AS posten_id"
            "  FROM est_nachweis n"
            "  LEFT JOIN est_posten p ON p.id = n.posten_id"
            " WHERE n.mandant_id = :m AND n.veranlagungszeitraum = :j"
            "   AND n.zurueckgenommen_am IS NULL"
            " ORDER BY n.erfasst_am, n.id"
        ),
        {"m": mandant_id, "j": jahr},
    ).all()
    return [
        {
            "id": str(z.id),
            "ziel": z.ziel,
            "ziel_bezeichnung": _ZIEL[z.ziel].bezeichnung if z.ziel in _ZIEL else z.ziel,
            "bezeichnung": z.bezeichnung,
            "beleg_id": str(z.beleg_id),
            "posten_id": str(z.posten_id) if z.posten_id else None,
            "erfasst_am": z.erfasst_am.isoformat(),
        }
        for z in zeilen
    ]


def nachweise_ohne_posten(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Nachweise, die (noch) an keiner Ausgabe hängen."""
    rang = {z.schluessel: i for i, z in enumerate(ZIELE)}
    ohne = [n for n in _nachweise(db, mandant_id, jahr) if n["posten_id"] is None]
    ohne.sort(key=lambda n: rang.get(n["ziel"], len(rang)))
    return ohne


def nachweis_anlegen(
    db: Session,
    *,
    mandant_id: UUID,
    jahr: int,
    ziel: str,
    bezeichnung: str,
    beleg_id: UUID,
    posten_id: UUID | None = None,
    benutzer_id: UUID | None = None,
) -> dict:
    """Legt einen Beleg als Nachweis ab — ohne Betrag, wahlweise an einem Posten."""
    if ziel not in _ZIEL:
        raise PostenFehler("Dieses Ziel gibt es in der Einkommensteuer-Sammlung nicht.")
    if not 2000 <= jahr <= 2100:
        raise PostenFehler("Bitte das Jahr angeben, zu dem der Nachweis gehört.")
    bezeichnung = (bezeichnung or "").strip()
    if not bezeichnung:
        raise PostenFehler(
            "Bitte kurz angeben, was das ist — zum Beispiel „Rezept Physiotherapie“."
        )

    zeile = db.execute(
        text(
            # Wie in `zuordnen`: nur Buchungen ohne Storno (STORNO-BELEG-01).
            "SELECT (SELECT count(*) FROM buchung bu WHERE bu.beleg_id = b.id"
            "          AND NOT EXISTS (SELECT 1 FROM buchung s"
            "                           WHERE s.stornobuchung_von_id = bu.id)),"
            "       EXISTS (SELECT 1 FROM est_posten p WHERE p.beleg_id = b.id"
            "                 AND p.zurueckgenommen_am IS NULL)"
            "  FROM beleg b WHERE b.id = :b AND b.mandant_id = :m"
        ),
        {"b": beleg_id, "m": mandant_id},
    ).first()
    if zeile is None:
        raise PostenFehler("Diesen Beleg gibt es nicht.")
    if zeile[0] > 0:
        raise PostenFehler(
            "Dieser Beleg ist bereits gebucht und steht damit in der Buchhaltung."
        )
    if zeile[1]:
        raise PostenFehler(
            "Dieser Beleg ist schon als Ausgabe zugeordnet. Ein Nachweis ist ein "
            "eigener Beleg — etwa das Rezept zur Apothekenquittung."
        )
    if _ist_nachweis(db, beleg_id):
        raise PostenFehler("Dieser Beleg ist schon als Nachweis zugeordnet.")

    if posten_id is not None:
        p = db.execute(
            text(
                "SELECT veranlagungszeitraum, ziel, beleg_id FROM est_posten"
                " WHERE id = :p AND mandant_id = :m AND zurueckgenommen_am IS NULL"
            ),
            {"p": posten_id, "m": mandant_id},
        ).first()
        if p is None:
            raise PostenFehler("Diese Ausgabe gibt es nicht oder sie ist zurückgenommen.")
        if p.veranlagungszeitraum != jahr or p.ziel != ziel:
            raise PostenFehler(
                "Die Ausgabe gehört zu einem anderen Jahr oder einer anderen Art. "
                "Ein Nachweis hängt an einer Ausgabe desselben Jahres und derselben Art."
            )

    nachweis_id = db.execute(
        text(
            "INSERT INTO est_nachweis (mandant_id, veranlagungszeitraum, ziel,"
            " bezeichnung, beleg_id, posten_id, erfasst_von)"
            " VALUES (:m, :j, :z, :t, :b, :p, :u) RETURNING id"
        ),
        {
            "m": mandant_id,
            "j": jahr,
            "z": ziel,
            "t": bezeichnung[:300],
            "b": beleg_id,
            "p": posten_id,
            "u": benutzer_id,
        },
    ).scalar_one()
    _audit(
        db, mandant_id, benutzer_id, "EST_NACHWEIS_ANGELEGT", nachweis_id,
        {"jahr": jahr, "ziel": ziel, "beleg_id": str(beleg_id),
         "posten_id": str(posten_id) if posten_id else None},
    )
    _aus_aussortiert_holen(db, mandant_id, beleg_id, benutzer_id)
    return {"id": str(nachweis_id), "ziel": ziel, "jahr": jahr}


def nachweis_zuruecknehmen(
    db: Session, *, mandant_id: UUID, nachweis_id: UUID, benutzer_id: UUID | None = None
) -> None:
    """Nimmt einen Nachweis zurück. Der Beleg steht danach wieder im Eingang."""
    geaendert = db.execute(
        text(
            "UPDATE est_nachweis SET zurueckgenommen_am = now(), zurueckgenommen_von = :u"
            " WHERE id = :n AND mandant_id = :m AND zurueckgenommen_am IS NULL"
        ),
        {"n": nachweis_id, "m": mandant_id, "u": benutzer_id},
    ).rowcount
    if not geaendert:
        raise PostenFehler("Diesen Nachweis gibt es nicht oder er ist schon zurückgenommen.")
    _audit(db, mandant_id, benutzer_id, "EST_NACHWEIS_ZURUECKGENOMMEN", nachweis_id, {})


def summen(db: Session, mandant_id: UUID, jahr: int) -> list[dict]:
    """Summe und Anzahl je Ziel — auch für Ziele ohne Posten (null).

    Alle Ziele stehen in der Antwort, damit die Maske nicht zwischen „nichts
    gesammelt" und „Ziel unbekannt" unterscheiden muss.
    """
    gefunden = {
        z.ziel: (z.summe, z.anzahl)
        for z in db.execute(
            text(
                "SELECT ziel, sum(betrag) AS summe, count(*) AS anzahl"
                "  FROM est_posten"
                " WHERE mandant_id = :m AND veranlagungszeitraum = :j"
                "   AND zurueckgenommen_am IS NULL"
                " GROUP BY ziel"
            ),
            {"m": mandant_id, "j": jahr},
        ).all()
    }
    return [
        {
            "ziel": z.schluessel,
            "bezeichnung": z.bezeichnung,
            "zeile": z.zeile,
            "fundstelle": z.fundstelle,
            "werbungskosten": z.werbungskosten,
            "summe": str(gefunden.get(z.schluessel, (Decimal("0.00"), 0))[0]),
            "anzahl": gefunden.get(z.schluessel, (Decimal("0.00"), 0))[1],
        }
        for z in ZIELE
    ]

"""Die Startseite: Zahlen und offene Punkte auf einen Blick.

Ein Dashboard, das nur Zahlen zeigt, ist Dekoration. Nützlich wird es erst
durch die zweite Hälfte: was jetzt zu tun ist. Deshalb liefert dieser Dienst
neben den Kennzahlen eine Liste offener Punkte — jede mit einem Ziel, auf das
man klicken kann.

Alle Zahlen kommen aus den bestehenden Diensten. Hier wird nichts neu
gerechnet, sonst gäbe es zwei Wahrheiten: die auf der Startseite und die in
der Auswertung.
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import anlage as anl
from app.services import auswertung as bwa_dienst
from app.services import bank as bank_dienst

CENT = Decimal("0.01")

# Kaufmaennisch wie im Rest des Projekts, siehe auswertung.RUNDUNG.
RUNDUNG = ROUND_HALF_UP


def _kennzahl(zeilen, schluessel: str, feld: str = "periode") -> Decimal:
    for z in zeilen:
        if z.schluessel == schluessel:
            return getattr(z, feld)
    return Decimal("0.00")


def uebersicht(db: Session, *, mandant_id: UUID, heute: date | None = None) -> dict:
    heute = heute or date.today()
    jahr, monat = heute.year, heute.month

    daten: dict = {
        "stand": heute.isoformat(),
        "zeitraum": {"jahr": jahr, "monat": monat},
        "kennzahlen": {},
        "zu_tun": [],
        "letzte_buchungen": [],
        "verlauf": [],
        "bereiche": {},
        "hinweise": [],
    }

    # --- Ergebnis und Umsatz --------------------------------------------
    # Fehlt das Wirtschaftsjahr, ist das kein Fehler, sondern der Zustand
    # eines frisch angelegten Mandanten. Die Startseite sagt dann, was fehlt,
    # statt eine Fehlermeldung zu zeigen.
    try:
        a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=jahr, monat=monat)
        daten["kennzahlen"]["umsatz_monat"] = str(_kennzahl(a.zeilen, "UMSATZ"))
        daten["kennzahlen"]["umsatz_jahr"] = str(
            _kennzahl(a.zeilen, "UMSATZ", "kumuliert")
        )
        daten["kennzahlen"]["ergebnis_monat"] = str(
            _kennzahl(a.zeilen, "BETRIEBSERGEBNIS")
        )
        daten["kennzahlen"]["ergebnis_jahr"] = str(
            _kennzahl(a.zeilen, "BETRIEBSERGEBNIS", "kumuliert")
        )
    except ValueError as fehler:
        daten["hinweise"].append(str(fehler))
        daten["zu_tun"].append(
            {
                "art": "WIRTSCHAFTSJAHR",
                "titel": f"Wirtschaftsjahr {jahr} anlegen",
                "text": "Ohne Wirtschaftsjahr lässt sich für dieses Jahr nichts buchen.",
                "ziel": "/mandant",
                "dringlichkeit": "hoch",
            }
        )

    # --- Zwoelf Monate statt einer Zahl ---------------------------------
    # Ein einzelner Monatswert sagt nicht, ob er gut ist. Der Verlauf schon:
    # Ausreisser, mitwachsende Kosten und Monate ohne jede Buchung sieht man
    # erst nebeneinander. Gerechnet wird in auswertung.monatsverlauf, mit
    # derselben Kaskade wie die BWA.
    daten["verlauf"] = bwa_dienst.monatsverlauf(db, mandant_id=mandant_id, jahr=jahr)

    # --- Buchungen ------------------------------------------------------
    anzahl = db.execute(
        text(
            "SELECT count(*) FROM buchung"
            " WHERE mandant_id = :m AND EXTRACT(YEAR FROM buchungsdatum) = :j"
        ),
        {"m": mandant_id, "j": jahr},
    ).scalar_one()
    daten["kennzahlen"]["buchungen_jahr"] = anzahl

    daten["letzte_buchungen"] = [
        {
            "beleg_nr": z[0],
            "datum": z[1].isoformat(),
            "text": z[2],
            "betrag": str(Decimal(z[3])),
            "storniert": z[4],
        }
        for z in db.execute(
            text(
                """
                SELECT b.beleg_nr, b.buchungsdatum, b.buchungstext,
                       COALESCE(SUM(p.betrag) FILTER (WHERE p.soll_haben = 'S'), 0),
                       s.storniert
                  FROM buchung b
                  JOIN buchung_status s ON s.id = b.id
                  LEFT JOIN buchungsposition p ON p.buchung_id = b.id
                 WHERE b.mandant_id = :m
                 -- Dieselbe Falle wie im Journal, aber mit haerterer Wirkung:
                 -- Bei LIMIT 5 blieben von einem Mandanten mit zwei Jahren
                 -- ausschliesslich Buchungen des Jahres mit der hoechsten
                 -- Belegnummer uebrig. Die Startseite zeigte als „zuletzt
                 -- gebucht" dauerhaft die AfA-Buchungen vom 31.12. des
                 -- Vorjahres und keine einzige aktuelle.
                 GROUP BY b.id, b.beleg_nr, b.buchungsdatum, b.buchungstext,
                          b.erfasst_am, s.storniert
                 ORDER BY b.buchungsdatum DESC, b.erfasst_am DESC,
                          b.beleg_nr DESC
                 LIMIT 5
                """
            ),
            {"m": mandant_id},
        ).all()
    ]

    # --- Bankbestand ----------------------------------------------------
    # Der Saldo des Bankkontos ist die Zahl, nach der als erstes gesucht wird.
    # Nur das Wirtschaftsjahr, in dem `heute` liegt (DASH-BANK-01): Jedes Jahr
    # beginnt mit eigenem Anfangsbestand (1200 an 9000). Ueber alle Jahre
    # summiert, zaehlte eine Zahlung aus 2025 im Bestand 2026 mit.
    bank = db.execute(
        text(
            """
            SELECT COALESCE(SUM(CASE WHEN p.soll_haben = 'S' THEN p.betrag
                                     ELSE -p.betrag END), 0)
              FROM buchungsposition p
              JOIN buchung b ON b.id = p.buchung_id
              JOIN wirtschaftsjahr w ON w.id = b.wj_id
             WHERE b.mandant_id = :m AND p.konto_nr = '1200'
               AND :heute BETWEEN w.beginnt_am AND w.endet_am
            """
        ),
        {"m": mandant_id, "heute": heute},
    ).scalar_one()
    daten["kennzahlen"]["bank"] = str(Decimal(bank).quantize(CENT, rounding=RUNDUNG))

    # --- Offene Bankumsaetze --------------------------------------------
    # Ein eingelesener Kontoauszug ist erst dann Buchhaltung, wenn die
    # Umsaetze zugeordnet sind. Bis dahin liegen sie in bank_umsatz und
    # niemand sieht sie, ausser er geht auf die Bankseite.
    bank_stand = bank_dienst.stand(db, mandant_id)
    daten["kennzahlen"]["bank_offen"] = bank_stand["offen"]
    if bank_stand["offen"]:
        anzahl_offen = bank_stand["offen"]
        daten["zu_tun"].append(
            {
                "art": "BANK",
                "titel": (
                    f"{anzahl_offen} Bankumsatz noch nicht zugeordnet"
                    if anzahl_offen == 1
                    else f"{anzahl_offen} Bankums\u00e4tze noch nicht zugeordnet"
                ),
                "text": "Bei der Einnahmen-Überschuss-Rechnung zählt der "
                "Zahlungszeitpunkt (§ 11 EStG). Solange ein Umsatz offen ist, "
                "fehlt er in jeder Auswertung.",
                "ziel": "/bank",
                "dringlichkeit": "mittel",
            }
        )

    # --- Offene E-Rechnungen --------------------------------------------
    offene_rech = db.execute(
        text(
            "SELECT count(*) FROM erech_rechnung"
            " WHERE mandant_id = :m AND gebucht_als IS NULL"
        ),
        {"m": mandant_id},
    ).scalar_one()
    daten["kennzahlen"]["erechnungen_offen"] = offene_rech
    if offene_rech:
        daten["zu_tun"].append(
            {
                "art": "ERECHNUNG",
                "titel": f"{offene_rech} eingelesene Rechnung"
                + ("en" if offene_rech > 1 else "")
                + " noch nicht gebucht",
                "text": "Die Vorschläge liegen bereit, es fehlt nur das Aufwandskonto.",
                "ziel": "/erechnung",
                "dringlichkeit": "mittel",
            }
        )

    # --- Anlagevermögen und offene AfA ----------------------------------
    verzeichnis = anl.verzeichnis(db, mandant_id)
    restbuchwert = sum(
        (Decimal(z["restbuchwert"]) for z in verzeichnis), Decimal("0.00")
    )
    daten["kennzahlen"]["anlagen_anzahl"] = len(verzeichnis)
    daten["kennzahlen"]["anlagen_restbuchwert"] = str(restbuchwert)

    # Die Abschreibung des laufenden Jahres wird erst zum Jahresende gebucht.
    # Vorher darauf hinzuweisen waere Panikmache, deshalb erst ab Dezember —
    # und fuer abgelaufene Jahre immer.
    for pruefjahr in (jahr - 1, jahr):
        if pruefjahr == jahr and monat < 12:
            continue
        offen = anl.offene_afa(db, mandant_id, pruefjahr)
        if offen:
            summe = sum((Decimal(o["betrag"]) for o in offen), Decimal("0.00"))
            daten["zu_tun"].append(
                {
                    "art": "AFA",
                    "titel": f"Abschreibung {pruefjahr} noch nicht gebucht",
                    "text": f"{len(offen)} Anlagegüter, zusammen {summe} €. "
                    "Ohne diese Buchung ist der Gewinn zu hoch ausgewiesen.",
                    "ziel": "/anlagen",
                    "dringlichkeit": "hoch" if pruefjahr < jahr else "mittel",
                }
            )

    # --- Ungeprüfte Stammdaten ------------------------------------------
    ungeprueft = db.execute(
        text(
            "SELECT (SELECT count(*) FROM steuerschluessel WHERE NOT verifiziert),"
            "       (SELECT count(*) FROM bwa_bereich WHERE NOT verifiziert),"
            "       (SELECT count(*) FROM afa_grenze WHERE NOT verifiziert)"
        )
    ).first()
    daten["kennzahlen"]["ungeprueft"] = {
        "steuerschluessel": ungeprueft[0],
        "bwa_bereiche": ungeprueft[1],
        "afa_grenzen": ungeprueft[2],
    }
    if any(ungeprueft):
        # Nur nennen, was es auch gibt. Der Satz zaehlte vorher alle drei
        # Gruppen auf, auch die mit 0 — „0 Steuerschluessel, 24 BWA-Bereiche"
        # liest sich wie ein Anzeigefehler und macht die beiden echten Zahlen
        # unglaubwuerdig.
        teile = [
            f"{anzahl} {wort}"
            for anzahl, wort in (
                (ungeprueft[0], "Steuerschlüssel"),
                (ungeprueft[1], "BWA-Bereiche"),
                (ungeprueft[2], "AfA-Wertgrenzen"),
            )
            if anzahl
        ]
        aufzaehlung = (
            teile[0] if len(teile) == 1 else ", ".join(teile[:-1]) + " und " + teile[-1]
        )
        daten["zu_tun"].append(
            {
                "art": "STAMMDATEN",
                "titel": "Steuerliche Stammdaten sind noch ungeprüft",
                "text": f"{aufzaehlung} sind aus Quellen abgeleitet, die nicht "
                "gegen die amtliche Vorgabe geprüft wurden.",
                "ziel": None,
                "dringlichkeit": "niedrig",
            }
        )

    # --- Was in den Bereichen steht -------------------------------------
    # Zehn gleich aussehende Kaesten sagen nichts darueber, wo etwas liegt.
    # Jede Zahl hier ist an anderer Stelle schon erhoben; sie wird nur
    # weitergereicht, damit die Startseite nicht auf zehn leere Tueren zeigt.
    daten["bereiche"] = {
        "buchungen": daten["kennzahlen"].get("buchungen_jahr", 0),
        "bank_offen": bank_stand["offen"],
        "bank_gebucht": bank_stand["gebucht"],
        "erechnungen_offen": offene_rech,
        "anlagen": daten["kennzahlen"].get("anlagen_anzahl", 0),
        "konten_bebucht": db.execute(
            text(
                "SELECT count(DISTINCT p.konto_nr) FROM buchungsposition p"
                "  JOIN buchung b ON b.id = p.buchung_id"
                " WHERE b.mandant_id = :m"
            ),
            {"m": mandant_id},
        ).scalar_one(),
        "belege": db.execute(
            text("SELECT count(*) FROM beleg WHERE mandant_id = :m"),
            {"m": mandant_id},
        ).scalar_one(),
        # Ein Beleg, an dem keine Buchung haengt, ist Arbeit, die noch
        # aussteht — der Belegeingang zeigt genau diese Menge. Aussortierte
        # und der Einkommensteuer zugeordnete Belege sind erledigt und zaehlen
        # nicht mit; sonst mahnte die Startseite Arbeit an, die getan ist.
        "belege_offen": db.execute(
            text(
                "SELECT count(*) FROM beleg b WHERE b.mandant_id = :m"
                # Eine stornierte Buchung haelt den Beleg nicht fest
                # (STORNO-BELEG-01) — dieselbe Menge wie im Belegeingang.
                "   AND NOT EXISTS (SELECT 1 FROM buchung bu WHERE bu.beleg_id = b.id"
                "                      AND NOT EXISTS (SELECT 1 FROM buchung s"
                "                                       WHERE s.stornobuchung_von_id = bu.id))"
                "   AND NOT EXISTS (SELECT 1 FROM beleg_verworfen v WHERE v.beleg_id = b.id)"
                "   AND NOT EXISTS (SELECT 1 FROM est_posten p WHERE p.beleg_id = b.id"
                "                      AND p.zurueckgenommen_am IS NULL)"
                "   AND NOT EXISTS (SELECT 1 FROM est_nachweis n WHERE n.beleg_id = b.id"
                "                      AND n.zurueckgenommen_am IS NULL)"
            ),
            {"m": mandant_id},
        ).scalar_one(),
    }

    rang = {"hoch": 0, "mittel": 1, "niedrig": 2}
    daten["zu_tun"].sort(key=lambda p: rang[p["dringlichkeit"]])
    return daten

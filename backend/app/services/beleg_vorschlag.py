"""Der Belegeingang: ablegen, lesen, zeigen — und warnen, bevor doppelt gebucht wird.

Hier laufen die drei Bausteine zusammen, die bisher nur einzeln existierten:

  belege.hochladen          legt die Datei unveraenderbar ins Archiv
  beleg_lesen.text_lesen    holt den Text heraus
  beleg_felder.felder_finden  macht daraus Felder, jedes mit Fundstelle

und das Ergebnis landet in `beleg_extraktion` — neben dem Beleg, nicht in ihm
(Migration 0021, Befund B-07).

WAS HIER BEWUSST NICHT PASSIERT

Es wird nichts gebucht. Der Belegeingang schlaegt vor; gebucht wird ueber die
vorhandene Erfassungsmaske, mit ihren Kategorien, Steuerschluesseln und
Warnungen. Ein zweiter Buchungsweg waere die zweite Wahrheit neben der ersten.

DER DOPPELVORGANG

Gemessen an 54 echten Belegen: 13 von 41 Vorgaengen kamen mit ZWEI Dateien —
Anthropic, ElevenLabs und Lovable schicken je Zahlung eine Invoice UND eine
Receipt. Das Archiv erkennt Dubletten am Datei-Hash, und zwei verschiedene
Dateien haben verschiedene Hashes. Beide wuerden einen Vorschlag erzeugen, und
wer beide bestaetigt, hat doppelt gebucht — unveraenderbar, korrigierbar nur
per Storno.

`liste()` markiert deshalb Belege mit gleichem Datum, gleichem Betrag und
gleicher Waehrung als „aehnlich". Das ist ein HINWEIS, keine Feststellung:
Zwei verschiedene Einkaeufe zu je 9,99 € am selben Tag gibt es auch. Die Maske
sagt es so, und sie sagt dazu, ob der aehnliche Beleg schon gebucht ist —
denn dann ist das Risiko konkret.
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import beleg_felder, beleg_kontovorschlag, beleg_lesen, beleg_ocr
from app.services import belege as belege_dienst
from app.services import doppelte as doppelte_dienst

_log = logging.getLogger(__name__)


def _doppel_pruefen(db: Session, mandant_id: UUID, beleg_id: UUID) -> list[dict]:
    """Nach dem ersten Lesen: eindeutige Doppel gleich aussortieren (DOPPEL-02).

    In einem Sicherungspunkt: Scheitert der Abgleich, bleibt der Beleg trotzdem
    im Archiv und im Eingang — wie beim Lesen gilt, dass nichts hiervon den
    Upload scheitern lassen darf.
    """
    try:
        with db.begin_nested():
            return doppelte_dienst.automatisch_aussortieren(db, mandant_id, beleg_id)
    except Exception:  # noqa: BLE001
        _log.exception("Doppel-Abgleich fuer Beleg %s fehlgeschlagen", beleg_id)
        return []


def _naechster_lauf(db: Session, beleg_id: UUID) -> int:
    return db.execute(
        text(
            "SELECT COALESCE(max(lauf_nr), 0) + 1 FROM beleg_extraktion"
            " WHERE beleg_id = :b"
        ),
        {"b": beleg_id},
    ).scalar_one()


def _hat_lesart(db: Session, beleg_id: UUID) -> bool:
    return bool(
        db.execute(
            text("SELECT 1 FROM beleg_extraktion WHERE beleg_id = :b LIMIT 1"),
            {"b": beleg_id},
        ).first()
    )


def _lesen_lohnt(db: Session, beleg_id: UUID) -> bool:
    """Soll dieser Beleg (noch einmal) gelesen werden?

    Nie gelesen: ja. Gelesen und nichts gefunden, als es noch keine
    Texterkennung gab: auch ja — sonst blieben alle Fotos und Scans, die vor
    dem 06.10.2026 hochgeladen wurden, fuer immer ungelesen. Die alte Lesart
    bleibt stehen; die neue bekommt die naechste `lauf_nr`.
    """
    letzte = db.execute(
        text(
            "SELECT status, quelle FROM beleg_extraktion WHERE beleg_id = :b"
            " ORDER BY lauf_nr DESC LIMIT 1"
        ),
        {"b": beleg_id},
    ).first()
    if letzte is None:
        return True
    return (
        letzte.status == "NICHTS_GEFUNDEN"
        and letzte.quelle == "TEXTEBENE"
        and beleg_ocr.verfuegbar()
    )


def _lesen_und_ablegen(
    db: Session,
    *,
    mandant_id: UUID,
    beleg_id: UUID,
    inhalt: bytes,
    dateiname: str | None,
    benutzer_id: UUID | None,
) -> None:
    """Liest den Beleg und schreibt EINE neue Zeile in beleg_extraktion.

    Immer eine Zeile, auch bei Misserfolg. Ein Beleg ohne Zeile heisst „nie
    gelesen", eine Zeile mit NICHTS_GEFUNDEN heisst „gelesen, es stand nichts
    drin" — diesen Unterschied muss eine Pruefer:in sehen koennen.

    Und nichts hiervon darf den Upload scheitern lassen: Der Beleg gehoert ins
    Archiv, ob eine Maschine ihn versteht oder nicht.
    """
    lesung = beleg_lesen.text_lesen(inhalt)
    strukturiert: dict = {}
    fehlend: list[str] = []
    status, begruendung = lesung.status, lesung.begruendung

    if lesung.hat_textebene:
        try:
            befund = beleg_felder.felder_finden(lesung.text)
            strukturiert = befund.als_json()
            fehlend = befund.fehlende_felder
        except Exception as fehler:  # noqa: BLE001
            status = "FEHLGESCHLAGEN"
            begruendung = f"Der Text wurde gelesen, die Auswertung scheiterte: {fehler}"

    # Der Name, unter dem die Datei gelesen wurde. Keine Lesart, sondern
    # Herkunft dieser Lesart — wie `werkzeug`. Der Beleg selbst traegt keinen
    # Dateinamen (nur MinIO kennt ihn als Metadatum), und ohne ihn ist eine
    # Liste von 50 Belegen nicht zu ueberblicken.
    if dateiname:
        strukturiert["dateiname"] = dateiname[:200]

    db.execute(
        text(
            "INSERT INTO beleg_extraktion (mandant_id, beleg_id, lauf_nr, quelle,"
            " werkzeug, status, begruendung, ocr_text, ocr_confidence,"
            " strukturiert, fehlende_felder, created_by)"
            " VALUES (:m, :b, :lauf, :quelle, :werkzeug, :status, :begruendung,"
            " :text, :konfidenz, CAST(:struktur AS JSONB), :fehlend, :von)"
        ),
        {
            "m": mandant_id,
            "b": beleg_id,
            "lauf": _naechster_lauf(db, beleg_id),
            "quelle": lesung.quelle,
            # Nur bei OCR gesetzt; die Tabelle verbietet eine Konfidenz beim
            # Ablesen der Textebene.
            "konfidenz": lesung.konfidenz if lesung.quelle == "OCR" else None,
            "werkzeug": lesung.werkzeug,
            "status": status,
            "begruendung": begruendung,
            "text": lesung.text if lesung.hat_textebene else None,
            "struktur": json.dumps(strukturiert, ensure_ascii=False),
            "fehlend": fehlend,
            "von": benutzer_id,
        },
    )


def ablegen_und_lesen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID | None,
    inhalt: bytes,
    dateiname: str,
    erfassungsart: str = "UPLOAD",
) -> belege_dienst.BelegInfo:
    """Der Kern des Belegeingangs: ablegen, und lesen, wenn noch nie gelesen.

    Getrennt von `erkennen`, weil der Agent-Zugang (api/agent.py) denselben
    Kern braucht, aber nicht dieselbe Antwort: Die Oberflaeche bekommt den
    ganzen Eintrag samt aehnlicher Belege, der Bot nur den Stand. Zwei
    Kopien von „lesen, wenn noch nie gelesen" liefen auseinander.

    `erfassungsart` wird beim Anlegen geschrieben und ist danach fest
    (`beleg` ist unveraenderbar). Fuer eine schon vorhandene Datei bleibt
    die Angabe von damals stehen.
    """
    info = belege_dienst.hochladen(
        db,
        mandant_id=mandant_id,
        inhalt=inhalt,
        dateiname=dateiname,
        erfassungsart=erfassungsart,
        erfasst_von=benutzer_id,
    )
    if not _hat_lesart(db, info.id):
        _lesen_und_ablegen(
            db,
            mandant_id=mandant_id,
            beleg_id=info.id,
            inhalt=inhalt,
            dateiname=dateiname,
            benutzer_id=benutzer_id,
        )
        _doppel_pruefen(db, mandant_id, info.id)
    return info


def erkennen(
    db: Session,
    *,
    mandant_id: UUID,
    benutzer_id: UUID | None,
    inhalt: bytes,
    dateiname: str,
    erfassungsart: str = "UPLOAD",
) -> dict:
    """Legt den Beleg ab und liest ihn — einmal.

    Liegt dieselbe Datei schon im Archiv und ist sie schon gelesen, wird sie
    nicht erneut gelesen: Eine zweite, gleichlautende Lesart waere Rauschen im
    Verlauf. War sie vorhanden, aber nie gelesen (vor dem Belegeingang
    hochgeladen), wird das jetzt nachgeholt.
    """
    info = ablegen_und_lesen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        inhalt=inhalt,
        dateiname=dateiname,
        erfassungsart=erfassungsart,
    )
    eintrag = einzeln(db, mandant_id, info.id)
    eintrag["bereits_vorhanden"] = info.bereits_vorhanden
    return eintrag


def nachlesen(
    db: Session, *, mandant_id: UUID, benutzer_id: UUID | None, beleg_id: UUID
) -> dict:
    """Fuer Belege, die vor dem Belegeingang ins Archiv kamen und nie gelesen
    wurden — und fuer Fotos und Scans aus der Zeit vor der Texterkennung.
    Gelesenes wird nicht noch einmal gelesen."""
    if _lesen_lohnt(db, beleg_id):
        inhalt, _, _ = belege_dienst.abrufen(db, mandant_id, beleg_id)
        _lesen_und_ablegen(
            db,
            mandant_id=mandant_id,
            beleg_id=beleg_id,
            inhalt=inhalt,
            dateiname=None,
            benutzer_id=benutzer_id,
        )
        _doppel_pruefen(db, mandant_id, beleg_id)
    return einzeln(db, mandant_id, beleg_id)


# ---------------------------------------------------------------------------
# Lesen fuer die Oberflaeche
# ---------------------------------------------------------------------------
_ABFRAGE = """
    SELECT b.id, b.typ, b.datei_hash, b.zeitstempel_gesehen, b.erfassungsart,
           -- Nur Buchungen, die noch gelten: Nach einem Storno ist der Beleg
           -- wieder offen (STORNO-BELEG-01). Die Stornobuchung selbst traegt
           -- keinen Beleg (storno.stornieren setzt beleg_id = NULL).
           (SELECT count(*) FROM buchung bu
             WHERE bu.beleg_id = b.id
               AND NOT EXISTS (SELECT 1 FROM buchung s
                                WHERE s.stornobuchung_von_id = bu.id)) AS verwendungen,
           e.status, e.begruendung, e.strukturiert, e.fehlende_felder,
           e.lauf_nr, e.quelle, e.werkzeug, e.ocr_confidence,
           v.grund AS verworfen_grund, v.verworfen_am,
           (SELECT json_agg(json_build_object(
                       'art', 'POSTEN', 'id', p.id, 'ziel', p.ziel,
                       'jahr', p.veranlagungszeitraum,
                       'betrag', p.betrag::text,
                       'bezeichnung', p.bezeichnung)
                   ORDER BY p.erfasst_am, p.id)
              FROM est_posten p
             WHERE p.beleg_id = b.id AND p.zurueckgenommen_am IS NULL
           ) AS einkommensteuer,
           (SELECT json_agg(json_build_object(
                       'art', 'NACHWEIS', 'id', n.id, 'ziel', n.ziel,
                       'jahr', n.veranlagungszeitraum,
                       'betrag', NULL,
                       'bezeichnung', n.bezeichnung)
                   ORDER BY n.erfasst_am, n.id)
              FROM est_nachweis n
             WHERE n.beleg_id = b.id AND n.zurueckgenommen_am IS NULL
           ) AS nachweise
      FROM beleg b
      LEFT JOIN beleg_verworfen v ON v.beleg_id = b.id
      LEFT JOIN LATERAL (
            SELECT * FROM beleg_extraktion x
             WHERE x.beleg_id = b.id
             ORDER BY x.lauf_nr DESC
             LIMIT 1
      ) e ON true
     WHERE b.mandant_id = :m {zusatz}
     ORDER BY b.zeitstempel_gesehen DESC
     LIMIT :grenze
"""


# Was ein Feld traegt, wenn die Lesart es nicht kennt — etwa nach einem
# Fehlschlag (verschluesselte PDF: `strukturiert` enthaelt nur den Dateinamen).
# Die Oberflaeche greift auf `zustand` zu; ein fehlendes Feld liess am
# 20.09.2026 die ganze Belegseite abstuerzen (64 Belege, drei davon
# verschluesselt). Der Vertrag lautet: jede Lesart hat jedes Feld.
_LEER = {"zustand": "NICHT_GEFUNDEN"}


def _zeile_zu_eintrag(z) -> dict:
    s = z.strukturiert or {}
    return {
        "id": str(z.id),
        "typ": z.typ,
        "hash_kurz": z.datei_hash[:12],
        "erfasst_am": z.zeitstempel_gesehen.isoformat(),
        "erfassungsart": z.erfassungsart,
        "verwendungen": z.verwendungen,
        # Aus dem Eingang genommen, nicht geloescht (Migration 0029). Steht
        # auch am Eintrag und nicht nur im Filter: Die Einzelansicht zeigt
        # verworfene Belege weiter an, und dort gehoert der Grund hin.
        "verworfen_grund": z.verworfen_grund,
        "verworfen_am": z.verworfen_am.isoformat() if z.verworfen_am else None,
        "gebucht": z.verwendungen > 0,
        # Der Einkommensteuer zugeordnet statt gebucht (Migration 0038): ein
        # privater Beleg, der in der Erklaerung zaehlt. Er ist damit erledigt
        # und gehoert nicht mehr unter „noch nicht gebucht".
        # Posten (mit Betrag) und Nachweise (ohne, Migration 0039) in einer
        # Liste — fuer den Belegeingang ist beides „der Einkommensteuer
        # zugeordnet"; `art` sagt, welches von beiden.
        "einkommensteuer": list(z.einkommensteuer or []) + list(z.nachweise or []),
        "dateiname": s.get("dateiname"),
        # None heisst: nie gelesen. Das ist etwas anderes als NICHTS_GEFUNDEN.
        "lesart": None
        if z.status is None
        else {
            "status": z.status,
            "begruendung": z.begruendung,
            "lauf_nr": z.lauf_nr,
            "quelle": z.quelle,
            "werkzeug": z.werkzeug,
            # Nur bei OCR: wie sicher sich die Texterkennung war (0–100).
            "konfidenz": str(z.ocr_confidence) if z.ocr_confidence is not None else None,
            "belegdatum": s.get("belegdatum") or dict(_LEER),
            "betrag_brutto": s.get("betrag_brutto") or dict(_LEER),
            "waehrung": s.get("waehrung") or dict(_LEER),
            "steuersaetze": s.get("steuersaetze", []),
            "reverse_charge": bool(s.get("reverse_charge")),
            "reverse_charge_fundstelle": s.get("reverse_charge_fundstelle"),
            "fehlende_felder": list(z.fehlende_felder or []),
        },
        "aehnliche": [],
    }


def _vergleichsschluessel(eintrag: dict) -> tuple | None:
    """Datum, Betrag und Waehrung — oder nichts, wenn eines davon fehlt.

    Beim Betrag zaehlt auch der EINE Kandidat eines gesperrten Betrags: Eine
    Dollarrechnung wird nicht vorbelegt, aber die Frage „ist das derselbe
    Vorgang wie die Receipt daneben?" stellt sich trotzdem.
    """
    l = eintrag["lesart"]
    if not l:
        return None
    datum = (l.get("belegdatum") or {}).get("wert")
    b = l.get("betrag_brutto") or {}
    betrag = b.get("wert")
    if betrag is None and len(b.get("kandidaten") or []) == 1:
        betrag = b["kandidaten"][0].get("wert")
    waehrung = (l.get("waehrung") or {}).get("wert")
    if not (datum and betrag):
        return None
    return (datum, betrag, waehrung)


def liste(
    db: Session,
    mandant_id: UUID,
    grenze: int = 500,
    *,
    mit_verworfenen: bool = False,
) -> list[dict]:
    """Der Belegeingang.

    Verworfene Belege bleiben aussen vor. Sie sind nicht geloescht — jemand
    hat nur gesagt, dass sie hier nicht mehr abzuarbeiten sind (Migration
    0029). Sie weiter anzuzeigen, waere genau das Gegenteil dessen, was das
    Verwerfen bezweckt.
    """
    zeilen = db.execute(
        text(
            _ABFRAGE.format(
                zusatz="" if mit_verworfenen else "AND v.beleg_id IS NULL"
            )
        ),
        {"m": mandant_id, "grenze": grenze},
    ).all()
    eintraege = [_zeile_zu_eintrag(z) for z in zeilen]

    # Aussortierte zaehlen nicht als „aehnlich", auch wenn sie mitgeliefert
    # werden: Sie sind entschieden. Bis 06.11.2026 zaehlten sie mit, sobald
    # die Liste mit Verworfenen geholt wurde — und `einzeln` (Vorschlag,
    # Buchungsmaske) holt sie immer so. Die Kopie, die nach dem Aussortieren
    # ihres Doppels stehen blieb, trug dann weiter „doppelt?".
    gruppen: dict[tuple, list[dict]] = defaultdict(list)
    for e in eintraege:
        if e["verworfen_grund"] is not None:
            continue
        k = _vergleichsschluessel(e)
        if k:
            gruppen[k].append(e)
    for gruppe in gruppen.values():
        if len(gruppe) < 2:
            continue
        for e in gruppe:
            e["aehnliche"] = [
                {"id": a["id"], "gebucht": a["gebucht"], "dateiname": a["dateiname"]}
                for a in gruppe
                if a["id"] != e["id"]
            ]
    return eintraege


def einzeln(db: Session, mandant_id: UUID, beleg_id: UUID) -> dict:
    """Ein Beleg mit seinen aehnlichen — aus derselben Liste gerechnet, damit
    Einzelansicht und Liste nie verschiedene Antworten geben."""
    # `mit_verworfenen`: Wer den Beleg ausdruecklich aufruft, soll ihn sehen —
    # auch wenn er aus dem Eingang genommen wurde. Sonst waere er nach dem
    # Verwerfen nicht einmal mehr zurueckzuholen.
    for e in liste(db, mandant_id, mit_verworfenen=True):
        if e["id"] == str(beleg_id):
            return e
    raise belege_dienst.BelegFehler("Diesen Beleg gibt es nicht.")


def buchungsvorschlag(
    db: Session, *, mandant_id: UUID, benutzer_id: UUID | None, beleg_id: UUID
) -> dict:
    """Alles, was die Buchungsmaske aus einem Beleg vortragen kann.

    Der Beleg wird dabei gelesen, falls er es noch nicht ist — die Maske
    haengt Belege ueber `POST /beleg` an, und der liest bewusst nicht. Ohne
    diesen Schritt bekaeme ein in der Maske hochgeladener Beleg nie einen
    Vorschlag.

    Zurueck kommen der Beleg mit seiner Lesart (Betrag, Datum, Steuersaetze,
    Quelle) und der Kontovorschlag aus frueheren Buchungen samt Begruendung.
    Gibt es keinen — ein neuer Aussteller —, kommt stattdessen die Vermutung
    nach Belegart mit, wenn der Text eine hergibt. Die Erfahrung geht vor: Wo
    schon gebucht wurde, wird nicht mehr vermutet.
    Gebucht wird hier nichts.
    """
    eintrag = nachlesen(
        db, mandant_id=mandant_id, benutzer_id=benutzer_id, beleg_id=beleg_id
    )
    konto = beleg_kontovorschlag.vorschlagen(db, mandant_id, beleg_id)
    vermutung = (
        None
        if konto["vorschlag"]
        else beleg_kontovorschlag.vermuten(db, mandant_id, beleg_id)
    )
    return {
        "beleg": eintrag,
        "konto": konto["vorschlag"],
        "konto_grund": konto["grund"],
        "vermutung": vermutung,
    }

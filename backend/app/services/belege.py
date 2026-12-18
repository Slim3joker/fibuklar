"""Belegarchiv.

Der Belegbezug ist eine der acht GoBD-Kernanforderungen: Zu jeder Buchung muss
sich der zugrunde liegende Beleg finden lassen, und der Beleg selbst darf sich
nicht mehr aendern.

Drei Dinge sichern das hier ab:

1. **SHA-256 ueber die Datei.** Der Hash steht in der Datenbank. Wird die Datei
   im Objektspeicher spaeter ausgetauscht, faellt das beim Vergleich auf. Der
   Hash ist zugleich der Schluessel gegen Dubletten: Dieselbe Datei zweimal
   hochzuladen legt keinen zweiten Beleg an.

2. **Der Zeitstempel der Ersterfassung.** GoBD verlangt den Nachweis, WANN ein
   Beleg erstmals erfasst wurde — das ist nicht das Rechnungsdatum und nicht
   das Buchungsdatum.

3. **Die Beleg-Tabelle ist unveraenderbar** (Trigger aus Migration 0001).
   Metadaten koennen also nicht nachtraeglich frisiert werden.

Der Dateiname aus dem Upload wird NICHT als Pfad verwendet. Ein Pfad wird aus
Mandant, Jahr und Hash gebildet — sonst genuegt ein Dateiname wie
"../../etwas", um aus dem vorgesehenen Bereich auszubrechen.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import quote, unquote
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import sperre
from app.core.config import einstellungen

# SECURITY.md §8: Groessenlimit und MIME-Pruefung. 20 MB reichen fuer Scans und
# PDF-Rechnungen deutlich aus; alles darueber ist eher ein Versehen oder ein
# Versuch, den Speicher vollzuschreiben.
MAX_BYTES = 20 * 1024 * 1024

# Erlaubt ist, was ein Beleg sein kann. Die Pruefung laeuft ueber die ersten
# Bytes der Datei, nicht ueber den vom Browser gemeldeten Typ — der ist frei
# waehlbar und damit wertlos.
SIGNATUREN: list[tuple[bytes, str, str]] = [
    (b"%PDF-", "application/pdf", "PDF"),
    (b"\xff\xd8\xff", "image/jpeg", "BILD"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "BILD"),
]


class BelegFehler(ValueError):
    pass


class ArchivFehler(BelegFehler):
    """Das Belegarchiv (Objektspeicher) antwortet nicht oder weist ab.

    Eigene Klasse, weil die Schnittstelle das anders beantworten muss als
    einen falschen Beleg: Der Nutzer hat nichts falsch gemacht, er soll es
    spaeter noch einmal versuchen (503, nicht 422). Gemessen beim Massen-
    Upload vom 19.09.2026: Ohne diese Unterscheidung kam jeder Archivfehler
    als nichtssagender „Interner Fehler" an.
    """


@dataclass(frozen=True)
class BelegInfo:
    id: UUID
    datei_hash: str
    typ: str
    groesse: int
    bereits_vorhanden: bool


# Ein Client je Prozess, nicht je Upload. boto3 baut beim Anlegen die
# Dienstbeschreibung auf und oeffnet einen Verbindungsvorrat; das kostete
# beim Massen-Upload (65 Belege, 19.09.2026) je Beleg rund 180 ms — und
# die Bucket-Pruefung darunter noch einmal 2 s. Der Client ist nach boto3-
# Dokumentation threadsicher, die Bucket-Pruefung wird einmal gemerkt.
_klient: Any = None
_bucket_geprueft: set[str] = set()


def _archiv_zuruecksetzen() -> None:
    """Fuer Tests und einen Wechsel der Konfiguration zur Laufzeit."""
    global _klient
    _klient = None
    _bucket_geprueft.clear()


def _minio():
    global _klient
    if _klient is not None:
        return _klient
    cfg = einstellungen()
    if not cfg.minio_endpoint:
        raise BelegFehler("Das Belegarchiv ist nicht konfiguriert (MINIO_ENDPOINT fehlt).")
    schema = "https" if cfg.minio_secure else "http"
    _klient = boto3.client(
        "s3",
        endpoint_url=f"{schema}://{cfg.minio_endpoint}",
        aws_access_key_id=cfg.minio_access_key,
        aws_secret_access_key=cfg.minio_secret_key,
        config=Config(
            signature_version="s3v4",
            retries={"max_attempts": 3},
            # Ein Archiv, das nicht antwortet, soll den Upload nach Sekunden
            # mit einer klaren Meldung scheitern lassen, nicht nach Minuten
            # mit einem Haenger.
            connect_timeout=5,
            read_timeout=30,
        ),
        region_name="eu-central-1",
    )
    return _klient


def _bucket_sicherstellen(klient) -> str:
    name = einstellungen().minio_bucket
    if name in _bucket_geprueft:
        return name
    try:
        klient.head_bucket(Bucket=name)
    except ClientError:
        klient.create_bucket(Bucket=name)
    _bucket_geprueft.add(name)
    return name


def metadatum_kodieren(dateiname: str) -> str:
    """Macht den Dateinamen als S3-Metadatum tauglich.

    S3-Metadaten reisen als HTTP-Kopfzeilen und duerfen nur ASCII enthalten;
    boto3 weist „Rechnung_März.pdf" mit einem ParamValidationError ab. Beim
    Massen-Upload vom 19.09.2026 scheiterte daran jeder Beleg mit Umlaut im
    Namen — als 500, ohne dass der Nutzer den Grund sah.

    Kodiert wird umkehrbar (Prozent-Kodierung), nicht verstuemmelt: Der
    Name ist die Herkunftsangabe des Belegs und soll sich zurueckgewinnen
    lassen. Die fachliche Anzeige nimmt ohnehin den Namen aus
    `beleg_extraktion.strukturiert`, der ist ein normales Textfeld.
    """
    return quote(dateiname[:120], safe="")


def metadatum_dekodieren(wert: str) -> str:
    return unquote(wert)


def typ_erkennen(inhalt: bytes) -> tuple[str, str]:
    """Bestimmt den Dateityp anhand der ersten Bytes.

    Der vom Browser gemeldete Content-Type wird bewusst ignoriert: Er laesst
    sich frei setzen, und eine als PDF deklarierte ausfuehrbare Datei waere
    genau der Angriff, den SECURITY.md §8 unter File-Upload-Angriffen nennt.
    """
    for signatur, mime, typ in SIGNATUREN:
        if inhalt.startswith(signatur):
            return mime, typ
    raise BelegFehler(
        "Nur PDF, JPEG und PNG sind als Beleg erlaubt. Die hochgeladene Datei "
        "ist keines davon — unabhaengig davon, wie sie heisst."
    )


def _ablegen(
    db: Session,
    *,
    mandant_id: UUID,
    inhalt: bytes,
    mime: str,
    typ: str,
    endung: str,
    dateiname: str,
    jahr: int | None,
    erfassungsart: str | None,
    erfasst_von: UUID | None,
) -> BelegInfo:
    """Der gemeinsame Kern: hashen, entdoppeln, in MinIO ablegen, vermerken.

    Bewusst EINE Stelle fuer beide Wege — den hochgeladenen Beleg und den selbst
    erzeugten Eigenbeleg. Zwei Kopien dieser Ablage wuerden auseinanderlaufen
    (anderer Pfadaufbau, andere Dedup-Regel), und ausgerechnet hier haengt die
    GoBD-Unveraenderbarkeit dran.
    """
    hash_wert = hashlib.sha256(inhalt).hexdigest()

    # Dieselbe Datei zweimal legt keinen zweiten Beleg an. Der Hash ist der
    # fachliche Schluessel.
    vorhanden = db.execute(
        text("SELECT id, typ FROM beleg WHERE mandant_id = :m AND datei_hash = :h"),
        {"m": mandant_id, "h": hash_wert},
    ).first()
    if vorhanden:
        return BelegInfo(
            id=vorhanden[0],
            datei_hash=hash_wert,
            typ=vorhanden[1],
            groesse=len(inhalt),
            bereits_vorhanden=True,
        )

    # Der Pfad wird gebildet, nicht uebernommen: Ein Dateiname wie "../../x"
    # duerfte sonst aus dem vorgesehenen Bereich ausbrechen.
    jahr = jahr or date.today().year
    objektpfad = f"{mandant_id}/{jahr}/{hash_wert}.{endung}"

    klient = _minio()
    try:
        bucket = _bucket_sicherstellen(klient)
        klient.put_object(
            Bucket=bucket,
            Key=objektpfad,
            Body=inhalt,
            ContentType=mime,
            Metadata={"urspruenglicher_name": metadatum_kodieren(dateiname)},
        )
    except (BotoCoreError, ClientError) as fehler:
        # Erst hier, nach dem Dublettenvergleich: Ein bereits archivierter
        # Beleg wird auch ohne Archiv als vorhanden erkannt.
        raise ArchivFehler(
            "Das Belegarchiv ist gerade nicht erreichbar. Der Beleg wurde "
            "nicht abgelegt — bitte später noch einmal hochladen."
        ) from fehler

    # ON CONFLICT statt eines blossen INSERT: Zwei gleichzeitige Uploads
    # derselben Datei sehen beide oben noch keinen Beleg. Der zweite INSERT
    # wartet auf die Transaktion des ersten und lief danach bisher in die
    # Eindeutigkeit (mandant_id, datei_hash) — als 500, waehrend der Beleg
    # laengst lag (Befund Block A vom 17.10.2026). Jetzt kommt nichts
    # zurueck, und die vorhandene Zeile wird nachgelesen. Unter READ
    # COMMITTED sieht diese zweite Abfrage die inzwischen festgeschriebene
    # Zeile. Die Datei liegt dann zweimal geschrieben unter demselben
    # Objektpfad — mit identischem Inhalt, weil der Pfad den Hash traegt.
    beleg_id = db.execute(
        text(
            "INSERT INTO beleg (mandant_id, datei_hash, original_datei, typ,"
            " aufbewahrungsklasse, erfassungsart, created_by)"
            " VALUES (:m, :h, :p, :t, 'BELEG_8J', :art, :von)"
            " ON CONFLICT (mandant_id, datei_hash) DO NOTHING RETURNING id"
        ),
        {
            "m": mandant_id,
            "h": hash_wert,
            "p": objektpfad,
            "t": typ,
            "art": erfassungsart,
            "von": erfasst_von,
        },
    ).scalar()
    if beleg_id is None:
        vorhanden = db.execute(
            text("SELECT id, typ FROM beleg WHERE mandant_id = :m AND datei_hash = :h"),
            {"m": mandant_id, "h": hash_wert},
        ).one()
        return BelegInfo(
            id=vorhanden[0],
            datei_hash=hash_wert,
            typ=vorhanden[1],
            groesse=len(inhalt),
            bereits_vorhanden=True,
        )

    return BelegInfo(
        id=beleg_id,
        datei_hash=hash_wert,
        typ=typ,
        groesse=len(inhalt),
        bereits_vorhanden=False,
    )


def hochladen(
    db: Session,
    *,
    mandant_id: UUID,
    inhalt: bytes,
    dateiname: str,
    wj: int | None = None,
    erfassungsart: str | None = None,
    erfasst_von: UUID | None = None,
) -> BelegInfo:
    """Legt einen HOCHGELADENEN Beleg im Archiv ab und vermerkt ihn.

    `erfassungsart` und `erfasst_von` werden BEIM ANLEGEN geschrieben, weil es
    danach nicht mehr geht: `beleg` ist unveraenderbar, ein spaeteres UPDATE
    weist der Trigger ab. Beide sind optional, damit die aelteren Aufrufer
    (/erfassen, /buchen) unveraendert weiterlaufen — sie tragen dann NULL, und
    NULL heisst in dieser Spalte ehrlich „nicht erhoben" (Migration 0021).
    """
    if not inhalt:
        raise BelegFehler("Die Datei ist leer.")
    if len(inhalt) > MAX_BYTES:
        raise BelegFehler(
            f"Die Datei ist mit {len(inhalt) / 1024 / 1024:.1f} MB zu groß. "
            f"Erlaubt sind {MAX_BYTES // 1024 // 1024} MB."
        )

    mime, typ = typ_erkennen(inhalt)
    endung = {"PDF": "pdf", "BILD": "bin"}.get(typ, "bin")
    if mime == "image/jpeg":
        endung = "jpg"
    elif mime == "image/png":
        endung = "png"

    return _ablegen(
        db,
        mandant_id=mandant_id,
        inhalt=inhalt,
        mime=mime,
        typ=typ,
        endung=endung,
        dateiname=dateiname,
        jahr=wj,
        erfassungsart=erfassungsart,
        erfasst_von=erfasst_von,
    )


def eigenbeleg_ablegen(
    db: Session,
    *,
    mandant_id: UUID,
    inhalt: bytes,
    dateiname: str,
    wj: int | None = None,
    erfasst_von: UUID | None = None,
) -> BelegInfo:
    """Legt einen SELBST ERZEUGTEN Eigenbeleg (PDF) ab — Typ `EIGENBELEG`.

    Fuer Abschlussbuchungen ohne Zahlungsfluss (S6.13, § 4 Abs. 5 EStG) und
    kuenftig den AfA-Eigenbeleg (S5.5.4): Es gibt keine Rechnung von aussen,
    also erzeugt die App den Beleg selbst. Er bekommt einen eigenen Typ, damit
    ein Pruefer im Archiv sieht, was aus dem System stammt und was hochgeladen
    wurde — der GoBD-Belegbezug bleibt derselbe: Hash, Zeitstempel,
    unveraenderbar.

    Der Inhalt MUSS ein PDF sein. Das ist keine Formalie: Ein Eigenbeleg, den
    niemand oeffnen kann, ist kein Beleg. Geprueft wird an den ersten Bytes,
    nicht am Dateinamen.
    """
    if not inhalt:
        raise BelegFehler("Der erzeugte Eigenbeleg ist leer.")
    if not inhalt.startswith(b"%PDF-"):
        raise BelegFehler("Ein Eigenbeleg muss ein PDF sein.")
    if len(inhalt) > MAX_BYTES:
        raise BelegFehler(
            f"Der Eigenbeleg ist mit {len(inhalt) / 1024 / 1024:.1f} MB zu groß."
        )

    return _ablegen(
        db,
        mandant_id=mandant_id,
        inhalt=inhalt,
        mime="application/pdf",
        typ="EIGENBELEG",
        endung="pdf",
        dateiname=dateiname,
        jahr=wj,
        erfassungsart="EIGENBELEG",
        erfasst_von=erfasst_von,
    )


def abrufen(db: Session, mandant_id: UUID, beleg_id: UUID) -> tuple[bytes, str, str]:
    """Liest einen Beleg und prueft dabei seine Unversehrtheit.

    Stimmt der Hash der gelesenen Datei nicht mehr mit dem gespeicherten
    ueberein, wurde der Objektspeicher manipuliert. Das ist kein Fall fuer eine
    stille Korrektur, sondern muss auffallen.
    """
    zeile = db.execute(
        text(
            "SELECT original_datei, datei_hash, typ FROM beleg"
            " WHERE id = :id AND mandant_id = :m"
        ),
        {"id": beleg_id, "m": mandant_id},
    ).first()
    if not zeile:
        raise BelegFehler("Diesen Beleg gibt es nicht.")
    pfad, erwarteter_hash, typ = zeile

    klient = _minio()
    try:
        antwort = klient.get_object(Bucket=einstellungen().minio_bucket, Key=pfad)
        inhalt = antwort["Body"].read()
    except BotoCoreError as fehler:
        raise ArchivFehler(
            "Das Belegarchiv ist gerade nicht erreichbar. Bitte später noch "
            "einmal versuchen."
        ) from fehler
    except ClientError as fehler:
        raise BelegFehler(
            "Die Belegdatei ist im Archiv nicht auffindbar. Das ist ein "
            "Aufbewahrungsmangel und sollte geprüft werden."
        ) from fehler

    tatsaechlich = hashlib.sha256(inhalt).hexdigest()
    if tatsaechlich != erwarteter_hash:
        raise BelegFehler(
            "Die Prüfsumme des Belegs stimmt nicht mehr. Die Datei im Archiv "
            "wurde nachträglich verändert — bitte umgehend prüfen."
        )

    mime = {"PDF": "application/pdf", "EIGENBELEG": "application/pdf"}.get(
        typ, "application/octet-stream"
    )
    if pfad.endswith(".jpg"):
        mime = "image/jpeg"
    elif pfad.endswith(".png"):
        mime = "image/png"
    return inhalt, mime, typ


def mit_buchung_verknuepfen(db: Session, buchung_id: UUID, beleg_id: UUID) -> None:
    """Haengt einen Beleg an eine bereits erfasste Buchung.

    Geht nur, solange die Buchung noch keinen Beleg hat: Das Feld beleg_id
    liegt auf der unveraenderbaren Tabelle, ein Wechsel waere ein UPDATE und
    wird vom Trigger abgewiesen. In der Praxis wird der Beleg deshalb beim
    Anlegen der Buchung mitgegeben.
    """
    raise BelegFehler(
        "Ein Beleg lässt sich nachträglich nicht anhängen — Buchungen sind "
        "unveränderbar. Bitte den Beleg beim Erfassen der Buchung auswählen."
    )


def belegliste(db: Session, mandant_id: UUID, grenze: int = 50) -> list[dict]:
    zeilen = db.execute(
        text(
            """
            SELECT b.id, b.typ, b.datei_hash, b.zeitstempel_gesehen,
                   (SELECT count(*) FROM buchung bu WHERE bu.beleg_id = b.id) AS verwendungen
              FROM beleg b
             WHERE b.mandant_id = :m
             ORDER BY b.zeitstempel_gesehen DESC
             LIMIT :grenze
            """
        ),
        {"m": mandant_id, "grenze": grenze},
    ).all()
    return [
        {
            "id": str(z[0]),
            "typ": z[1],
            "hash_kurz": z[2][:12],
            "erfasst_am": z[3].isoformat(),
            "verwendungen": z[4],
        }
        for z in zeilen
    ]


# ---------------------------------------------------------------------------
# Einen Fehlupload zuruecknehmen
# ---------------------------------------------------------------------------
# Zwei Wege, weil es zwei verschiedene Lagen sind.
#
# `verwerfen` nimmt den Beleg aus dem Arbeitsvorrat, laesst ihn aber liegen.
# Das ist der Normalfall: Der Beleg ist schon gebucht und taucht trotzdem noch
# als offen auf — oder es ist gar nicht sicher, ob die Datei belanglos ist.
# Im Zweifel wegraeumen, nicht vernichten.
#
# `endgueltig_loeschen` ist fuer den Fall, den man sicher weiss: Das ist kein
# Beleg. Die AGB des Lieferanten statt seiner Rechnung, ein Bild aus der
# Fotomediathek. Dafuer muss der Beleg unbenutzt sein — was daran haengt,
# prueft der Trigger aus Migration 0029, nicht dieser Code.


def verwerfen(
    db: Session,
    *,
    mandant_id: UUID,
    beleg_id: UUID,
    grund: str,
    benutzer_id: UUID | None = None,
    automatisch: bool = False,
) -> None:
    """Nimmt den Beleg aus dem Belegeingang, ohne ihn anzutasten.

    Der Grund ist Pflicht und wird nicht geraten: Ein Beleg, der ohne
    Begruendung aus dem Arbeitsvorrat verschwindet, ist in drei Monaten nicht
    mehr erklaerbar — weder fuer den Nutzer noch fuer einen Pruefer.

    `automatisch`: Die Doppel-Erkennung hat entschieden, nicht ein Mensch
    (DOPPEL-02). Steht im Protokoll; `verworfen_von` bleibt dann leer.
    """
    grund = (grund or "").strip()
    if not grund:
        raise BelegFehler(
            "Bitte kurz angeben, warum dieser Beleg aus dem Eingang soll. "
            "Ohne Grund ist später nicht mehr nachvollziehbar, warum er fehlt."
        )
    if not _gehoert_zum_mandanten(db, mandant_id, beleg_id):
        raise BelegFehler("Diesen Beleg gibt es nicht.")

    db.execute(
        text(
            "INSERT INTO beleg_verworfen (beleg_id, grund, verworfen_von)"
            " VALUES (:b, :g, :u) ON CONFLICT (beleg_id) DO NOTHING"
        ),
        {"b": beleg_id, "g": grund[:500], "u": benutzer_id},
    )
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, 'BELEG_VERWORFEN', 'BELEG', :b, CAST(:p AS JSONB))"
        ),
        {
            "m": mandant_id,
            "u": benutzer_id,
            "b": beleg_id,
            "p": json.dumps(
                {"grund": grund[:500], **({"automatisch": True} if automatisch else {})},
                ensure_ascii=False,
            ),
        },
    )


def verwerfen_zuruecknehmen(
    db: Session, *, mandant_id: UUID, beleg_id: UUID, benutzer_id: UUID | None = None
) -> None:
    """Holt einen verworfenen Beleg in den Eingang zurueck."""
    if not _gehoert_zum_mandanten(db, mandant_id, beleg_id):
        raise BelegFehler("Diesen Beleg gibt es nicht.")
    db.execute(
        text("DELETE FROM beleg_verworfen WHERE beleg_id = :b"), {"b": beleg_id}
    )
    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ, objekt_id)"
            " VALUES (:m, :u, 'BELEG_ZURUECKGEHOLT', 'BELEG', :b)"
        ),
        {"m": mandant_id, "u": benutzer_id, "b": beleg_id},
    )


def endgueltig_loeschen(
    db: Session,
    *,
    mandant_id: UUID,
    beleg_id: UUID,
    grund: str,
    benutzer_id: UUID | None = None,
) -> None:
    """Loescht einen Fehlupload aus Datenbank und Archiv.

    Nur fuer Dateien, die keine Aufzeichnung sind. Ob das so ist, entscheidet
    nicht dieser Code, sondern der Trigger aus Migration 0029: Zeigt eine
    Buchung, ein Anlagegut, eine Abschlussbuchung, ein AfA-Lauf oder eine
    E-Rechnung auf den Beleg, weist die Datenbank das DELETE ab. Die Pruefung
    hier davor waere eine zweite Kopie derselben Regel — und die Kopie im
    Code ist die, die als erste veraltet.

    **Der Protokolleintrag steht vor dem Loeschen, nicht danach.** Nicht aus
    Vorsicht gegen einen Absturz — beides laeuft in einer Transaktion —,
    sondern weil er die Angaben braucht, die es danach nicht mehr gibt: Hash,
    Dateiname und Typ stehen nur in der Zeile, die gleich faellt. Dass eine
    Datei da war und fortgenommen wurde, muss nachvollziehbar bleiben; sonst
    waere „ich habe die Rechnung nie bekommen" von „ich habe sie geloescht"
    nicht zu unterscheiden. `audit_log` ist unveraenderbar, der Eintrag
    ueberlebt die Datei.

    Aus dem Archiv wird **nach** der Datenbank geloescht. Andersherum bliebe
    bei einem Rollback eine Belegzeile ohne Datei zurueck — und das ist ein
    Aufbewahrungsmangel, waehrend eine Datei ohne Zeile nur Ballast ist.
    """
    grund = (grund or "").strip()
    if not grund:
        raise BelegFehler(
            "Bitte kurz angeben, warum diese Datei gelöscht werden soll. Das "
            "Löschen wird protokolliert, und der Grund gehört dazu."
        )

    # Der Trigger sieht nur festgeschriebene Buchungen. Eine, die gerade
    # entsteht, muss erst fertig werden, sonst stuende sie danach ohne Beleg da
    # (AUDIT-01). Das Gegenstueck steht in `buchen._beleg_pruefen`.
    sperre.beleg_loeschen(db, beleg_id)
    zeile = db.execute(
        text(
            "SELECT original_datei, datei_hash, typ FROM beleg"
            " WHERE id = :id AND mandant_id = :m"
        ),
        {"id": beleg_id, "m": mandant_id},
    ).first()
    if not zeile:
        raise BelegFehler("Diesen Beleg gibt es nicht.")
    pfad, datei_hash, typ = zeile

    db.execute(
        text(
            "INSERT INTO audit_log (mandant_id, user_id, aktion, objekt_typ,"
            " objekt_id, payload)"
            " VALUES (:m, :u, 'BELEG_GELOESCHT', 'BELEG', :b, CAST(:p AS JSONB))"
        ),
        {
            "m": mandant_id,
            "u": benutzer_id,
            "b": beleg_id,
            "p": json.dumps(
                {
                    "grund": grund[:500],
                    "datei_hash": datei_hash,
                    "objektpfad": pfad,
                    "typ": typ,
                },
                ensure_ascii=False,
            ),
        },
    )

    try:
        db.execute(
            text("DELETE FROM beleg WHERE id = :id AND mandant_id = :m"),
            {"id": beleg_id, "m": mandant_id},
        )
        db.flush()
    except IntegrityError as fehler:
        db.rollback()
        # Die Meldung des Triggers sagt bereits, woran es liegt, und ist fuer
        # den Nutzer geschrieben. Sie wird durchgereicht statt ersetzt.
        raise BelegFehler(_trigger_meldung(fehler)) from fehler

    # Erst jetzt das Archiv. Schlaegt es fehl, faellt die Transaktion mit —
    # die Belegzeile bleibt, und das ist die richtige Richtung.
    klient = _minio()
    try:
        klient.delete_object(Bucket=einstellungen().minio_bucket, Key=pfad)
    except (BotoCoreError, ClientError) as fehler:
        raise ArchivFehler(
            "Das Belegarchiv ist gerade nicht erreichbar. Es wurde nichts "
            "gelöscht — bitte später noch einmal versuchen."
        ) from fehler


def _gehoert_zum_mandanten(db: Session, mandant_id: UUID, beleg_id: UUID) -> bool:
    return (
        db.execute(
            text("SELECT 1 FROM beleg WHERE id = :id AND mandant_id = :m"),
            {"id": beleg_id, "m": mandant_id},
        ).scalar()
        is not None
    )


def _trigger_meldung(fehler: Exception) -> str:
    """Holt den Satz aus der Datenbankmeldung, der fuer den Nutzer gedacht ist.

    Die Trigger aus 0029 formulieren ihre Ablehnung bewusst in ganzen Saetzen
    („Dieser Beleg gehoert zu einer Buchung und ist aufzubewahren …"). Sie
    hier durch einen eigenen Text zu ersetzen, hiesse dieselbe Regel ein
    zweites Mal zu formulieren.
    """
    roh = str(getattr(fehler, "orig", fehler))
    for zeile in roh.splitlines():
        zeile = zeile.strip()
        if zeile and not zeile.startswith(("CONTEXT", "DETAIL", "HINT", "[SQL")):
            return zeile
    return "Dieser Beleg lässt sich nicht löschen."

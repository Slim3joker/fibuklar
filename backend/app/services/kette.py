"""Hash-Verkettung der Buchungen — Serialisierung, Schreiber, Prüfer.

Jede Buchung trägt den Hash ihrer Vorgängerin. Rechtlicher Hintergrund:
§ 146 Abs. 4 AO (der ursprüngliche Inhalt muss feststellbar bleiben) und
§ 158 AO (Beweiskraft der Buchführung). Die Vorgabe steht in
`docs/SECURITY.md`, Kapitel „Unveränderbarkeit".

WAS DIESE KETTE LEISTET — und was nicht

Unvollständige und versehentliche Änderungen an bereits gebuchten Vorgängen
werden erkennbar: Fehlbedienung, ein halb durchgelaufenes Skript, ein
Wiederherstellungsfehler, ein Zugang ohne Zeit. **Wer Schreibrechte auf die
Datenbank hat, kann die Kette neu berechnen**; das zeigt erst ein außerhalb der
Datenbank verwahrter Ketten-Kopf, und den gibt es noch nicht (`SECURITY.md`
§ „Externer Anker": kein Object-Lock, kein Mailversand, kein Journal).

Der schwächere Satz „wirkt gegen einen Angreifer mit Datenbankzugang" wäre
schon zu viel: Wer eine Zeile überhaupt ändern kann, muss vorher den Trigger
als Tabelleneigentümer abschalten — dieselbe Rolle, die den Hash in Sekunden
neu rechnet. Und die Anwendung verbindet heute genau als diese Eigentümerin
(Befund B-08, offen).

Was die Kette **heute schon** schließt, und das ist kein Sicherheitsgefühl:
`trg_position_unveraenderbar` ist `BEFORE UPDATE OR DELETE`, INSERT auf
`buchungsposition` ist also erlaubt, und `trg_buchung_ausgeglichen` prüft nur
Soll gleich Haben. Ein ausgeglichenes Positionspaar ließe sich an eine zehn
Jahre alte Buchung anhängen — es veränderte Kontensummen, EÜR und UStVA, und
nichts bemerkte es. Weil der Hash die Positionen **und ihre Anzahl** abdeckt,
fällt das auf.

ACHTUNG, ANDERER BAUTYP ALS DIE ÜBRIGEN HASHES IM PROJEKT

Dieser Hash beschreibt eine **rekonstruierte Darstellung** der Zeile, nicht
die gespeicherten Bytes. `beleg.datei_hash` (`belege.py`) und der XML-Hash der
E-Rechnung hashen dagegen den Dateiinhalt selbst — `docs/E_RECHNUNG.md` § 181
schreibt das dort aus gutem Grund vor. Wer diese Funktion für denselben Bautyp
hält und sie „vereinfacht", zerstört jede bereits geschriebene Kette.

DAS FORMAT IST EINMALIG

Die Serialisierung heißt **FIBU-KETTE-1** und steht als Wert in `hash_algo`
jeder verketteten Zeile. Ändert sich auch nur eine Regel, bekommt sie einen
neuen Namen — der Wert „SHA-256" allein wäre kein Versionsmechanismus, weil er
nur die Hashfunktion benennt, nicht die Regeln darunter. Bereits geschriebene
Zeilen sind unveränderbar; ein nachträglich korrigiertes Format machte sie
dauerhaft nicht mehr nachrechenbar. `test_kette.py` friert den Testvektor
deshalb als Literal ein.
"""
from __future__ import annotations

import hashlib
import uuid as uuid_modul
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

FASSUNG = "SHA-256/kette-1"

# Der Anker des Startwerts. Nur hier, nie irgendwo abgeschrieben.
_STARTMARKE = "fibuklar-kette-1"


class KettenFehler(ValueError):
    """Die Kette lässt sich nicht fortschreiben."""


class NichtKodierbar(ValueError):
    """Ein Wert lässt sich nicht verlustfrei in den Hash-Strom schreiben.

    Wird geworfen, statt zu runden oder zu raten. Ein still gerundeter Wert
    ergäbe einen Hash, den die gespeicherte Zeile nie trägt — und weil
    `buchung` unveränderbar ist, wäre diese Zeile nie reparierbar und der
    Prüfbericht meldete dauerhaft eine Manipulation, die nie stattfand.
    """


# ---------------------------------------------------------------------------
# Kodierung eines einzelnen Feldes
# ---------------------------------------------------------------------------
def _feld(tag: str, nutzlast: bytes) -> bytes:
    """FELD := TAG ‖ LÄNGE ‖ ':' ‖ NUTZLAST

    Die LÄNGE zählt **Bytes**, nicht Zeichen, und steht dezimal ohne führende
    Nullen davor. Der Leser liest die Länge und danach genau so viele Bytes; er
    sucht nie nach einem Zeichen im Wert. Damit ist die Kodierung präfixfrei
    und die Feldgrenze nicht verschiebbar.

    Das ist der Unterschied zu `bank._vergleichswert`, das mit `"|".join(...)`
    arbeitet: `buchungstext` und `kursquelle` sind freier Text, ein Nutzer kann
    dort jedes Trennzeichen hineinschreiben. Mit einem Join ließen sich zwei
    verschiedene Buchungen auf dieselbe Bytefolge abbilden.
    """
    return tag.encode("ascii") + str(len(nutzlast)).encode("ascii") + b":" + nutzlast


def kodiere(typ: str, wert: Any) -> bytes:
    """Ein Feld nach FIBU-KETTE-1.

    Der Typ ist einstellig (`n s c i u t z`) oder ein Dezimaltyp mit Skala
    (`d2`, `d6`). Die Skala steht **nicht** im Strom — ein zweistelliger Tag
    ergäbe Bytefolgen wie ``d68:1.000000``, die ein Nachbauer als Tag ``d`` mit
    Länge 68 läse.
    """
    # NULL wird ausschliesslich mit `is None` erkannt. `or ""` und jede
    # Wahrheitspruefung waeren falsch: Decimal("0.00") ist falsy, und
    # steuerlogik schreibt genau diese 0.00 neben ein echtes NULL. "n0:",
    # "s0:" und "d4:0.00" sind drei sichtbar verschiedene Felder.
    if wert is None:
        return _feld("n", b"")

    if typ == "s":
        # TEXT und VARCHAR: unveraendert, keine Normalisierung, kein strip.
        # Der Serialisierer beschreibt die Bytes, die in der Zeile stehen.
        # Wuerde er NFC-normalisieren, waere die Kette blind gegen ein
        # NFD/NFC-Umschreiben jedes Textfeldes. Die Normalisierung gehoert in
        # den Schreibpfad, siehe `text_normalisieren`.
        if not isinstance(wert, str):
            raise NichtKodierbar(f"Typ s erwartet str, bekam {type(wert).__name__}")
        return _feld("s", wert.encode("utf-8"))

    if typ == "c":
        # CHAR(n) ist blank-padded: 'EUR' aus CHAR(3) kommt als 'EUR' zurueck,
        # ein leerer Wert als n Leerzeichen. Der Typ kann zwei Werte, die sich
        # nur in nachlaufenden Leerzeichen unterscheiden, gar nicht halten —
        # das Trimmen ist deshalb verlustfrei und macht Schreiber und Leser
        # gleich.
        if not isinstance(wert, str):
            raise NichtKodierbar(f"Typ c erwartet str, bekam {type(wert).__name__}")
        return _feld("c", wert.rstrip(" ").encode("utf-8"))

    if typ == "i":
        # bool ist Unterklasse von int und wuerde als "True"/"False" gar nicht
        # erst ankommen — abgewiesen, damit es nie unbemerkt zu 1/0 wird.
        if isinstance(wert, bool) or not isinstance(wert, int):
            raise NichtKodierbar(f"Typ i erwartet int, bekam {type(wert).__name__}")
        return _feld("i", str(wert).encode("ascii"))

    if typ.startswith("d"):
        return _feld("d", _dezimal(wert, int(typ[1:])))

    if typ == "u":
        # str() einer UUID ist bereits klein und mit Bindestrichen; der Umweg
        # ueber uuid.UUID() erzwingt dieselbe Form auch fuer eine Zeichenkette,
        # die ein Aufrufer gross uebergibt. Nie .hex, nie .bytes.
        return _feld("u", str(uuid_modul.UUID(str(wert))).encode("ascii"))

    if typ == "t":
        # `type(...) is date`, NICHT isinstance: datetime ist Unterklasse von
        # date und lieferte 19 statt 10 Bytes. Ein datetime an einer
        # Datumsspalte muss werfen, nicht durchlaufen.
        if type(wert) is not date:
            raise NichtKodierbar(
                f"Typ t erwartet genau date, bekam {type(wert).__name__}"
            )
        return _feld("t", wert.isoformat().encode("ascii"))

    if typ == "z":
        return _feld("z", _zeitstempel(wert))

    raise NichtKodierbar(f"Unbekannter Typ {typ!r}")


def _dezimal(wert: Any, skala: int) -> bytes:
    """NUMERIC mit fester Skala — verweigert, statt zu runden.

    Das ist die wichtigste Regel des ganzen Moduls. `format(Decimal, '.2f')`
    und ein `quantize` ohne Inexact-Falle runden **still**, und zwar anders als
    PostgreSQL. Gemessen gegen die Datenbank des Projekts:

        '11.905'::numeric(15,2)          -> 11.91
        format(Decimal('11.905'), '.2f') -> '11.90'

    Der Schreiber hashte dann einen Wert, den die Zeile nie getragen hat.
    Zusätzlich hängt `format(Decimal, '.Nf')` am thread-lokalen
    Decimal-Kontext — derselbe Wert ergäbe je nach Prozesszustand zwei
    verschiedene Bytefolgen.

    Mit der Verweigerung wird aus dem stillen, unheilbaren Darstellungsfehler
    ein lauter Schreibfehler **vor** dem INSERT.
    """
    if not isinstance(wert, Decimal):
        raise NichtKodierbar(f"Typ d erwartet Decimal, bekam {type(wert).__name__}")
    # Die Inexact-Falle allein reicht nicht: quantize(NaN) liefert
    # stillschweigend NaN zurueck, ohne zu werfen.
    if not wert.is_finite():
        raise NichtKodierbar(f"NaN und Infinity sind nicht kodierbar: {wert!r}")
    try:
        genau = wert.quantize(
            Decimal(1).scaleb(-skala),
            context=Context(traps=[Inexact, InvalidOperation, Overflow]),
        )
    except Exception as fehler:
        raise NichtKodierbar(
            f"{wert!r} passt nicht verlustfrei auf {skala} Nachkommastellen. "
            "Der Wert würde beim Speichern gerundet und der Hash wäre danach "
            "nicht mehr nachrechenbar."
        ) from fehler
    # Negative Null: Python schreibt '-0.00', PostgreSQL speichert '0.00'.
    # Ohne diese Zeile waeren Schreiber und Pruefer sich uneins.
    if genau == 0:
        genau = abs(genau)
    return format(genau, "f").encode("ascii")


def _zeitstempel(wert: Any) -> bytes:
    """TIMESTAMPTZ als feste 32-Byte-Form ``YYYY-MM-DDTHH:MM:SS.ffffff+00:00``.

    Drei Zwänge, jeder gegen einen gemessenen Fehler:

    * **aware verlangt.** `astimezone` nimmt für einen naiven Wert
      stillschweigend die Zeitzone des *Prozesses* an. Derselbe Wert ergäbe auf
      dem Entwicklungsrechner und auf einem UTC-Server zwei verschiedene
      Hashes — genau der Fall des quartalsweisen Nachrechnens auf einem
      frischen Server (`SECURITY.md` § Restore-Test).
    * **astimezone(utc) zwingend**, weil die Sitzungszeitzone Europe/Berlin
      ist. Damit ist die Serialisierung von der Verbindungszeitzone
      unabhängig; ein `SET TIME ZONE` in `db.py` wird ausdrücklich nicht
      eingebaut.
    * **timespec zwingend**, weil `isoformat()` den Bruchteil weglässt, wenn er
      zufällig 0 ist — 26 statt 32 Bytes.
    """
    if not isinstance(wert, datetime):
        raise NichtKodierbar(f"Typ z erwartet datetime, bekam {type(wert).__name__}")
    if wert.tzinfo is None or wert.utcoffset() is None:
        raise NichtKodierbar(
            "Typ z erwartet einen zeitzonenbehafteten Zeitstempel. Ein naiver "
            "Wert bekäme die Zeitzone des Prozesses und wäre auf einem anderen "
            "Rechner ein anderer Hash."
        )
    return (
        wert.astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
        .encode("ascii")
    )


# ---------------------------------------------------------------------------
# Feldlisten — je Fassung eine, damit eine spätere Fassung koexistieren kann
# ---------------------------------------------------------------------------
# Alle Spalten von `buchung` in Schemareihenfolge, abzüglich vier Ausnahmen:
#
#   hash_prev  steht als erstes Feld VOR dem Kopf (Formel SECURITY.md), nicht
#              doppelt.
#   hash       ist das Ergebnis selbst.
#   id         ist ein Datenbank-Surrogat; die Identität der Zeile trägt
#              UNIQUE (wj_id, beleg_nr), und beide Felder stehen im Hash.
#   created_ip ist INET, und dafür gibt es keinen sicheren Serialisierer:
#              `host()` wirft die Netzmaske weg, sodass '10.0.0.1' und
#              '10.0.0.1/8' — zwei verschiedene gespeicherte Werte — dieselbe
#              Bytefolge ergäben. Das ist eine echte Kollision, aus der Ferne
#              auslösbar. Es ist die größte bewusste Abweichung von
#              „Buchungskopf" und in KORREKTUREN.md als KETTE-01 vermerkt.
KOPF_FELDER: tuple[tuple[str, str], ...] = (
    ("mandant_id", "u"),
    ("wj_id", "u"),
    ("beleg_nr", "i"),
    ("buchungsdatum", "t"),
    ("belegdatum", "t"),
    ("leistungsdatum", "t"),
    ("ust_periode", "c"),
    ("wirtschaftliche_zuordnung_wj_id", "u"),
    ("buchungstext", "s"),
    ("waehrung", "c"),
    ("betrag_waehrung", "d2"),
    ("umrechnungskurs", "d6"),
    ("kursdatum", "t"),
    ("kursquelle", "s"),
    ("beleg_id", "u"),
    ("stornobuchung_von_id", "u"),
    ("erfasst_am", "z"),
    ("created_at", "z"),
    ("created_by", "u"),
    ("hash_algo", "s"),
    ("kette_seq", "i"),
)

# Alle Spalten von `buchungsposition` ohne id (Surrogat, durch
# UNIQUE (buchung_id, position_nr) redundant) und buchung_id (durch die
# Einbettung bestimmt).
POSITION_FELDER: tuple[tuple[str, str], ...] = (
    ("position_nr", "i"),
    ("konto_nr", "s"),  # VARCHAR(10) — KEIN rstrip
    ("soll_haben", "c"),
    ("betrag", "d2"),
    ("steuerschluessel", "s"),
    ("steuersatz", "d2"),
    ("steuerbetrag", "d2"),
    ("oss_land_code", "c"),
    ("hint_regel_id", "u"),
)

FELDLISTEN: dict[str, tuple[tuple, tuple]] = {
    FASSUNG: (KOPF_FELDER, POSITION_FELDER),
}


# ---------------------------------------------------------------------------
# Serialisierung und Hash
# ---------------------------------------------------------------------------
def text_normalisieren(roh: str, grenze: int = 500) -> str:
    """Freitext, wie er in die Zeile UND in den Hash geht.

    NFC **vor** dem Schnitt: Die Kürzung zählt Codepoints, und NFD schneidet an
    anderer Stelle als NFC. PostgreSQL normalisiert nicht von sich aus
    (`KORREKTUREN.md` verwirft die gegenteilige Behauptung ausdrücklich) —
    deshalb normalisiert der Schreiber, und genau dieselbe Variable geht in
    beide Verwendungen.
    """
    import unicodedata

    return unicodedata.normalize("NFC", roh).strip()[:grenze]


def startwert(mandant_id: UUID | str, wj_id: UUID | str) -> str:
    """Der `hash_prev` der ersten Buchung einer Kette.

    An den Kettenkontext gebunden, damit der Anfang einer Kette nicht an eine
    andere angestückelt werden kann und damit der Prüfer den Kettenanfang
    **nachrechnen** statt nur vergleichen kann.

    Ausdrücklich nicht NULL und nicht der Leerstring: `hash_prev` ist CHAR(64)
    und blank-padded. Wer '' schreibt, hasht '' und liest später 64
    Leerzeichen, während `length()` ihm 0 meldet.
    """
    strom = (
        kodiere("s", _STARTMARKE)
        + kodiere("u", mandant_id)
        + kodiere("u", wj_id)
    )
    return hashlib.sha256(strom).hexdigest()


def serialisiere(
    hash_prev: str, kopf: dict, positionen: list[dict], fassung: str = FASSUNG
) -> bytes:
    """Der Bytestrom, über den gehasht wird.

    Die Anzahl der Positionen steht **vor** ihnen: sonst ließe sich eine
    Position anhängen, ohne dass die Kodierung es sieht — und das Anhängen ist
    möglich, weil `trg_position_unveraenderbar` nur UPDATE und DELETE sperrt.

    Sortiert wird **numerisch** nach `position_nr`. Die Schnittstelle lässt 100
    Erfassungszeilen zu; textuell stünde 10 vor 2.
    """
    if fassung not in FELDLISTEN:
        raise KettenFehler(f"Unbekannte Kettenfassung {fassung!r}")
    kopf_felder, positions_felder = FELDLISTEN[fassung]

    strom = kodiere("s", hash_prev)
    for name, typ in kopf_felder:
        strom += kodiere(typ, kopf[name])
    strom += kodiere("i", len(positionen))
    for p in sorted(positionen, key=lambda p: int(p["position_nr"])):
        for name, typ in positions_felder:
            strom += kodiere(typ, p[name])
    return strom


def buchung_hash(
    hash_prev: str, kopf: dict, positionen: list[dict], fassung: str = FASSUNG
) -> str:
    return hashlib.sha256(
        serialisiere(hash_prev, kopf, positionen, fassung)
    ).hexdigest()


# ---------------------------------------------------------------------------
# Schreiber
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Kettenplatz:
    kette_seq: int
    hash_prev: str


def kette_vorbereiten(db: Session, *, mandant_id: UUID, wj_id: UUID) -> Kettenplatz:
    """Den nächsten Platz in der Kette belegen und den Vorgänger lesen.

    REIHENFOLGE: Diese Funktion wird **nach** der Belegnummer aufgerufen —
    erst `art='BELEG'`, dann `art='KETTE'`. Zwei Zeilen in fester Ordnung; bei
    umgekehrter Reihenfolge in einem der beiden Schreibpfade entstünde ein
    Deadlock.

    Die Sperre auf der Zählerzeile hält bis zum COMMIT. Weil Kettenumfang und
    Sperrumfang deckungsgleich sind — beide (mandant_id, wj_id), verbunden über
    `nummernkreis.wj_id` —, braucht es keinen zweiten Sperrmechanismus. Bei
    einer Kette *je Mandant* wäre das anders: Zwei gleichzeitige Buchungen
    desselben Mandanten in verschiedenen Wirtschaftsjahren sperrten
    verschiedene Zeilen, läsen denselben letzten Hash und erzeugten eine stille
    Gabelung.

    Der Vorgänger wird über `ORDER BY kette_seq DESC LIMIT 1` gelesen,
    ausdrücklich **nicht** über `kette_seq = :seq - 1`: Der exakte Zugriff
    setzte Dichtheit voraus, und eine einzige Lücke blockierte die Buchführung
    dieses Mandanten dauerhaft, ohne Reparaturweg. Dichtheit ist deshalb eine
    Prüfaussage des Berichts, keine Vorbedingung des Buchens.
    """
    kette_seq = db.execute(
        text(
            "UPDATE nummernkreis SET naechste_nr = naechste_nr + 1"
            " WHERE wj_id = :wj AND art = 'KETTE' RETURNING naechste_nr - 1"
        ),
        {"wj": wj_id},
    ).scalar()
    if kette_seq is None:
        raise KettenFehler(
            "Für dieses Wirtschaftsjahr ist kein Kettenzähler angelegt. "
            "Ohne ihn lässt sich die Buchung nicht in die Hash-Kette einreihen."
        )

    vorgaenger = db.execute(
        text(
            "SELECT hash FROM buchung"
            " WHERE mandant_id = :m AND wj_id = :wj AND kette_seq IS NOT NULL"
            " ORDER BY kette_seq DESC LIMIT 1"
        ),
        {"m": mandant_id, "wj": wj_id},
    ).scalar()

    if vorgaenger is None:
        if kette_seq != 1:
            raise KettenFehler(
                f"Der Kettenzähler steht auf {kette_seq}, es gibt aber keine "
                "verkettete Buchung. Zähler und Zeilen widersprechen sich — "
                "hier wurde nachträglich eingegriffen."
            )
        return Kettenplatz(kette_seq=1, hash_prev=startwert(mandant_id, wj_id))

    return Kettenplatz(kette_seq=kette_seq, hash_prev=vorgaenger.strip())


# ---------------------------------------------------------------------------
# Prüfer
# ---------------------------------------------------------------------------
# Die Spaltenlisten der Leseabfragen werden aus KOPF_FELDER bzw.
# POSITION_FELDER abgeleitet, nicht danebengeschrieben: Wer ein Feld in den
# Hash aufnimmt und hier zu ergänzen vergisst, bekäme einen Prüfer, der eine
# heile Kette für gebrochen hält.
_KOPF_SPALTEN = ", ".join(name for name, _ in KOPF_FELDER)
_POSITION_SPALTEN = ", ".join(name for name, _ in POSITION_FELDER)

_SCHWERE_BEFUNDE = frozenset(
    {"hash_falsch", "vorgaenger_falsch", "startwert_falsch", "algorithmus_unbekannt"}
)


def kette_zustand(db: Session, mandant_id: UUID) -> dict:
    """Die billige Auskunft für die Journalzeile — ohne jeden Rehash.

    Zählt nur. Der vollständige Nachweis kostet je Buchung eine Serialisierung
    und gehört deshalb hinter einen eigenen Aufruf.
    """
    zeile = db.execute(
        text(
            "SELECT count(*) FILTER (WHERE kette_seq IS NOT NULL),"
            "       count(*) FILTER (WHERE kette_seq IS NULL),"
            "       min(beleg_nr) FILTER (WHERE kette_seq = 1)"
            "  FROM buchung WHERE mandant_id = :m"
        ),
        {"m": mandant_id},
    ).one()
    return {
        "verkettet": zeile[0],
        "ohne_kette": zeile[1],
        "erste_beleg_nr": zeile[2],
        "begonnen": zeile[0] > 0,
    }


def kette_pruefen(db: Session, mandant_id: UUID, jahr: int | None = None) -> dict:
    """Die Kette nachrechnen — je (Mandant, Wirtschaftsjahr) eine.

    Der Bericht unterscheidet drei Klassen von Zeilen, und die erste ist der
    Grund, warum er nicht einfach „in Ordnung" sagen darf:

    (a) ohne Kette, Belegnummer **vor** dem Kettenanfang — vor Beginn der Kette
        erfasst. Keine Beanstandung, aber in JEDER Antwort mit Zahl
        ausgewiesen, auch in der guten. Ein Bericht, der nur die verketteten
        Zeilen kennt und „in Ordnung" meldet, wäre wörtlich das Fehlermuster,
        das dieses Modul beseitigen soll.
    (b) ohne Kette, Belegnummer **nach** dem Kettenanfang — Beanstandung. Das
        ist der Rückfall-Detektor: Ein künftiger Schreibpfad, der den Hash
        vergisst, zieht seine Belegnummer aus dem Zähler und liegt damit
        zwangsläufig über dem Anfang.
    (c) verkettet — nachgerechnet.

    Die Grenze der Konstruktion, benannt statt verschwiegen: Wer
    Datenbank-Schreibrechte hat, kann eine hashlose Zeile mit einer von Hand
    gesetzten Belegnummer in eine LÜCKE unterhalb des Kettenanfangs legen; sie
    fiele dann in Klasse (a) und würde nur mitgezählt.
    """
    ketten_ids = db.execute(
        text(
            # Der CAST ist noetig: Ohne ihn kann PostgreSQL den Typ des
            # Parameters in `:j IS NULL` nicht bestimmen und lehnt die Abfrage
            # als mehrdeutig ab.
            "SELECT id, jahr FROM wirtschaftsjahr"
            " WHERE mandant_id = :m"
            "   AND (CAST(:j AS INTEGER) IS NULL OR jahr = CAST(:j AS INTEGER))"
            " ORDER BY jahr"
        ),
        {"m": mandant_id, "j": jahr},
    ).all()

    ketten = [
        _eine_kette_pruefen(db, mandant_id, wj_id, wj_jahr)
        for wj_id, wj_jahr in ketten_ids
    ]

    if not ketten or all(k["status"] == "nicht_begonnen" for k in ketten):
        gesamt = "nicht_begonnen"
    elif any(k["status"] == "gebrochen" for k in ketten):
        gesamt = "gebrochen"
    elif any(k["status"] == "unvollstaendig" for k in ketten):
        gesamt = "unvollstaendig"
    else:
        gesamt = "in_ordnung"

    return {
        "status": gesamt,
        "ketten": ketten,
        # Der Vorbehalt steht in der ANTWORT, nicht im Frontend — damit er in
        # genau dem Papier steht, das eine Prüferin vorgelegt bekommt.
        "verankerung": {
            "extern": False,
            "hinweis": (
                "Ohne extern verwahrten Ketten-Kopf beweist die Kette nur "
                "interne Konsistenz. Wer Schreibrechte auf die Datenbank hat, "
                "kann sie neu berechnen (docs/SECURITY.md, Kapitel "
                "Unveränderbarkeit)."
            ),
        },
    }


def _jahr_ohne_kette(db: Session, mandant_id: UUID, wj_id: UUID, jahr: int) -> dict:
    """Ein Jahr ohne eine einzige verkettete Zeile.

    „Noch nicht begonnen" ist der haeufige und harmlose Fall. Es ist aber auch
    das Bild eines Jahres, dessen Buchungen VERSCHWUNDEN sind — und frueher
    sagte der Bericht in beiden Faellen dasselbe (AUDIT-01). Zwei Zeugen
    unterscheiden sie:

    - der Zaehler: Er steht nur dann ueber 1, wenn Plaetze vergeben wurden;
    - die Zeit: Seit der Mandant ueberhaupt eine Kette fuehrt, schreibt jeder
      Weg verkettet. Eine spaeter angelegte Zeile ohne Kette ist derselbe
      Rueckfall wie Klasse (b) — ohne Kettenanfang im selben Jahr, an dem man
      die Belegnummer messen koennte.
    """
    befunde: list[dict] = []

    spaeter = db.execute(
        text(
            "SELECT id, beleg_nr FROM buchung"
            " WHERE mandant_id = :m AND wj_id = :wj"
            "   AND created_at > (SELECT min(created_at) FROM buchung"
            "                      WHERE mandant_id = :m AND kette_seq IS NOT NULL)"
            " ORDER BY beleg_nr"
        ),
        {"m": mandant_id, "wj": wj_id},
    ).all()
    for n in spaeter:
        befunde.append(
            {"art": "zeile_ohne_kette", "buchung_id": str(n[0]), "beleg_nr": n[1]}
        )

    vergeben = db.execute(
        text("SELECT naechste_nr FROM nummernkreis WHERE wj_id = :wj AND art = 'KETTE'"),
        {"wj": wj_id},
    ).scalar()
    if vergeben is not None and vergeben != 1:
        befunde.append({"art": "abgeschnitten", "erwartet": vergeben - 1, "vorgefunden": 0})

    gesamt = db.execute(
        text("SELECT count(*) FROM buchung WHERE mandant_id = :m AND wj_id = :wj"),
        {"m": mandant_id, "wj": wj_id},
    ).scalar_one()
    return {
        "jahr": jahr,
        "status": "unvollstaendig" if befunde else "nicht_begonnen",
        "geprueft": 0,
        "erste_beleg_nr": None,
        "ohne_kette_vor_beginn": gesamt - len(spaeter),
        "befunde": befunde,
    }


def _eine_kette_pruefen(db: Session, mandant_id: UUID, wj_id: UUID, jahr: int) -> dict:
    zeilen = (
        db.execute(
            text(
                f"SELECT id, {_KOPF_SPALTEN}, hash, hash_prev FROM buchung"
                " WHERE mandant_id = :m AND wj_id = :wj AND kette_seq IS NOT NULL"
                " ORDER BY kette_seq"
            ),
            {"m": mandant_id, "wj": wj_id},
        )
        .mappings()
        .all()
    )

    if not zeilen:
        return _jahr_ohne_kette(db, mandant_id, wj_id, jahr)

    befunde: list[dict] = []
    erste_beleg_nr = zeilen[0]["beleg_nr"]
    erwartet_prev = startwert(mandant_id, wj_id)
    erwartete_seq = 1

    for z in zeilen:
        fassung = (z["hash_algo"] or "").strip()
        if fassung not in FELDLISTEN:
            befunde.append(
                {
                    "art": "algorithmus_unbekannt",
                    "kette_seq": z["kette_seq"],
                    "buchung_id": str(z["id"]),
                    "vorgefunden": fassung,
                }
            )
            break

        if z["kette_seq"] != erwartete_seq:
            befunde.append(
                {
                    "art": "luecke",
                    "kette_seq": z["kette_seq"],
                    "buchung_id": str(z["id"]),
                    "erwartet": erwartete_seq,
                    "vorgefunden": z["kette_seq"],
                }
            )
            erwartete_seq = z["kette_seq"]

        gespeichert_prev = (z["hash_prev"] or "").strip()
        if gespeichert_prev != erwartet_prev:
            befunde.append(
                {
                    "art": (
                        "startwert_falsch"
                        if z["kette_seq"] == 1
                        else "vorgaenger_falsch"
                    ),
                    "kette_seq": z["kette_seq"],
                    "buchung_id": str(z["id"]),
                    "erwartet": erwartet_prev,
                    "vorgefunden": gespeichert_prev,
                }
            )
            break

        positionen = (
            db.execute(
                text(
                    f"SELECT {_POSITION_SPALTEN} FROM buchungsposition"
                    " WHERE buchung_id = :b ORDER BY position_nr"
                ),
                {"b": z["id"]},
            )
            .mappings()
            .all()
        )

        kopf = {name: z[name] for name, _ in KOPF_FELDER}
        kopf["hash_algo"] = fassung
        nachgerechnet = buchung_hash(
            gespeichert_prev, kopf, [dict(p) for p in positionen], fassung
        )
        gespeichert = (z["hash"] or "").strip()
        if nachgerechnet != gespeichert:
            befunde.append(
                {
                    "art": "hash_falsch",
                    "kette_seq": z["kette_seq"],
                    "buchung_id": str(z["id"]),
                    "beleg_nr": z["beleg_nr"],
                    "erwartet": nachgerechnet,
                    "vorgefunden": gespeichert,
                }
            )
            break

        erwartet_prev = gespeichert
        erwartete_seq += 1

    # Klasse (b): kettenlose Zeile NACH dem Kettenanfang.
    for n in db.execute(
        text(
            "SELECT id, beleg_nr FROM buchung"
            " WHERE mandant_id = :m AND wj_id = :wj AND kette_seq IS NULL"
            "   AND beleg_nr > :b1 ORDER BY beleg_nr"
        ),
        {"m": mandant_id, "wj": wj_id, "b1": erste_beleg_nr},
    ).all():
        befunde.append(
            {"art": "zeile_ohne_kette", "buchung_id": str(n[0]), "beleg_nr": n[1]}
        )

    # Am ENDE abgeschnitten. Ohne diese Prüfung ließe sich die Kettenspitze
    # kappen, und alles Verbliebene rechnete sauber durch — der Zähler ist der
    # einzige Zeuge dafür, wie viele Plätze vergeben wurden.
    vergeben = db.execute(
        text("SELECT naechste_nr FROM nummernkreis WHERE wj_id = :wj AND art = 'KETTE'"),
        {"wj": wj_id},
    ).scalar()
    if vergeben is not None and zeilen[-1]["kette_seq"] + 1 != vergeben:
        befunde.append(
            {
                "art": "abgeschnitten",
                "erwartet": vergeben - 1,
                "vorgefunden": zeilen[-1]["kette_seq"],
            }
        )

    ohne_vorher = db.execute(
        text(
            "SELECT count(*) FROM buchung WHERE mandant_id = :m AND wj_id = :wj"
            "   AND kette_seq IS NULL AND beleg_nr < :b1"
        ),
        {"m": mandant_id, "wj": wj_id, "b1": erste_beleg_nr},
    ).scalar_one()

    if any(b["art"] in _SCHWERE_BEFUNDE for b in befunde):
        status = "gebrochen"
    elif befunde:
        status = "unvollstaendig"
    else:
        status = "in_ordnung"

    return {
        "jahr": jahr,
        "status": status,
        "geprueft": len(zeilen),
        "erste_beleg_nr": erste_beleg_nr,
        "ohne_kette_vor_beginn": ohne_vorher,
        "befunde": befunde,
    }

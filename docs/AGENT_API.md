# Agent-Schnittstelle `/api/agent`

Stand 22.10.2026. Block C des Belegwegs Gmail → Paperless → fibuklar
(Migrationen 0041, 0042, `KORREKTUREN.md` **AGENT-01**) und der
Buchhaltungs-Agent (Migration 0044, **AGENT-02**).

Für Programme, nicht für Menschen: den Transport-Job, der Belege aus
Paperless abholt (Block D), Bots, die zu einem Beleg einen Buchungsvorschlag
machen, und einen Agenten, der im Auftrag des Inhabers bucht und storniert.
**Buchen und Stornieren kann nur ein Zugang, dem diese Rechte beim Ausstellen
ausdrücklich gegeben wurden** (Abschnitt 6). Ohne sie landet ein Vorschlag
unter „KI-Vorschläge“ (`/ki`), und ein Mensch bucht oder verwirft ihn dort.

Code: `backend/app/api/agent.py`, `backend/app/services/agent_zugang.py`,
`backend/app/services/beleg_herkunft.py`, `backend/app/ki/werkzeuge.py`
(`vorschlag_zum_beleg`). Tests: `backend/tests/test_api_agent.py`,
`backend/tests/test_agent_zugang.py`, `backend/tests/test_api_agent_buchen.py`.

---

## 1. Zugang

### Token ausstellen

Seit 16.12.2026 (AGENT-ZUGANG-UI-01) in der Oberfläche: **Einstellungen →
Agent-Zugänge** (`/einstellungen/agent-zugaenge`, Routen `/api/agent-zugaenge`).
Anlegen verlangt Passwort und 2FA-Code, der Schlüssel erscheint einmal.
Sperren mit Grund. Der Wartungsbefehl an der Maschine bleibt daneben bestehen:

```
python app/wartung/agent_zugang.py anlegen \
    --benutzer <E-Mail des Benutzers> \
    --bezeichnung "Beleg-Bot" \
    --rechte BELEG_ANLEGEN,VORSCHLAG_SCHREIBEN \
    --tage 90
```

- Der Mandant kommt vom Benutzer. Ein Benutzer ohne Mandant bekommt keinen Zugang.
- Das Token (`fka_…`) geht **genau einmal** auf die Standardausgabe, sonst
  nichts. Kennung, Mandant und Ablauf stehen auf der Fehlerausgabe. Auf dem
  Server deshalb direkt umleiten, damit das Token nie auf der Konsole steht:

  ```
  docker exec fibuklar-backend python app/wartung/agent_zugang.py anlegen ... \
      > /etc/fibuklar/fibuklar-agent-token
  chmod 600 /etc/fibuklar/fibuklar-agent-token
  ```

- In der Datenbank steht nur der SHA-256 des Tokens. Wer es verliert,
  widerruft und legt neu an.
- Laufzeit 1 bis 365 Tage, Vorgabe 90. Verlängern geht nicht — ein neuer Zugang.

**Stand 17.10.2026: Auf dem Server ist noch kein Token angelegt.** Das
geschieht erst, wenn Hakan den Mandanten nennt (Korrektur 4 der Bauleitung).

### Auflisten und widerrufen

```
python app/wartung/agent_zugang.py liste
python app/wartung/agent_zugang.py widerrufen --id <Kennung> --grund "Token verloren"
```

Die Liste zeigt weder Token noch Hash. Ein Widerruf ist endgültig; gelöscht
wird ein Zugang nie (das Protokoll verweist auf ihn).

### Rechte

| Recht | erlaubt |
|---|---|
| `BELEG_ANLEGEN` | `POST /api/agent/belege`, `GET /api/agent/belege` |
| `VORSCHLAG_SCHREIBEN` | `GET` und `POST /api/agent/belege/{id}/vorschlag` |
| `LESEN` (0044) | `GET /api/agent/journal`, `/saldenliste`, `/kontenblatt/{konto}`, `/belege/offen` |
| `BUCHEN` (0044) | `POST /api/agent/buchungen`, `POST /api/agent/buchungen/vorschau` |
| `STORNIEREN` (0044) | `POST /api/agent/buchungen/{id}/storno` |

Mehr Rechte gibt es nicht. **Löschen, Verwerfen, Freigeben und Abschluss**
existieren unter `/api/agent` weder als Recht noch als Route. Die
Paperless-Brücke hat nur `BELEG_ANLEGEN` und behält es.

### Anmeldung je Anfrage

```
Authorization: Bearer fka_PLATZHALTER
```

Nur diese Kopfzeile. Ein Sitzungscookie zählt hier nicht, und umgekehrt
nimmt keine andere Route ein Token an. Deshalb gibt es hier keine
CSRF-Prüfung.

| Lage | Antwort |
|---|---|
| Kopfzeile fehlt, Token unbekannt, abgelaufen, widerrufen, ausstellender Benutzer gesperrt | **401**, `WWW-Authenticate: Bearer`, immer derselbe Text |
| Token gültig, Recht fehlt | **403** |

Der Mandant kommt **ausschließlich** aus dem Token. Keine Anfrage hat ein
Mandantenfeld. Ein Beleg eines anderen Mandanten ist „nicht vorhanden“ (404).

---

## 2. Endpunkte

Fehlerantworten haben die Form `{"detail": "…"}`; bei ungültigen Eingaben
`{"detail": "Eingabe unvollstaendig oder ungueltig.", "felder": ["…"]}` —
ohne die eingegebenen Werte.

### `POST /api/agent/belege` — Beleg einliefern (`BELEG_ANLEGEN`)

`multipart/form-data`:

| Feld | Pflicht | Regel |
|---|---|---|
| `datei` | ja | PDF, JPEG oder PNG (erkannt an den ersten Bytes), höchstens 20 MB. Bei Paperless **die Originaldatei** (`?original=true`) |
| `quelle` | ja | `GMAIL`, `SCAN`, `TELEGRAM` oder `MIGRATION` |
| `quelle_ref` | ja | Kennung bei der Quelle, 1–300 Zeichen (z. B. die Message-ID) |
| `paperless_id` | nein | ganze Zahl ≥ 1 |
| `empfangen_am` | nein | Zeitpunkt **mit Zeitzone**, z. B. `2026-10-17T09:12:00+02:00` |
| `datei_hash` | nein | SHA-256 der Datei, 64 Hex-Zeichen. Weicht er ab: 422, nichts angelegt |

Andere Felder werden abgewiesen (422), damit ein vertippter Name nicht still
verloren geht.

Antwort (201 oder 200):

```json
{
  "beleg_id": "…",
  "datei_hash": "…",
  "bereits_vorhanden": false,
  "herkunft_neu": true,
  "verworfen": false,
  "gebucht": false,
  "lesart_status": "GELESEN"
}
```

- **201**: neuer Beleg. **200**: Diese Datei lag in diesem Mandanten schon
  (`bereits_vorhanden: true`), dieselbe `beleg_id`. Erkannt wird das am
  SHA-256 der Datei (`beleg.datei_hash`), nicht an Message-ID oder Dateiname.
- `herkunft_neu`: Dieser Weg (`quelle` + `quelle_ref`) wurde neu vermerkt.
  Dieselbe PDF als Mail und als Scan ist **ein** Beleg mit **zwei** Herkunftszeilen.
- `verworfen: true`: Der Beleg ist in fibuklar aussortiert und bleibt es.
  Melden, nicht erneut vorschlagen.
- `gebucht: true`: Eine nicht stornierte Buchung hängt daran.
- `lesart_status`: `GELESEN`, `NICHTS_GEFUNDEN`, `FEHLGESCHLAGEN` oder `null`
  (nie gelesen). Der Beleg wird beim ersten Einliefern gelesen (Textebene,
  sonst Texterkennung), **in der Anfrage** — bei Fotos kann das Sekunden dauern.
- Jede Einlieferung schreibt einen Protokolleintrag (`AGENT_BELEG_ANGELEGT`
  bzw. `AGENT_BELEG_VORHANDEN`) mit Zugang, Quelle, `quelle_ref`,
  Paperless-ID und Hash — ohne Beträge, Namen und Dateinamen.

Fehler:

| Code | wann |
|---|---|
| 400 | Formular kaputt oder mehr als eine Datei |
| 409 | `paperless_id` gehört schon zu einer **anderen** Datei (in Paperless bearbeitet oder Archivfassung statt Original). Nichts angelegt, von Hand klären |
| 413 | `Content-Length` über 21 MB — die Anfrage wird gar nicht erst gelesen |
| 422 | Pflichtfeld fehlt, Format falsch, unbekanntes Feld, Hash falsch, Dateityp nicht erlaubt, Datei leer oder über 20 MB (dieselbe Meldung wie beim Upload in der Oberfläche) |
| 503 | Belegarchiv nicht erreichbar — später noch einmal |

### `GET /api/agent/belege` — Gibt es den Beleg schon? (`BELEG_ANLEGEN`)

Genau **ein** Merkmal:

- `?datei_hash=<sha256>`
- `?quelle=GMAIL&quelle_ref=<kennung>`
- `?paperless_id=<id>`

Antwort 200: eine **Liste** (eine Mail kann Rechnung und Quittung tragen):

```json
[{"beleg_id": "…", "datei_hash": "…", "typ": "PDF", "erfasst_am": "…",
  "verworfen": false, "gebucht": false, "lesart_status": "GELESEN",
  "herkunft": [{"quelle": "GMAIL", "quelle_ref": "…", "paperless_id": 17,
                "empfangen_am": "…", "erfasst_am": "…"}]}]
```

404, wenn nichts passt; 422 bei keinem oder mehr als einem Merkmal.

### `GET /api/agent/belege/{beleg_id}/vorschlag` — fibuklars eigene Lesart (`VORSCHLAG_SCHREIBEN`)

Was die Buchungsmaske aus dem Beleg vortragen würde: die Lesart (Betrag,
Datum, Steuersätze, jeweils mit `zustand` und Fundstelle) und der
Kontovorschlag aus früheren Buchungen bzw. die Vermutung nach Belegart.

```json
{"beleg": {"id": "…", "typ": "PDF", "lesart": {…}, "aehnliche": [{"id": "…", "gebucht": true}], …},
 "konto": {…} | null, "konto_grund": "…", "vermutung": {…} | null,
 "offener_vorschlag_id": "…" | null}
```

Bucht nichts und legt keinen Vorschlag ab. Ein nie gelesener Beleg wird
dabei einmal gelesen. Nicht enthalten: Zuordnungen zur Einkommensteuer und
der Grund, mit dem ein Mensch den Beleg aussortiert hat.

Felder mit `zustand` `MEHRDEUTIG` oder `NICHT_GEFUNDEN` sind nicht sicher
gelesen — leer lassen und melden, nicht raten. `aehnliche` sind Belege mit
gleichem Datum, Betrag und Währung (Invoice + Receipt derselben Zahlung).

### `POST /api/agent/belege/{beleg_id}/vorschlag` — Vorschlag ablegen (`VORSCHLAG_SCHREIBEN`)

JSON, unbekannte Felder → 422:

```json
{
  "datum": "2026-03-16",
  "belegdatum": "2026-03-15",
  "leistungsdatum": "2026-03-14",
  "buchungstext": "Druckerpapier Musterlieferant",
  "zeilen": [
    {"konto": "4930", "soll_haben": "S", "betrag": "119,00", "steuerschluessel": "9"},
    {"konto": "1200", "soll_haben": "H", "betrag": "119,00"}
  ],
  "konfidenz": 87,
  "begruendung": "Lieferant bisher immer auf 4930 gebucht",
  "fundstellen": [{"feld": "betrag_brutto", "fundstelle": "Gesamtbetrag 119,00 EUR"}]
}
```

| Feld | Pflicht | Regel |
|---|---|---|
| `datum` | ja | Buchungsdatum (bestimmt Jahr und Voranmeldungszeitraum), Jahr 2000 bis nächstes Jahr |
| `belegdatum`, `leistungsdatum` | nein | wie auf dem Beleg. Das Leistungsdatum zählt bei Soll-Versteuerung für die Umsatzsteuer |
| `buchungstext` | ja | 1–500 Zeichen |
| `zeilen` | ja | 1–100 Zeilen; `betrag` brutto (`119,00` oder `119.00`); `steuerschluessel` nur am Aufwands- oder Erlöskonto |
| `konfidenz` | ja | 0–100. Die Einschätzung des Bots — fibuklar prüft sie nicht und zeigt sie so an |
| `begruendung` | ja | 1–2000 Zeichen, liegt verschlüsselt |
| `fundstellen` | nein | bis 50 × `{feld, fundstelle}` (1–50 bzw. 1–300 Zeichen) |

**Steuer:** Auf diesem Weg zählt nur der **Schlüssel** (aus den Stammdaten,
z. B. `9`/`8` Vorsteuer, `3`/`2` Umsatzsteuer). Ein `steuersatz` wird mit 422
abgewiesen — früher fiel er still weg, und die Buchung hatte keine Vorsteuer.
**Gegenkonto ohne Schlüssel:** Ein Konto der SKR03-Klasse 1 (Kasse, Bank,
Forderungen, Verbindlichkeiten wie 1600, Steuerkonten, Privat) mit Schlüssel
wird mit 422 abgewiesen — 1600 mit Schlüssel erfand sonst ohne Warnung eine
Umsatzsteuer. Unbekannte Konten und Schlüssel werden abgewiesen, nicht ersetzt.

Antwort:

```json
{"vorschlag_id": "…", "bereits_vorhanden": false, "gebucht": false,
 "ausgeglichen": true, "warnungen": [], "vorbehalte": []}
```

| Code | wann |
|---|---|
| 201 | Vorschlag angelegt. Er wartet unter `/ki` auf einen Menschen |
| 200 | Zu diesem Beleg lag schon ein **offener** Vorschlag — dessen ID, `bereits_vorhanden: true`. Der neue Inhalt wurde **nicht** gespeichert. Korrigieren heißt: in fibuklar verwerfen, dann neu vorschlagen |
| 404 | Beleg gibt es in diesem Mandanten nicht |
| 409 | Beleg ist schon gebucht (nicht storniert) oder wurde aussortiert |
| 422 | Eingabe ungültig, unbekanntes Konto oder unbekannter Schlüssel, `steuersatz` statt Schlüssel, Schlüssel am Gegenkonto |

Ein Satz, der nicht aufgeht, wird abgelegt und als nicht ausgeglichen
gezeigt; freigeben lässt er sich nicht. `warnungen` enthält unter anderem die
Kleinunternehmer-Sperre und den Vergleich mit dem Steuersatz auf dem Beleg.

**Freigabe** (nur Menschen, `/ki`): bucht mit dem Beleg, Beleg- und
Leistungsdatum aus dem Vorschlag. Hängt am Beleg inzwischen eine nicht
stornierte Buchung, wird nicht gebucht.

---

## 3. Beispielaufrufe

Platzhalter: `FIBUKLAR` für die Adresse des Backends (Port 8400),
`fka_PLATZHALTER` für das Token. Das echte Token steht in einer Datei und
wird nie in die Kommandozeile getippt:

```
TOKEN=$(cat /etc/fibuklar/fibuklar-agent-token)

# Einliefern
curl -sS -X POST "http://FIBUKLAR:8400/api/agent/belege" \
  -H "Authorization: Bearer $TOKEN" \
  -F "datei=@rechnung.pdf" \
  -F "quelle=GMAIL" \
  -F "quelle_ref=<message-id@mail.example>" \
  -F "paperless_id=17" \
  -F "empfangen_am=2026-10-17T09:12:00+02:00" \
  -F "datei_hash=$(sha256sum rechnung.pdf | cut -d' ' -f1)"

# Gibt es ihn schon?
curl -sS "http://FIBUKLAR:8400/api/agent/belege?paperless_id=17" \
  -H "Authorization: Bearer $TOKEN"

# fibuklars Lesart und Kontovorschlag
curl -sS "http://FIBUKLAR:8400/api/agent/belege/<beleg_id>/vorschlag" \
  -H "Authorization: Bearer $TOKEN"

# Vorschlag ablegen
curl -sS -X POST "http://FIBUKLAR:8400/api/agent/belege/<beleg_id>/vorschlag" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d @vorschlag.json
```

In Dokumentation, Tests und Protokollen steht nie ein echtes Token —
immer `fka_PLATZHALTER`.

---

## 4. Ablauf für den Transport-Job (Block D)

Deterministisch, ohne Sprachmodell, wiederholbar (ein Neustart verschluckt
Läufe; jeder Lauf muss von vorn beginnen dürfen). Grundlage: Befund Block A,
Abschnitte 4.3 und 7.3.

1. **Neue Dokumente holen:** `GET /api/documents/?tags__name__iexact=neu`.
   **Nicht** `?tags__name=neu` — diesen Filter ignoriert Paperless still und
   liefert **alle** Dokumente.
2. **Originaldatei laden:** `GET /api/documents/{id}/download/?original=true`.
   Ohne `?original=true` kommt die Archiv-PDF, und deren Hash passt weder zur
   Mail-Anlage noch zu einer früheren Lieferung.
3. **Prüfsumme bilden** (SHA-256) und mit `original_checksum` aus
   `GET /api/documents/{id}/metadata/` vergleichen. Die Metadaten beziehen
   sich auf die **neueste Fassung**; ist das Dokument gedreht oder bearbeitet
   worden, weichen sie ab. Den Hash beim ersten Abholen festhalten.
4. **Einliefern:** `POST /api/agent/belege` mit `quelle`, `quelle_ref`,
   `paperless_id`, `empfangen_am` (= `added` aus Paperless) und `datei_hash`.
5. **Je nach Antwort:**

   | Antwort | weiter |
   |---|---|
   | 201 / 200 | in Paperless per `bulk_edit` Tag `an-fibuklar` setzen, `neu` entfernen, Custom Field `fibuklar_id` = `beleg_id`. Bei `verworfen: true` melden statt vorschlagen |
   | 409 | nichts ändern, Hakan melden (Paperless-Dokument mit anderer Datei) |
   | 422 | nichts ändern, melden — die Datei ist kein erlaubter Beleg oder der Hash passt nicht |
   | 503 / Netzfehler | beim nächsten Lauf erneut versuchen (wiederholbar) |
   | 401 | Lauf abbrechen und melden — Token abgelaufen oder widerrufen |
   | 403 | Lauf abbrechen und melden — Zugang ohne `BELEG_ANLEGEN` |

6. **Vorschlag** (optional, Recht `VORSCHLAG_SCHREIBEN`): erst
   `GET …/vorschlag` (fibuklars eigene Lesart und Historie), dann
   `POST …/vorschlag`. Konfidenz aus der Regelstärke berechnen, nicht vom
   Modell schätzen lassen; mehrdeutige Felder leer lassen; das Gegenkonto
   bekommt nie einen Schlüssel.

`quelle_ref` für Gmail ist die Message-ID der Mail, soweit Paperless sie
liefert — dass sie das tut, ist in Befund A nicht geprüft. Fehlt sie, ist
`paperless:<id>` eine eindeutige Ersatzkennung (Vorschlag, in Block D zu
entscheiden). Beim Umzug aus dem Altweg (Block E): `quelle = MIGRATION`,
`quelle_ref = <gmail_message_id>` bzw. `sb:<alte id>`.

---

## 5. Risiken, die bewusst bleiben

- **Ein Zugang mit `BUCHEN`/`STORNIEREN` ist so viel wert wie Hakans
  Anmeldung samt frischer Bestätigung.** Ein Storno über die Oberfläche
  verlangt nach 15 Minuten das Passwort; das Token nicht. Deshalb liegt es
  nur root-only auf dem Server (`/etc/fibuklar/fibuklar-agent-buchhaltung-token`),
  und der Agent ruft von dort `127.0.0.1:8400` auf. Nie auf einen anderen
  Rechner kopieren. Laufzeit kurz halten (Vorgabe hier: 30 Tage).

- **Kein TLS im Heimnetz.** Das Token reist per HTTP und ist im LAN
  mitlesbar. Es gilt bis zum Widerruf oder Ablauf (90 Tage).
- **Ohne Schritt 0 schützt nur der Code samt Triggern.** Die Produktivinstanz
  verbindet heute als Superuser; die REVOKEs der Migrationen greifen dort
  nicht. Die Trigger (ALWAYS) greifen, ein Superuser könnte sie aber
  abschalten. Die Umstellung auf `fibuklar_anwendung` entscheidet Hakan
  (das Deploy-Skript ist unverändert). Der Code läuft mit beiden
  Verbindungen (`test_der_ganze_weg_laeuft_auch_mit_der_eingeschraenkten_rolle`).
- **Lesen in der Anfrage.** Texterkennung bei Fotos läuft synchron; der
  Transport-Job braucht ein großzügiges Zeitlimit.
- **Klasse-1-Regel ist strenger als nötig.** Eine Anzahlung mit Steuer auf
  einem Konto der Klasse 1 kann der Bot nicht vorschlagen; das bucht ein
  Mensch in der Erfassungsmaske.
- **`erfassungsart`** ist `EMAIL` für Gmail, sonst `UPLOAD` — ob ein Scan
  `SCAN` heißen soll, entscheidet Hakan. Die Spalte ist nach dem Anlegen fest;
  die genaue Quelle steht in `beleg_herkunft`.
- **Kein Ratenlimit** auf `/api/agent`. Ein Token lässt sich nicht erraten
  (256 Bit), ein gültiges kann die Schnittstelle aber beliebig oft aufrufen.

---

## 6. Buchhaltungs-Agent: lesen, buchen, stornieren (AGENT-02)

Seit 22.10.2026, Migration 0044. Anlass: Hakan lässt den Abgleich N26 ↔
Konto 1200 von einem Agenten buchen — Privateinlagen und -entnahmen, Zinsen,
Dubletten-Stornos, Korrekturen. So soll fibuklar grundsätzlich arbeiten
können: Ein Agent führt die Buchhaltung, der Mensch sieht im Journal, was
passiert ist, und korrigiert per Storno.

### Zugang

```
docker exec fibuklar-backend python app/wartung/agent_zugang.py anlegen     --benutzer <E-Mail> --bezeichnung "Buchhaltungs-Agent"     --rechte LESEN,BUCHEN,STORNIEREN --tage 30     > /etc/fibuklar/fibuklar-agent-buchhaltung-token
chmod 600 /etc/fibuklar/fibuklar-agent-buchhaltung-token
```

Ein eigener Zugang, nicht der der Paperless-Brücke: Wird einer widerrufen,
läuft der andere weiter, und im Protokoll ist getrennt, wer was getan hat.

### `POST /api/agent/buchungen` — buchen (`BUCHEN`)

```json
{
  "datum": "2026-06-02",
  "belegdatum": null,
  "leistungsdatum": null,
  "buchungstext": "Privateinlage N26",
  "zeilen": [
    {"konto": "1200", "soll_haben": "S", "betrag": "500,00"},
    {"konto": "1890", "soll_haben": "H", "betrag": "500,00"}
  ],
  "beleg_id": null,
  "bank_umsatz_id": null,
  "idempotenz_schluessel": "n26-2026-06-02-einlage-500"
}
```

- Zeilen wie beim Vorschlag: Brutto je Zeile, Steuer nur über
  `steuerschluessel` (`9` Vorsteuer 19 % usw.), kein `steuersatz` (422).
  Gerechnet und geschrieben wird in `buchen.buchen_zeilen` — derselbe Weg wie
  die Maske: Ausgleich, Schlüssel zum Datum, Kleinunternehmer-Sperre,
  Belegnummer, Hash-Kette.
- **201** `{"buchung_id", "beleg_nr", "bereits_vorhanden": false, "warnungen": […]}`.
  Die Warnungen weitergeben — die Buchung ist danach unveränderbar.
- **`idempotenz_schluessel`** (8–100 Zeichen `A-Za-z0-9._:-`): Kommt derselbe
  Schlüssel von **diesem** Zugang noch einmal, wird nicht gebucht, sondern
  die erste Buchung zurückgegeben (**200**, `bereits_vorhanden: true`). Für
  jede Wiederholung nach Zeitüberlauf denselben Schlüssel schicken.
- `beleg_id` muss im Mandanten liegen (sonst 422). `bank_umsatz_id` muss
  offen sein und im Mandanten liegen (sonst **409**, die Buchung wird mit
  zurückgerollt).
- Protokoll: `AGENT_BUCHUNG` mit `agent_zugang_id`, Bezeichnung, Schlüssel,
  Bankumsatz — neben dem `CREATE_BUCHUNG` des Buchungsdienstes.
  `buchung.created_by` ist der ausstellende Benutzer.

### `POST /api/agent/buchungen/vorschau` — vorrechnen (`BUCHEN`)

`{"datum", "zeilen", "beleg_id"?}` — rechnet wie `/api/buchung/vorschau`,
speichert nichts. Ein Satz, der nicht aufgeht, steht mit Differenz in der
Antwort statt als Fehler.

### `POST /api/agent/buchungen/{buchung_id}/storno` — stornieren (`STORNIEREN`)

`{"grund": "Dublette: Quittung zu Nr. 28"}` (3–500 Zeichen). Gegenbuchung auf
heute über `storno.stornieren`, Leistungsdatum vom Original.

| Code | wann |
|---|---|
| 201 | `{"storno_id", "beleg_nr"}` |
| 404 | Buchung gibt es in diesem Mandanten nicht |
| 409 | schon storniert, oder selbst eine Stornobuchung |

Protokoll: `AGENT_STORNO` am Original, mit `storno_id`.

### Lesen (`LESEN`)

| Route | liefert |
|---|---|
| `GET /api/agent/journal?grenze=200` | jüngste Buchungen mit Positionen, `storniert`, `ist_stornobuchung` (Grenze bis 2000) |
| `GET /api/agent/saldenliste?jahr=2026` | Salden je Konto |
| `GET /api/agent/kontenblatt/{konto}?jahr=2026` | alle Bewegungen eines Kontos (404 bei unbekanntem Konto) |
| `GET /api/agent/belege/offen` | Belege ohne Buchung mit sicher gelesenen Werten und `der_einkommensteuer_zugeordnet` — ohne die privaten Beträge |

### Was der Agent weiterhin nicht kann

Belege aussortieren oder löschen, Vorschläge freigeben, einen Abschluss
buchen, einen Zugang ausstellen. Das bleibt beim Menschen.

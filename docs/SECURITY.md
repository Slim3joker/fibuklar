# Sicherheit & Compliance

**Grundhaltung:** FibuKlar hostet Finanzdaten deutscher Unternehmen. Ein Datenleck kann existenzbedrohend sein — für die Nutzer und für uns als Anbieter. Sicherheit ist kein Feature, sondern Betriebsvoraussetzung.

---

## 1. Verschlüsselung

**At Rest:**
- PostgreSQL: LUKS-Full-Disk-Encryption auf Hetzner-Server (`cryptsetup`)
- MinIO: SSE-C (Server-Side Encryption with Customer Keys) — der Encryption-Key wird pro Mandant vom Anbieter (FibuKlar) gemanagt, aber pro Mandant unterschiedlich
- Backups: verschlüsselt mit `age` oder `restic` (AES-256)
- **Sensible Felder zusätzlich Application-Level-Verschlüsselung** (nie im Klartext in der DB). Die Liste ist abschließend und wird mit jedem neuen Feld fortgeschrieben — sie war es einmal nicht, und die Felder aus S6.14 und der KI-Anbindung sind ein halbes Jahr im Klartext gelaufen:

| Feld | Inhalt | Seit |
|---|---|---|
| `mandant.ust_id_enc`, `mandant.steuernummer_enc` | Steuerkennungen des Mandanten | 0001 |
| `erech_rechnung.verkaeufer_ustid_enc` | USt-IdNr. des Rechnungsstellers | 0008 |
| `benutzer.totp_secret_enc`, `benutzer.totp_secret_neu_enc` | TOTP-Secret, und das noch nicht bestätigte bei der Neueinrichtung | 0003 / 0004 |
| `bewirtung.teilnehmer_enc` | Die bewirteten Personen namentlich (§ 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG) | 0026 |
| `bewirtung.anlass_enc` | Der konkrete Anlass — benennt regelmäßig die Geschäftspartner | 0026 |
| `geschenk.empfaenger_enc` | Name des Beschenkten (§ 4 Abs. 5 S. 1 Nr. 1 EStG) | 0026 |
| `ki_vorschlag.eingabe_text_enc` | Der wörtliche Satz des Nutzers an das Modell, bis 2000 Zeichen | 0026 |
| `ki_vorschlag.begruendung_enc` | Die Begründung eines Agenten (Beleg-Bot) zu seinem Vorschlag, bis 2000 Zeichen — freier Text eines Modells über einen Beleg, im Zweifel personenbezogen | 0042 |

  `mandant.ust_id_enc` und `mandant.steuernummer_enc` sind angelegt und richtig kommentiert, werden aber bis heute von keiner Codezeile geschrieben oder gelesen. Sie stehen hier, weil das Schema sie so vorsieht — nicht, weil dort Daten lägen.

  IBAN steht bewusst nicht in der Tabelle: Eine IBAN-Spalte gibt es im Schema nicht. Migration 0016 hält fest, dass die Gegenseiten-IBAN aus dem Bankimport gar nicht erst gespeichert wird.

  Nicht verschlüsselt und das mit Absicht: `bewirtung.ort` (Name des Bewirtungsbetriebs) und `geschenk.gegenstand` (die verschenkte Sache) — keine Angaben über eine natürliche Person. Jedes verschlüsselte Feld ist eines, das sich nicht mehr auswerten lässt; die Grenze wird hier gezogen.

- **Blindindex für verschlüsselte Felder, nach denen gesucht werden muss:** `geschenk.empfaenger_hmac` (HMAC-SHA256 über den normierten Namen, Zweckschlüssel abgeleitet aus `FELD_ENCRYPTION_KEY`). Die Freigrenze des § 4 Abs. 5 S. 1 Nr. 1 EStG gilt je Empfänger und Jahr, es muss also gruppiert werden können — Fernet ist nicht deterministisch und trägt das nicht. Ein ungeschlüsselter Hash wäre hier untauglich: Namen haben zu wenig Entropie, ein Wörterbuchangriff deckt sie in Sekunden auf. Mit HMAC braucht der Angreifer zusätzlich den Schlüssel, und der liegt nicht in der Datenbank
- **Was ein Blindindex nicht leistet:** Er verrät weiterhin die *Gleichheit* zweier Einträge und damit die Verteilung — wie viele verschiedene Empfänger es gibt und wie oft jeder vorkommt. Für die Freigrenzenprüfung ist das genau die gewollte Aussage; als Eigenschaft ist sie zu kennen und nicht wegzureden

**Schlüsselverwaltung:**
- Key-Encryption-Key (KEK), die pro Mandant abgeleiteten SSE-C-Schlüssel und die Backup-Passphrase werden nach Kapitel 12 verwaltet — nicht in einer `.env`-Datei neben der `docker-compose.yml`
- Offline-Notfallkopie von KEK und Backup-Passphrase außerhalb des Rechenzentrums (Papier, verschlossen verwahrt). Ein Backup, dessen Entschlüsselungsschlüssel nur auf dem ausgefallenen Server lag, ist kein Backup
- **Schlüsselverlust ist ein Verfügbarkeitsrisiko:** geht ein Mandantenschlüssel verloren, sind WORM-gelockte Objekte weder les- noch löschbar und belegen bis Fristablauf Speicher (Art. 32 Abs. 1 lit. b und c DSGVO)
- **Seit Migration 0026 ist der Verlust von `FELD_ENCRYPTION_KEY` zusätzlich ein Compliance-Risiko, nicht nur ein Komfortproblem.** Bis dahin hing daran das TOTP-Secret — ärgerlich, aber neu einrichtbar. Jetzt hängen daran die Bewirtungs- und Geschenknachweise, und die sind aufbewahrungspflichtig (§ 4 Abs. 7 EStG, § 147 AO): Ohne den Schlüssel ist die Aufzeichnung vorhanden und unlesbar, was in einer Betriebsprüfung so viel wert ist wie gar keine. Der Schlüssel gehört damit in dieselbe Offline-Notfallkopie wie KEK und Backup-Passphrase. Das Rotationsverfahren, das die Bestandsdaten mit umschlüsselt, steht seit Migration 0027 in Kapitel 12
- **Crypto-Shredding als Ausweichpfad:** enthält ein bereits gelocktes Objekt nachweislich personenbezogene Daten ohne Aufbewahrungsgrund, wird der objektspezifische Schlüssel vernichtet statt das Objekt gelöscht; jeder Fall mit Begründung im Audit-Log und in der DSFA-Zuarbeit dokumentiert

**In Transit:**
- TLS 1.3 verpflichtend (keine Fallbacks)
- HSTS mit `max-age=63072000` (2 Jahre)
- Certificate Pinning für die mobile App (später)
- Interne Kommunikation (App ↔ DB ↔ MinIO) verschlüsselt via WireGuard-Overlay

**Passwörter:**
- Argon2id (`t=3, m=64MB, p=4`) — stärker als bcrypt
- Mindestens 12 Zeichen, kein Zwang für Sonderzeichen (folge NIST 800-63B)
- Pwned-Passwords-Check via API (k-anonymity, keine Passwort-Übertragung) — der Aufruf geht an einen externen Dienst und ist als Drittlandkontakt in der Unterauftragsverarbeiter-Tabelle in Kapitel 7 zu bewerten; Alternative ohne Außenkontakt: lokal gehosteter Hash-Range-Download

---

## 2. Authentifizierung & Session

- **2FA verpflichtend** vor erstem Login (TOTP via App)
- **WebAuthn / Passkeys** optional, empfohlen
- **Mehrere Faktoren registrierbar:** ein Nutzer darf mehrere TOTP-Geräte und mehrere Passkeys hinterlegen
- Session-Token als HttpOnly + Secure + SameSite=Strict-Cookies
- Absolute Session-Länge: 24 Stunden
- Inaktivitäts-Timeout: 24 Stunden
  > Bis 12.10.2026: 12 Stunden und 30 Minuten. Geändert auf Entscheidung des
  > Inhabers (KORREKTUREN.md, SITZUNG-04). Beide Werte sind Vorgaben in
  > `config.py` und über `SESSION_IDLE_MINUTES` / `SESSION_ABSOLUTE_HOURS`
  > einstellbar. Das Sitzungscookie bleibt ohne `max_age`: Wer den Browser
  > schließt, ist abgemeldet. Die Bestätigung vor sensiblen Aktionen (nächster
  > Punkt) gilt unverändert und fängt den Fall ab, dass ein angemeldeter
  > Rechner unbeaufsichtigt bleibt.
- Bei sensiblen Aktionen (Buchung stornieren, GDPdU-Export, Mandant löschen): Re-Auth mit Passwort ODER Passkey

**Zugang wiederherstellen (Recovery) — gehört in Sprint S0.5, nicht ins Backlog:**

2FA ist Pflicht, OAuth ist ausgeschlossen, Passkeys sind optional. Ohne definiertes Recovery-Verfahren bedeutet ein verlorenes oder defektes Handy: der Mandant kommt an seine eigene Buchführung nicht mehr heran — ein Verfügbarkeitsproblem nach Art. 32 Abs. 1 lit. b und c DSGVO, und für den Solo-Betrieb der Support-Fall, der garantiert eintritt.

- Bei 2FA-Einrichtung werden **10 einmalig verwendbare Recovery-Codes** erzeugt, zum Download/Ausdruck angeboten und ausschließlich als Argon2id-Hash gespeichert
- Der Verbrauch jedes Codes wird im Audit-Log erfasst und löst eine E-Mail-Benachrichtigung aus
- **Reset-Verfahren "alle Faktoren verloren"** (dokumentiert, kein Ad-hoc-Reset per E-Mail — genau das wäre der Social-Engineering-Vektor, der die 2FA-Pflicht wertlos macht): schriftlicher Antrag → Identitätsnachweis über hinterlegte Rechnungsadresse und Zahlungsmittel → 7 Tage Karenzzeit mit Warnmail an die Bestandsadresse, in der Karenzzeit stornierbar → erst dann Reset
- TOTP-Secrets liegen in derselben Application-Level-Verschlüsselung wie die sensiblen Stammdaten (Kapitel 1)
- Beim Onboarding wird der Nutzer aktiv zum GDPdU-/Beleg-Export als Offline-Zweitkopie aufgefordert

**Direkteinstieg beim Entwickeln — und warum er nicht mitreisen kann:**

Der Anmeldeweg hat zwei Schritte und verlangt einen Einmalcode. Beim Entwickeln steht das im Weg, und wer sich deshalb eine eigene Abkürzung baut, baut sie nicht zurück. `ENTWICKLUNG_DIREKTANMELDUNG` gibt der Anmeldeseite deshalb einen Knopf, der ohne Passwort und ohne zweiten Faktor anmeldet. Die Anmeldung selbst wird dabei **nicht** verändert — der reguläre Weg bleibt Zeile für Zeile, wie er ist.

Vier Riegel, nicht einer, weil ein einzelnes `if` genau deshalb überlebt, weil es still ist:

1. `main.py` hängt `api/entwicklung.py` nur ein, wenn die Umgebung nicht produktiv ist. In Produktion **existieren die Pfade nicht** — sie antworten mit 404, nicht mit 403
2. `config.geheimnisse_pruefen()` bricht den Start ab, wenn die Variable gesetzt ist und `UMGEBUNG` auf produktion steht. Keine Warnung, kein Überlesen
3. `auth.direkt_anmelden` weist zusätzlich ab, falls die Funktion doch aufgerufen wird
4. Ohne gesetzte Adresse tut der Router nichts, und die Anmeldeseite blendet den Knopf aus

Die Sitzung entsteht über dieselbe Funktion wie jede andere und bekommt den Audit-Eintrag `LOGIN_DIREKT_ENTWICKLUNG` — im Protokoll muss erkennbar sein, dass sie ohne zweiten Faktor zustande kam, sonst sieht sie später aus wie eine reguläre. Die CSRF-Prüfung bleibt auch hier: Ein Pfad, der sie auslässt, ist der, an dem man lernt, sie sei anderswo auch verzichtbar. Prüfstand: `backend/tests/test_entwicklung_direktanmeldung.py`, das fast nur die Riegel prüft und nicht den Knopf.

**Agent-Zugang (Migration 0041) — Token für Programme, nicht für Menschen:**

Ein Transport-Job oder Beleg-Bot hat keinen Browser und keinen zweiten Faktor. Er bekommt ein Token (`fka_…`, 256 Bit Zufall), gebunden an genau einen Mandanten. Beschrieben in `docs/AGENT_API.md`, Abweichungen in KORREKTUREN.md (AGENT-01).

- In der Datenbank nur der SHA-256 (`agent_zugang.token_hash`), wie beim Sitzungstoken. Ausgestellt nur per Wartungsbefehl an der Maschine (`app/wartung/agent_zugang.py`); das Token geht genau einmal auf stdout und wird auf dem Server direkt in eine Datei mit 0600 umgeleitet
- Nur `Authorization: Bearer`, nie ein Cookie — deshalb ohne CSRF. Umgekehrt nehmen die übrigen Routen kein Token an
- Rechte abschließend: `BELEG_ANLEGEN`, `VORSCHLAG_SCHREIBEN`. Buchen, Freigeben, Stornieren, Löschen gibt es weder als Recht noch als Route
- Laufzeit 90 Tage (höchstens 365). Widerrufen statt löschen; ein Trigger (`fibu_agent_zugang_schuetzen`, ALWAYS) verbietet DELETE und jede Änderung außer letzter Benutzung und einmaligem Widerruf
- Jede Einlieferung steht im Audit-Log (`AGENT_BELEG_ANGELEGT` / `AGENT_BELEG_VORHANDEN`), ohne Beträge, Namen und Dateinamen
- **Bewusst offen:** Im Heimnetz läuft das Token per HTTP ohne TLS und ist dort mitlesbar. Ein abgegriffenes Token gilt bis zum Widerruf oder Ablauf

**Kein OAuth "Login with Google/Facebook"** — Finanzdaten dürfen nicht an einem externen Auth-Provider hängen.

---

## 3. Autorisierung

- **Row-Level Security (RLS) in PostgreSQL:** jeder Query wird automatisch auf `mandant_id = current_user_mandant()` gefiltert
- Redundanz: auch Application-Level-Check
- Prinzip: **Deny by default** — ein Mandant sieht garantiert nur eigene Daten
- Später Multi-User pro Mandant: Rollen `INHABER`, `BUCHHALTER`, `NUR_LESEN`

**Umsetzung — ohne diese Punkte laufen die Policies lautlos ins Leere:**

- **Zwei DB-Rollen:** `fibuklar_migrate` (Eigentümer der Tabellen, ausschließlich für Alembic) und `fibuklar_app` (kein Eigentümer, kein `SUPERUSER`, kein `BYPASSRLS`). Die App verbindet sich ausschließlich als `fibuklar_app`. Hintergrund: Superuser und Rollen mit `BYPASSRLS` umgehen RLS immer, Tabelleneigentümer standardmäßig ebenfalls — und in der Standardaufsetzung verbindet sich FastAPI/SQLAlchemy genau mit dem Account, dem Tabellen und Migrationen gehören

  > **Stand 06.09.2026 — umgesetzt, aber mit anderen Namen.** Die Trennung
  > existiert seit B-08, in drei Rollen statt zwei:
  >
  > | Rolle | Was sie ist |
  > |---|---|
  > | `fibuklar` | Eigentümer der Tabellen. Nur Alembic und `demo_daten.py --zuruecksetzen` verbinden so, über `DATABASE_URL_EIGENTUEMER`. Entspricht `fibuklar_migrate` aus diesem Absatz — umbenannt wurde nichts, weil die Rolle den Bestand besitzt |
  > | `fibuklar_app` | Gruppenrolle **ohne Anmeldung** (Migration 0013). Trägt die Rechte, nicht die Zugangsdaten |
  > | `fibuklar_anwendung` | Der Verbindungsbenutzer der Anwendung. Mitglied von `fibuklar_app`, kein Eigentum, kein `SUPERUSER`, kein `BYPASSRLS` |
  >
  > Die Aufteilung in Gruppen- und Login-Rolle steht so nicht in diesem
  > Absatz. Grund: Das Passwort des Login-Benutzers darf nicht in einer
  > Migration stehen, die Rechte sollen es aber. Getrennt kann Migration 0013
  > die Rechte festlegen, ohne je ein Geheimnis zu berühren.
  >
  > Nachweis: `backend/tests/test_rechte.py` — acht verbotene Anweisungen über
  > eine echte Verbindung, jede muss an `permission denied` oder
  > `must be owner` scheitern. Die Anwendung prüft es zusätzlich beim Start
  > (`app.core.db.verbindungsrechte_pruefen`); in Produktion ist eine zu weite
  > Verbindung ein Startabbruch.
  >
  > **Row Level Security ist damit nicht erledigt.** Die Rollentrennung ist
  > ihre Voraussetzung, nicht ihr Ersatz — die Punkte darunter (RLS-Policies,
  > `app.mandant_id` pro Transaktion, die beiden Regressionstests) sind
  > weiterhin offen. Die Mandantentrennung ruht heute allein darauf, dass jede
  > Abfrage `mandant_id` aus der Sitzung mitführt.
- Auf jeder mandantenbezogenen Tabelle `ENABLE ROW LEVEL SECURITY` **und** `FORCE ROW LEVEL SECURITY`
- **Mandanten-Kontext pro Transaktion:** `SELECT set_config('app.mandant_id', :id, true)` — das dritte Argument `true` (transaktionslokal) ist Pflicht, gebunden an ein SQLAlchemy-Event auf Session-Begin. Ein session-weites `SET` überlebt die Rückgabe der Verbindung in den Pool, und der nächste Request eines anderen Mandanten erbt den Wert (Cross-Tenant-Leak)
- Der Wert des GUC stammt **ausschließlich aus dem serverseitig verifizierten Session-Token**, nie aus einem Request-Parameter
- Policies so formulieren, dass ein leerer oder fehlender GUC **null** Zeilen liefert, nie alle (Deny by default)
- **Zwei Pflicht-Regressionstests pro Endpoint:** (1) Mandant A ruft eine ID von Mandant B ab → erwartet 404; (2) zwei aufeinanderfolgende Requests unterschiedlicher Mandanten über dieselbe gepoolte Verbindung
- Betriebsregel: kommt später pgBouncer im Transaction-Pooling-Modus dazu, bleibt `SET LOCAL` gültig, session-weite `SET`s nicht

*(Grundlage: PostgreSQL 16 Doku, Kapitel 5.9 Row Security Policies)*

---

## 4. Audit & Logging

**Audit-Log (append-only, GoBD-relevant):**
- Alle CRUD-Operationen auf Mandantendaten
- Login/Logout/2FA-Fehlversuche
- GDPdU-Exports
- Änderungen an Mandantenstammdaten
- Statusänderungen an Buchungen (Setzen des `storniert`-Flags) als eigenständig gehashte Ereignisse in der append-only Audit-Kette — siehe Kapitel 6
- Aufhebungen eines WORM-Locks vor Fristablauf und Crypto-Shredding-Fälle, jeweils mit Begründung
- Verbrauch von Recovery-Codes und durchgeführte 2FA-Resets
- 10 Jahre Aufbewahrung (Aufzeichnungen nach § 147 Abs. 1 Nr. 1 AO)
- Nutzer sieht sein eigenes Log-Journal in der App

**Application-Logs:**
- Strukturiert JSON (via `structlog`)
- Zentral in Loki/Grafana
- **Keine PII/Beträge in Logs** — nur IDs und Aktionen
- Retention: 90 Tage

**Zugriff auf Server:**
- Ausschließlich per SSH mit Ed25519-Key + 2FA
- Fail2Ban aktiv
- Root-Login gesperrt
- IP-Whitelist für Admin-SSH

---

## 5. Datensicherung (Backup)

- **Tägliche Full-Backups** von PostgreSQL + MinIO
- **Zweit-Location:** verschlüsselt auf Hetzner-Storagebox in anderer Region (Nürnberg ↔ Falkenstein)
- **Retention:** 30 Tage täglich, 12 Monate monatlich, **11 Jahre jährlich** — ein Jahr Puffer über die 10-Jahres-Frist für Bücher, Aufzeichnungen und Jahresabschlüsse (§ 147 Abs. 1 Nr. 1 AO). Für reine Buchungsbelege genügen 8 Jahre (§ 147 Abs. 1 Nr. 4 AO, § 14b Abs. 1 S. 1 UStG, § 257 Abs. 4 HGB); die Jahresstände laufen dennoch einheitlich. *Hinweis zur Einordnung: Backup und Archiv sind verschiedene Dinge — die Aufbewahrungspflicht erfüllt der Produktivbestand, eine Pflicht zur Zweitkopie über die volle Frist besteht nicht. Die Anhebung ist Robustheit und Konsistenz mit den eigenen Zusagen, kein Rechtsproblem.*
- **Zweitkopie append-only auslegen:** restic-Repository mit einem Zugang, der schreiben, aber nicht löschen darf (`--append-only` bzw. rest-server im append-only-Modus). Prune-/Löschoperationen nur über getrennte Credentials, die **nicht** auf dem Produktivserver liegen — eine vom Produktivserver aus löschbare Storagebox wird bei Ransomware mitverschlüsselt oder geleert
- **Restore-Test:** quartalsweise vollständige Wiederherstellung eines Mandanten auf einem frischen Server, ausschließlich unter Verwendung der **extern verwahrten Schlüsselkopie** (Backup-Passphrase, SSE-C-Keys, Application-Level-KEK). Abgleich von Buchungsanzahl, Kontensummen und Hash-Kette gegen das Produktivsystem; Ergebnis mit Datum, Dauer und Abweichungen protokolliert — dieses Protokoll ist zugleich Bestandteil der Verfahrensdokumentation nach GoBD
- **RPO** (Recovery Point Objective): max. 24 Stunden Datenverlust
- **RTO** (Recovery Time Objective): 4 Stunden bis wieder produktiv

---

## 6. GoBD-spezifische Anforderungen

**Unveränderbarkeit:**
- DB-Trigger: `BEFORE UPDATE OR DELETE ON buchung` → `RAISE EXCEPTION` außer für `storniert`-Flag; derselbe Trigger **ohne jede Ausnahme** auf `buchungsposition`
- **Verhältnis von `storniert`-Flag und Hash-Kette (bisher ungeklärt, hiermit festgelegt):** weil das Flag als einziges Feld nachträglich geschrieben werden darf, ist es **vom Buchungs-Hash ausgenommen**. Jede Statusänderung wird stattdessen als eigenständig gehashtes Ereignis in die append-only Audit-Kette geschrieben (Kapitel 4). Buchungskette und Audit-Kette zusammen decken damit alle zulässigen Schreibvorgänge ab — ohne diese Kopplung wäre ausgerechnet das Feld, das die Gültigkeit einer Buchung umschaltet, vom Manipulationsschutz ausgenommen. Der fachliche Stornobezug hängt ohnehin an `stornobuchung_von_id`, nicht am Flag; das Flag ist nur Anzeige-Beschleuniger
- WORM (Write-Once-Read-Many) für Belegdateien: MinIO-Objekt-Lock im **Governance-Modus**, Belegdateien für **8 Jahre** schreibgeschützt (§ 147 Abs. 1 Nr. 4 AO, § 14b Abs. 1 S. 1 UStG, § 257 Abs. 4 HGB — verkürzt durch das Vierte Bürokratieentlastungsgesetz, anwendbar nach Art. 97 § 19a Abs. 2 EGAO auf alles, dessen Frist am 31.12.2024 noch lief). Jede Aufhebung vor Fristablauf erfordert Vier-Augen-Prinzip und erzeugt zwingend einen Audit-Log-Eintrag mit Begründung

> **Offen:** Endgültige Festlegung des Object-Lock-Modus. Compliance erhöht die Beweiskraft gegenüber dem Betriebsprüfer, macht aber auch dem Betreiber jede Korrektur vor Fristablauf unmöglich; Governance erlaubt die protokollierte Ausnahme. Vorschlag: Governance.

- **Zwei Buckets:** ein ungelockter Eingangs-Bucket für frisch Hochgeladenes, ein gelockter Archiv-Bucket für Belege, die tatsächlich einer Buchung zugeordnet sind. Der Übergang erfolgt erst beim Verknüpfen mit einer Buchung (S1.5), damit Fehluploads — privates Dokument, Beleg eines fremden Mandanten, Foto mit Gesundheitsdaten — jederzeit löschbar bleiben. Für echte Buchungsbelege besteht kein Konflikt mit Art. 17 DSGVO: die Löschpflicht entfällt nach Art. 17 Abs. 3 lit. b DSGVO, solange die gesetzliche Aufbewahrungspflicht läuft. Der Konflikt beschränkt sich auf Fehluploads ohne Aufbewahrungsgrund — für diese greift zusätzlich das Crypto-Shredding aus Kapitel 1
- **Hash-Verkettung der Buchungen** (jede Buchung trägt den Hash der vorherigen — wie Blockchain, klein). Felder in `buchung`: `hash CHAR(64)`, `hash_prev CHAR(64)`, `hash_algo VARCHAR` (Start: `SHA-256`), `kette_seq BIGINT` (pro Mandant und Wirtschaftsjahr streng monoton). Ohne diese Felder im Datenmodell existiert die Kette nicht, sobald das Schema aus SPEC § 5 generiert wird
- Hash-Input kanonisch serialisiert (feste Feldreihenfolge, DECIMAL als String mit fixen Nachkommastellen, UTC-Zeitstempel):
  `hash = SHA-256(hash_prev ‖ Buchungskopf ‖ Anzahl der Positionen ‖ alle
  Buchungspositionen nach position_nr sortiert)` — einschließlich
  `stornobuchung_von_id`, `created_at`, `created_by`.

> **Umgesetzt am 04.09.2026 (Migration 0018). Die folgenden Präzisierungen sind
> verbindlich — die Formulierungen darüber waren an mehreren Stellen zu
> ungenau, um sie zweimal gleich umzusetzen.** Die Serialisierung heißt
> **FIBU-KETTE-1** und steht in `backend/app/services/kette.py`; ein
> eingefrorener Testvektor in `backend/tests/test_kette.py` hält sie fest.
>
> 1. **„Buchungskopf ohne storniert"** — das Feld `storniert` existiert nicht
>    (der Status wird abgeleitet). Gehasht werden 21 benannte Kopffelder,
>    aufgezählt als `KOPF_FELDER`. Ausgenommen sind vier: `hash` (das Ergebnis),
>    `hash_prev` (steht als erstes Feld davor), `id` (Surrogat; die Identität
>    trägt `UNIQUE (wj_id, beleg_nr)`, beide im Hash) und **`created_ip`**.
> 2. **`created_ip` ist bewusst draußen.** Die Spalte ist `INET`, und dafür gibt
>    es keinen sicheren Serialisierer: `host()` wirft die Netzmaske weg, sodass
>    `10.0.0.1` und `10.0.0.1/8` — zwei verschiedene gespeicherte Werte —
>    dieselbe Bytefolge ergäben. Eine echte Kollision, aus der Ferne auslösbar.
>    Vermerkt in `KORREKTUREN.md` als KETTE-01.
> 3. **„DECIMAL als String mit fixen Nachkommastellen"** — je Spalte: `betrag`,
>    `steuerbetrag`, `steuersatz`, `betrag_waehrung` zwei Stellen,
>    `umrechnungskurs` sechs. Eine globale Zwei-Stellen-Regel bildete die Kurse
>    1,234567 und 1,230000 auf denselben Hash ab. **Und: Der Serialisierer
>    rundet nicht, er verweigert.** Gemessen gegen die Datenbank des Projekts:
>    `'11.905'::numeric(15,2)` ergibt 11.91, `format(Decimal('11.905'), '.2f')`
>    ergibt '11.90'. Ein still gerundeter Wert wäre ein Hash, den die Zeile nie
>    trägt — und weil `buchung` unveränderbar ist, dauerhaft nicht reparierbar.
> 4. **„UTC-Zeitstempel"** — feste Form `YYYY-MM-DDTHH:MM:SS.ffffff+00:00`,
>    immer 32 Bytes. Ein naiver Zeitstempel wird abgewiesen: `astimezone` nähme
>    für ihn die Zeitzone des Prozesses, und derselbe Wert wäre auf einem
>    anderen Rechner ein anderer Hash — genau der Fall des quartalsweisen
>    Nachrechnens auf einem frischen Server.
> 5. **Feldrahmen** `TAG ‖ LÄNGE ‖ ':' ‖ NUTZLAST`, die Länge in **Bytes**.
>    Kein Trennzeichen und kein Join: `buchungstext` und `kursquelle` sind
>    freier Text, ein Nutzer kann jedes Trennzeichen hineinschreiben. Ohne
>    Längenpräfix ließen sich zwei verschiedene Buchungen auf dieselbe
>    Bytefolge abbilden.
> 6. **Startwert** je Kette:
>    `SHA-256("s16:fibuklar-kette-1" ‖ "u36:<mandant_id>" ‖ "u36:<wj_id>")`.
>    Ausdrücklich nicht NULL und nicht der Leerstring — `hash_prev` ist CHAR(64)
>    und blank-padded. An den Kettenkontext gebunden, damit ein Kettenanfang
>    nicht an eine andere Kette angestückelt werden kann.
> 7. **`hash_algo` = `SHA-256/kette-1`**, nicht `SHA-256`. Der Wert benennt die
>    Serialisierung **und** die Hashfunktion. `SHA-256` allein wäre kein
>    Versionsmechanismus: Ändert sich eine Regel der Serialisierung, ändert sich
>    jeder Hash, und das Label bliebe gleich.
> 8. **Kettenumfang** ist `(mandant_id, wj_id)` — Zeile 128 gilt, nicht der
>    Singular „Ketten-Kopf je Mandant" weiter unten. Ein Storno erbt das
>    Wirtschaftsjahr des Originals, bucht aber auf heute; ein Mandant hat also
>    mehrere gleichzeitig offene Ketten. Der externe Anker führt deshalb je
>    Mandant **eine Zeile je Kette**.
> 9. **Der Altbestand ist nicht nachholbar.** Migration 0018 fasst keine
>    bestehende Zeile an — `trg_buchung_unveraenderbar` weist jedes UPDATE ab.
>    `kette_seq IS NULL` heißt „vor Beginn der Kette erfasst"; der Prüfbericht
>    weist diese Zahl in **jeder** Antwort aus, auch in der guten.
> 10. **Die Kopplung der Audit-Kette an das `storniert`-Flag** (oben) ist
>    gegenstandslos, weil das Flag gestrichen wurde. Damit ist auch die Zusage
>    „Buchungskette und Audit-Kette zusammen decken alle zulässigen
>    Schreibvorgänge ab" derzeit unbelegt: Die `audit_log` ist append-only und
>    triggergeschützt, aber **nicht verkettet**.
- Weil ein Storno eine **neue** Buchung ist, bleibt die Kette rein append-only und muss nie neu berechnet werden
- **Externer Anker:** täglich wird der Ketten-Kopf je Mandant (letzter Hash + `kette_seq` + Zeitstempel) in ein separates, nur anhängendes Journal geschrieben, in den WORM-Bucket abgelegt **und dem Mandanten per E-Mail zugeschickt**. Ohne diesen Anker beweist die Kette nur interne Konsistenz — wer Schreibrechte auf die Tabelle hat (Betreiber, kompromittierter DB-Zugang), kann sie in Sekunden neu berechnen
- **Wirkung präzise formuliert:** die Kette macht Manipulation an alten Buchungen *nachweisbar*, sofern der Ketten-Kopf extern verankert ist — sie verhindert sie nicht
- **Prüfung:** Endpoint `GET /api/buchung/kette/pruefen` (realer Pfad unter dem Router-Präfix; **gebaut**, samt Testfall) plus nächtlicher Lauf (**offen** — im Projekt existiert kein Ausführer; als Betriebsaufgabe zu lösen, ein Host-cron gegen den Endpunkt mit Alarm bei `status` ungleich `in_ordnung`), der die Kette durchrechnet und Abweichungen alarmiert; der Testfall gehört in Sprint 0, nicht später (§ 146 Abs. 4 AO, § 158 AO — Beweiskraft der Buchführung)

**Zeitstempel:**
- `zeitstempel_gesehen` bei Beleg = Zeitpunkt der ersten Erfassung (nicht Rechnungsdatum!) — GoBD verlangt diesen Nachweis
- NTP-synchronisiert (PTB-Zeitserver oder Google Public NTP)

**Verfahrensdokumentation:**
- App generiert Vorlage die Nutzer anpasst
- Inhalt: Beschreibung der Prozesse, Kontrollen, Nutzer, Berechtigungen
- Als PDF, quartalsweise Erinnerung zur Aktualisierung

**GDPdU-Export (Z1, Z2, Z3):**
- Z1: Nur-Lesen-Zugriff (Prüfer bekommt Read-Only-Account) — MVP1
- Z2: Auswertung nach Vorgabe des Prüfers — MVP1
- Z3: Datenüberlassung (CSV im IDEA-Format) — **MVP0**

---

## 7. DSGVO

FibuKlar trägt zwei Hüte, die sauber auseinanderzuhalten sind: für die Buchhaltungsdaten der Kunden ist FibuKlar **Auftragsverarbeiter**, für die eigenen Account-, Abrechnungs- und Logdaten **Verantwortlicher**. Aus der Rolle folgt jeweils eine andere Pflicht.

**Block A — FibuKlar als Auftragsverarbeiter (Mandantendaten):**
- **AV-Vertrag** (Auftragsverarbeitung) mit jedem Kunden nach Art. 28 Abs. 3 DSGVO mit vollständigem Katalog lit. a–h: Weisungsbindung, Vertraulichkeit, TOM-Anlage, Unterauftragsverarbeiter-Liste (siehe unten), Unterstützungspflichten, Rückgabe/Löschung, Nachweis- und Auditrechte
- **Verarbeitungsverzeichnis nach Art. 30 Abs. 2 DSGVO** führen (fehlte bisher komplett)
- **DSFA:** DSFA-Bausteine für Kunden bereitstellen (Art. 28 Abs. 3 lit. f). Die DSFA nach Art. 35 DSGVO ist Pflicht des **Verantwortlichen**, also des Kunden — eine pauschale eigene „DSFA-Pflicht bei Finanzdaten" adressiert die falsche Rolle
- **Betroffenenrechte:** Auskunft (Art. 15), Berichtigung (Art. 16 — schwierig bei Buchungen, daher Storno-Vermerk), Löschung (Art. 17 — nur nach Aufbewahrungsfristen), Portabilität (Art. 20). FibuKlar liefert dafür Werkzeuge und Zuarbeit; erfüllt werden die Rechte vom Kunden als Verantwortlichem. Direkt an FibuKlar gerichtete Betroffenenanfragen werden an den Kunden weitergeleitet, nicht eigenständig beantwortet — sonst wird weisungswidrig verarbeitet (Art. 28 Abs. 3 lit. e und f)
- **Vertragsende:** vollständiger Export (GDPdU-/IDEA-Datensatz + Belegarchiv) für 30 Tage bereitstellen, danach Löschung bzw. Crypto-Shredding. Der Kunde wählt nach Art. 28 Abs. 3 lit. g zwischen Rückgabe und Löschung. Eine Weiterspeicherung darf nur weisungsgebunden bzw. auf Grundlage einer gesetzlichen Speicherpflicht erfolgen (ausdrückliche Ausnahme in lit. g), nie eigenmächtig. Für die Einhaltung seiner Aufbewahrungsfristen nach §§ 147 AO / 257 HGB bleibt der Kunde selbst verantwortlich

**Löschkonzept — fristbezogen, nicht vertragsbezogen:**
- **Fristbeginn nach § 147 Abs. 4 AO:** mit Schluss des Kalenderjahres, in dem die letzte Eintragung gemacht wurde bzw. die Unterlage entstanden ist — also **pro Wirtschaftsjahr und pro Aufbewahrungsklasse**, nicht ab Vertragsende. Ein Beleg aus 2026 ist Ende 2034 abgelaufen, unabhängig davon, ob 2027 oder 2033 gekündigt wird; der Anker „Vertragsende" speichert systematisch zu lange (Art. 5 Abs. 1 lit. e DSGVO)
- `frist_ende = 31.12.(Jahr der letzten Eintragung) + 10 Jahre` für Bücher, Aufzeichnungen, Journale, Konten, Jahresabschlüsse und Auswertungen (§ 147 Abs. 1 Nr. 1 AO)
- `frist_ende = 31.12.(Jahr der Entstehung) + 8 Jahre` für Buchungsbelege, Rechnungen, Belegdateien, OCR-Scans und E-Rechnungs-XML (§ 147 Abs. 1 Nr. 4 AO, § 14b Abs. 1 S. 1 UStG, § 257 Abs. 4 HGB)
- **Ablaufhemmung (§ 147 Abs. 3 S. 5 AO):** Flag `aufbewahrung_gehemmt` (Legal Hold) pro Mandant und Wirtschaftsjahr, das der Nutzer bei Prüfungsanordnung, Vorbehaltsfestsetzung nach § 164 AO, Einspruch oder Steuerstrafverfahren selbst setzt. Solange es gesetzt ist, ist Löschung technisch gesperrt
- **Keine vollautomatische Löschung:** Benachrichtigung 90 Tage vorher inkl. vollständigem Datenexport, dann **aktive Bestätigung** des Nutzers, erst dann Löschung. Ohne Bestätigung Verlängerung statt Löschung — eine Kalender-Automatik kann sonst mitten in einer Betriebsprüfung Beweismittel vernichten
- Erklär-Hint auf § 147 Abs. 3 S. 5 AO (Ablaufhemmung) — als Regel in `hint_regel` gepflegt, nicht als Freitextfeld an der Buchung — die Zielgruppe kennt diese Regel praktisch nie

**Unterauftragsverarbeiter (Art. 28 Abs. 2 und 4 DSGVO):**

| Dienstleister | Zweck | Datenkategorien | Verarbeitungsort | AVV-Status |
|---|---|---|---|---|
| Hetzner Online GmbH | Hosting, Backup-Storagebox | alle Mandanten- und Accountdaten | Nürnberg / Falkenstein (DE) | abzuschließen (Hetzner stellt Standard-AVV bereit) |
| Zahlungsdienstleister (Abos) | Abrechnung | Account-, Zahlungsdaten | offen | offen |
| Mailversender | Benachrichtigungen, Rechnungen, Ketten-Kopf-Mail | E-Mail-Adresse, Inhalte | offen | offen |
| Pwned-Passwords-API | Passwort-Leak-Check (k-Anonymity) | Hash-Präfix, kein Passwort | Drittland | zu bewerten und zu dokumentieren; Alternative: lokal gehosteter Hash-Range-Download |
| Cloud-OCR (geplant: Mistral OCR / Google Document AI) | OCR von Belegbildern | Belegbilder inkl. Mandanten- und Drittdaten | offen | vor Einbindung Prüfung inkl. Art. 44 ff. DSGVO |

- Serverstandorte Nürnberg/Falkenstein im Kunden-AVV als Verarbeitungsorte benennen
- Liste unter einer festen öffentlichen URL veröffentlichen und im Kunden-AVV als **allgemeine schriftliche Genehmigung** nach Art. 28 Abs. 2 S. 1 DSGVO referenzieren, mit 30-Tage-Vorabinformation und Widerspruchsrecht bei Wechsel
- **Definition of Done:** vor Einbindung jedes neuen Dienstleisters — insbesondere vor dem Wechsel von lokalem Tesseract auf einen Cloud-OCR-Dienst — verbindliche Prüfung inkl. Drittlandtransfer (Art. 44 ff. DSGVO). Google Document AI kollidiert mit der eigenen Regel „keine US-Cloud-Provider" und ist entweder explizit auszuschließen oder die Regel bewusst und dokumentiert zu ändern
- Ohne dokumentierte Kette ist weder das Verzeichnis nach Art. 30 Abs. 2 noch die Rechenschaftspflicht nach Art. 5 Abs. 2 DSGVO erfüllbar

> **Offen:** Auswahl von Zahlungsdienstleister und Mailversender — beide sind für den Abo-Betrieb bereits vorgesehen, aber noch nicht bestimmt; ohne Auswahl lassen sich Verarbeitungsort und AVV-Status nicht eintragen.

**Block B — FibuKlar als Verantwortlicher (eigene Daten):**
- Betrifft Accountdaten, Abrechnungsdaten, Application- und Zugriffslogs, Support-Kommunikation
- Rechtsgrundlage: Art. 6 Abs. 1 lit. b DSGVO (Vertragserfüllung) bzw. lit. f (berechtigtes Interesse, z. B. Missbrauchserkennung in Logs)
- **Verarbeitungsverzeichnis nach Art. 30 Abs. 1 DSGVO** führen
- Eigene Löschfristen je Datenart: Application-Logs 90 Tage (Kapitel 4); übrige Fristen siehe unten
- Eigene DSFA nur für Verarbeitungen prüfen, bei denen FibuKlar Verantwortlicher ist

> **Offen:** Löschfristen für Accountdaten, Support-Kommunikation und Abrechnungsdaten. Für die eigenen Rechnungs- und Buchungsunterlagen gelten die Klassen aus dem Löschkonzept (8 bzw. 10 Jahre); für Account- und Support-Daten ist die Frist noch festzulegen.

**Allgemein:**
- **Datenschutzerklärung:** ausführlich, IP-Speicherung, Cookies, Analytics
- **Kein Google Analytics** — stattdessen Plausible oder Umami (self-hosted, DSGVO-nativ)
- **Kein Google Fonts** (Selbst-hosten)

---

## 8. Angriffs-Vektoren die wir aktiv testen

- **SQL-Injection:** SQLAlchemy Prepared Statements, kein Raw SQL
- **XSS:** React escapt per default, plus Content-Security-Policy Header
- **CSRF:** SameSite=Strict + CSRF-Token bei State-ändernden Requests
- **Broken Access Control:** RLS + Test pro Endpoint
- **File-Upload-Angriffe:** MIME-Type-Detection, Größenlimits, Malware-Scan mit ClamAV
- **Rate Limiting:** pro IP und pro User (Redis-basiert)
- **Timing Attacks:** konstante Antwortzeit bei Login-Prüfung

---

## 9. Pen-Test & Externe Prüfung

**Vor erstem zahlendem Kunden:**
- Externer Pen-Test (2.000-4.000 €) — kleine dt. Anbieter: SySS, HackmanIT
- Bericht dokumentieren, Findings beheben, Retest

**Später (Zielgröße 100+ zahlende Kunden):**
- IDW PS 880 Software-Bescheinigung (5.000-15.000 €) — massives Vertriebsargument gegen DATEV
- ISO 27001 Zertifizierung (Overkill für Solo-Betrieb, aber Ziel)

---

## 10. Incident Response

Die Reihenfolge folgt der Rolle aus Kapitel 7. Art. 34 DSGVO enthält **keine** 72-Stunden-Frist, sondern verlangt „unverzüglich"; die 72 Stunden stehen ausschließlich in Art. 33 Abs. 1 und gelten nur für die Meldung an die Aufsichtsbehörde. Und als Auftragsverarbeiter meldet FibuKlar an den Verantwortlichen, nicht an die Behörde.

**Bei Sicherheitsvorfall:**
1. **Unverzüglich** (interne Zielvorgabe: innerhalb 24 h nach Kenntnis) alle betroffenen Kunden als Verantwortliche informieren, mit den Angaben nach Art. 33 Abs. 3 DSGVO: Art der Verletzung, betroffene Kategorien und ungefähre Zahl der Datensätze, wahrscheinliche Folgen, ergriffene Maßnahmen, Kontaktstelle — Rechtsgrundlage Art. 33 Abs. 2 DSGVO
2. **Für eigene Daten, bei denen FibuKlar Verantwortlicher ist** (Accountdaten, Abrechnung, Logs — Block B in Kapitel 7): Meldung an die zuständige Aufsichtsbehörde unverzüglich, möglichst binnen 72 h nach Kenntnis (Art. 33 Abs. 1); Benachrichtigung der Betroffenen unverzüglich bei voraussichtlich hohem Risiko (Art. 34 Abs. 1)
3. Kunden bei deren eigener Melde- und Benachrichtigungspflicht unterstützen (Art. 28 Abs. 3 lit. f)
4. Vorfall im Public Log dokumentieren
5. Root Cause Analysis
6. Änderungen an Codebase mit Post-Mortem

**Vorbereitet halten:**
- Vorlage-Notification-E-Mail an Kunden mit den Pflichtangaben nach Art. 33 Abs. 3
- Zuständige Aufsichtsbehörde namentlich eingetragen, mit Meldeformular-URL und Kontaktdaten — nicht als To-do stehen lassen
- Anwalt on speed dial

> **Offen:** Zuständige Aufsichtsbehörde konkret benennen — sie richtet sich nach dem künftigen Firmensitz, der noch nicht feststeht. Sobald der Sitz gewählt ist, Behörde, Meldeformular-URL und Kontaktdaten hier eintragen.

---

## 11. Barrierefreiheit (BFSG)

**Ziel: WCAG 2.1 AA** — auch wenn B2B strittig ist, gute Praxis.

- Semantisches HTML (kein `<div>` für Buttons)
- Tastaturbedienbarkeit (Tab-Reihenfolge, Fokus-Indikatoren sichtbar)
- Screenreader-Tests mit NVDA
- Kontrast mindestens 4.5:1 (Tailwind-Palette prüfen)
- `alt`-Texte, ARIA-Labels
- Formulare mit expliziten Labels + Fehler-Handling
- Playwright + Axe für automatisierte A11y-Tests
- **Barrierefreiheitserklärung** öffentlich verlinkt

---

## 12. Secrets-Management

Ohne diesen Abschnitt ist der Default-Pfad bei Docker Compose eine `.env`-Datei neben der Compose-Datei — damit hinge die gesamte Verschlüsselungsarchitektur aus Kapitel 1 an einer einzigen Klartextdatei auf genau dem Server, den ein Angreifer bereits hat.

- **Vollständige Geheimnisliste** mit Ablageort, Zugriffsberechtigten und Rotationsintervall: DB-Passwort, MinIO-Root-Credentials, Session-Signing-Key, SMTP-Zugang, SSE-C-Schlüssel (Kapitel 1), Application-Level-KEK (Kapitel 1), Backup-Passphrase (Kapitel 5)
- **Ablage** als Docker-Secrets oder über SOPS/age bzw. eine kleine Vault-Instanz — nicht in `.env`
- `.env`, `*.key`, `*.pem` in `.gitignore`, plus Pre-Commit-Hook mit **gitleaks**
- **Offline-Notfallkopie** von KEK und Backup-Passphrase außerhalb des Rechenzentrums (Papier, verschlossen verwahrt)
- **Dokumentiertes Rotationsverfahren** je Geheimnis, inklusive Vorgehen bei Kompromittierungsverdacht

### Rotation des Feldschlüssels

Umgesetzt in `backend/app/wartung/schluessel_rotieren.py`. Der Ablauf:

1. Neuen Schlüssel erzeugen: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. `FELD_ENCRYPTION_KEY` auf den neuen setzen, den bisherigen nach `FELD_ENCRYPTION_KEY_ALT`
3. `python app/wartung/schluessel_rotieren.py --probe` — rechnet alles durch und schreibt nichts. Er beweist, dass jedes verschlüsselte Feld mit den vorhandenen Schlüsseln lesbar ist
4. `python app/wartung/schluessel_rotieren.py --notiz "<Anlass>"`. Der Anlass ist Teil der Dokumentation und wird in `feld_schluessel.notiz` festgehalten
5. `FELD_ENCRYPTION_KEY_ALT` leeren und den alten Schlüssel vernichten, **auch in der Offline-Notfallkopie**. Ein aufbewahrter Altschlüssel ist ein zweiter Schlüssel zu denselben Daten und macht Schritt 4 wirkungslos

Was das Verfahren trägt und warum es so aussieht:

- **Zwischen Schritt 2 und 4 läuft die Anwendung weiter.** `MultiFernet` entschlüsselt mit jedem bekannten Schlüssel, verschlüsselt aber nur mit dem ersten. Ohne diese Eigenschaft wäre eine Rotation ein Ausfall: In der Sekunde des Wechsels wäre jedes Bestandsfeld unlesbar
- **Sie läuft in diesem Fenster aber nicht *richtig*.** Der Blindindex `geschenk.empfaenger_hmac` wird aus dem aktuellen Schlüssel abgeleitet; mit einem neuen trifft `WHERE empfaenger_hmac = :e` keine Bestandszeile mehr. Die Freigrenze des § 4 Abs. 5 S. 1 Nr. 1 EStG fände zu jedem Empfänger keine Vorgeschenke und liefe still ins Leere. Deshalb hält `feld_schluessel` (Migration 0027) einen Fingerabdruck des Schlüssels fest, unter dem die Indizes gebildet sind, und die Anwendung prüft ihn beim Start: in Produktion ein Startabbruch, in der Entwicklung eine Warnung. Das Fenster soll kurz sein
- **Der Fingerabdruck ist kein Geheimnis:** ein HMAC über eine feste Probe. Er wechselt mit dem Schlüssel, gibt ihn aber nicht preis — anders als eine Prüfsumme über den Schlüssel selbst, die einen Rateangriff erst ermöglichte. Die Anwendung darf ihn nur lesen; geschrieben wird er allein vom Rotationswerkzeug als Eigentümerin der Tabellen
- **Die Spaltenliste kommt aus `information_schema`,** nicht aus einer gepflegten Aufzählung. Eine übersehene `_enc`-Spalte bliebe auf dem alten Schlüssel und wäre nach Schritt 5 für immer unlesbar. Die Blindindizes lassen sich so nicht finden (aus `empfaenger_hmac` geht die Quellspalte nicht hervor) und stehen in `BLINDINDIZES`; ein Test prüft diese Liste gegen den Katalog
- **Ein Feld, das mit keinem bekannten Schlüssel aufgeht, bricht den Lauf ab** und wird nicht stillschweigend übersprungen — zusammen mit der vollständigen Aufstellung, welche Spalten betroffen sind. Nur mit `--unlesbare-ueberspringen` läuft die Rotation trotzdem; diese Felder sind dann dauerhaft unlesbar, was bei aufbewahrungspflichtigen Aufzeichnungen (§ 147 AO) eine Entscheidung mit Folgen ist
- **Alles liegt in einer Transaktion.** Eine halb rotierte Geschenktabelle wäre schlimmer als eine gar nicht rotierte: Ein Teil der Zeilen trüge den neuen Blindindex, der Rest den alten, die Kumulierung je Empfänger zerfiele in zwei Gruppen und die Freigrenze rechnete zu niedrig — ohne Fehlermeldung
- **Bei Kompromittierungsverdacht** gilt derselbe Ablauf, mit `--notiz` als Vermerk des Anlasses. Er ersetzt nicht die Bewertung, ob eine Meldung nach Art. 33 DSGVO fällig ist

Die unveränderbaren Tabellen `bewirtung` und `geschenk` tragen verschlüsselte Spalten. Das Werkzeug schaltet ihre Trigger für den Lauf ab und mit `ENABLE ALWAYS TRIGGER` wieder ein — nicht mit `ENABLE TRIGGER`, das sie auf ORIGIN zurücksetzt und per `session_replication_role = replica` umgehbar macht. Am Ende steht dieselbe Nachprüfung wie in den Migrationen 0025 und 0026. Das Umschlüsseln ist keine Änderung der Aufzeichnung im Sinne des § 146 Abs. 4 AO: Der aufgezeichnete Inhalt bleibt Zeichen für Zeichen derselbe, nur seine Ablageform ändert sich

---

## 13. Supply-Chain-Sicherheit

Der Stack besteht aus Python/FastAPI/SQLAlchemy, Next.js 15 mit npm-Abhängigkeitsbaum, einem Java-Prozess (mustangproject, per subprocess), Tesseract, ClamAV, MinIO und PostgreSQL. Ohne automatisiertes Scanning und feste Patch-Kadenz ist der einmalige Pen-Test aus Kapitel 9 nach sechs Monaten wertlos; für den Nachweis der TOM ist die regelmäßige Überprüfung ausdrücklich Bestandteil (Art. 32 Abs. 1 lit. d DSGVO).

- **Dependabot oder Renovate** aktiv
- **`pip-audit` und `npm audit` als CI-Gate** — Build bricht bei HIGH/CRITICAL
- **Trivy-Scan** der Container-Images vor jedem Deploy
- Basis-Images **per Digest gepinnt** statt `:latest`
- **SBOM (CycloneDX)** je Release archiviert
- **Patch-Kadenz:** Sicherheitsupdates innerhalb 7 Tagen, kritische innerhalb 48 h; `unattended-upgrades` auf dem Host
- **XML-Parsing härten:** mustangproject in einem eigenen Container ohne Netzwerkzugang und mit deaktivierter DTD-/External-Entity-Auflösung ausführen (XXE- und Deserialisierungsfläche beim Parsen fremder XRechnungs-XML), ebenso den lxml-Parser mit `resolve_entities=False`, `no_network=True`

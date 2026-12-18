# FibuKlar

Buchhaltung für Freiberufler und Kleinunternehmer mit Einnahmen-Überschuss-Rechnung (EÜR): Belege einsammeln, buchen, Umsatzsteuer-Voranmeldung, Anlage EÜR, BWA und eine Einkommensteuer-Übersicht. Selbst gehostet, mit Schnittstellen für KI-Agenten.

**Live-Demo mit erfundenen Daten:** https://fibuklar.hakanai.de (ohne Anmeldung, wird nachts zurückgesetzt)

![Übersicht der Demo](docs/bilder/uebersicht.png)

> Kein Ersatz für Steuerberatung. Die offenen fachlichen Punkte stehen in [`docs/STEUERBERATER_PRUEFLISTE.md`](docs/STEUERBERATER_PRUEFLISTE.md).

## So ist es entstanden

Ich baue FibuKlar mit **Claude Code**. Die KI schreibt den Code, ich steuere: Ich gebe die Fachregeln und Architekturentscheidungen vor, prüfe die Ergebnisse fachlich und entscheide, was gebaut wird. Mein Hintergrund dafür: 8 Jahre IT-Soldat bei der Bundeswehr und Erfahrung aus einer Steuerkanzlei (Finanzbuchführung, Umsatzsteuer-Voranmeldungen, DATEV).

Wie die KI geführt wird, steht in [`CLAUDE.md`](CLAUDE.md). Die wichtigsten Regeln daraus:

- **Beträge nie als Gleitkommazahl**, immer `Decimal` bzw. `NUMERIC(15,2)`.
- **Buchungen sind unveränderbar**, erzwungen per Datenbank-Trigger und nicht nur im Code. Korrigiert wird nur per Stornobuchung.
- **Nichts erfinden:** Kontonummern, Steuerschlüssel, Kennziffern und Grenzbeträge kommen aus Primärquellen. Was nicht belegt ist, ist als `verifiziert = false` markiert und wird beim Buchen sichtbar gewarnt.
- **Jede neue Funktion nur mit Test.**

## Was die App kann

- **Belege:** Upload, Texterkennung, Lesen von E-Rechnungen (XRechnung, ZUGFeRD), Erkennung von Dubletten, Kontovorschlag
- **Buchen:** Buchungssatz aus Kopf und Positionen (gemischte Steuersätze in einer Buchung), Schnellbuchung, Storno, Journal und Kontenblätter
- **Bank:** CSV-Import mit automatischer Spaltenerkennung, Regeln für wiederkehrende Umsätze
- **Auswertungen:** Umsatzsteuer-Voranmeldung, Anlage EÜR, BWA, Einblick-Diagramm, Abschluss mit Abschreibungslauf
- **Steuerlogik:** Bewirtung und Geschenke mit Abzugsgrenzen, unentgeltliche Wertabgaben, Anlagegüter mit AfA-Methoden, Fremdwährung mit amtlichen Kursen
- **Einkommensteuer-Übersicht** mit Tarif, Pauschbeträgen und Nachweisen
- **KI-Agenten:** eigene Agenten-API mit Zugängen und Rechten ([`docs/AGENT_API.md`](docs/AGENT_API.md)) und ein MCP-Server für Claude Desktop ([`docs/KI_MCP.md`](docs/KI_MCP.md)). Die KI schlägt vor, gebucht wird erst nach Freigabe.

## Sicherheit und Nachvollziehbarkeit

- Zwei Datenbank-Rollen: Die Anwendung verbindet ohne Tabelleneigentum und kann die Trigger deshalb nicht abschalten.
- Hash-Kette über alle Buchungen (§ 146 Abs. 4 AO), Prüfer im Code
- Personenbezogene Felder auf Anwendungsebene verschlüsselt, mit Schlüsselrotation
- Passwörter mit Argon2id, Zwei-Faktor-Anmeldung (TOTP), Sitzungen mit Ablauf, Ratenbegrenzung
- Details: [`docs/SECURITY.md`](docs/SECURITY.md)

## Aufbau

```
Browser ──> Next.js-Frontend (React, Tailwind)
               │  /api
               ▼
            FastAPI-Backend ──> PostgreSQL 16 (Trigger, Rollen, Hash-Kette)
               │            └─> MinIO (Belegablage über die S3-API)
               └─ mcp_server.py ──> Claude Desktop / eigene Agenten
```

| Teil | Technik |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic (52 von Hand geprüfte Migrationen), Pydantic |
| Datenbank | PostgreSQL 16 |
| Frontend | Next.js 16, React 19, TypeScript, Tailwind |
| Tests | pytest, 1.174 Testfälle in 85 Dateien |
| Betrieb | Docker, eigener Server |

## Lokal starten

```bash
docker compose up -d                 # PostgreSQL und MinIO
cd backend
cp .env.example .env                 # Zugangsdaten eintragen
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --port 8400

cd ../frontend
npm install && npm run dev           # http://localhost:3000
```

Tests: `cd backend && pytest` (braucht eine eigene Testdatenbank, siehe `.env.example`).

## Hinweise

- Interne Planungsdokumente (Sprint-Plan, Spezifikation, Korrekturliste) sind nicht Teil dieses Repositorys. Verweise darauf im Code bleiben als Kontext stehen.
- Alle Daten in Tests und Demo sind erfunden.
- Die Testdateien in `backend/tests/beispiele/` stammen aus den öffentlichen Beispielen von KoSIT und Mustang (E-Rechnung).
- Gestaltung angelehnt an die Vorlage „Ledgerline“ aus RoboNuggets Design Systems (CC BY 4.0, skool.com/robonuggets).

## Lizenz

Alle Rechte vorbehalten. Der Code ist zum Ansehen veröffentlicht, nicht zur Weiterverwendung.

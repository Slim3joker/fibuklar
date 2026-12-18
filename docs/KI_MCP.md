# KI-Anbindung über MCP (Slice 1)

Stand 19.09.2026. Nicht Teil von `EUR_MVP0.md`; als eigenes Vorhaben
zugeschnitten und rückgefragt.

## Was es ist

FibuKlar stellt sich als **MCP-Server** zur Verfügung. Der Nutzer verbindet
**seine eigene KI** (z. B. Claude Desktop) damit. FibuKlar braucht kein
eigenes Modell und keinen Schlüssel bei einem Anbieter; die Intelligenz sitzt
beim Client, FibuKlar liefert Werkzeuge und Korrektheit. Damit verlässt kein
Mandantendatum FibuKlar in Richtung eines Dienstes, den FibuKlar betreibt —
die Entscheidung, welche KI Daten sieht, trifft der Nutzer selbst.

Sprache kommt gratis: Sprache-zu-Text macht der Client, FibuKlar sieht Text.

## Leitplanken (aus den harten Regeln)

1. **Es wird nicht gebucht.** Alle Werkzeuge lesen oder rechnen vor. Der
   Buchungssatz aus `buchung_vorschlagen` wird in der Erfassungsmaske
   geprüft und dort freigegeben. Wie beim Bankimport: der Import bucht nicht.
2. **Nichts erfinden.** `buchung_vorschlagen` weist unbekannte Konten und
   Steuerschlüssel ab, statt sie zu ersetzen. Alles, was im Stamm
   `verifiziert = false` trägt, kommt als `vorbehalte` zurück.
3. **Ein Rechner, ein Nutzer.** Der Server verbindet die lokale Datenbank
   mit einem Mandanten. Mehrbenutzer-Anmeldung (Token je Nutzer) ist Slice 2.

## Werkzeuge

| Werkzeug | Tut |
|---|---|
| `mandanten` | listet die Mandanten der Installation |
| `kategorien(jahr)` | Alltagssprache-Kategorien mit Konto, Steuerschlüssel, EÜR-Zeile |
| `konten_suchen(suchtext)` | SKR03 nach Nummer oder Bezeichnung |
| `offene_belege` | Belege ohne Buchung mit sicher gelesenem Datum/Betrag |
| `eur_stand(jahr)` | Anlage EÜR nach Buchungsstand, als Vorschau gekennzeichnet |
| `vorschlaege_offen` | was in FibuKlar noch auf Freigabe wartet |
| `buchung_vorschlagen(datum, zeilen, buchungstext, eingabe_text)` | rechnet den Satz vor und legt ihn als Vorschlag ab, bucht nicht |

Die Fachlogik liegt in `backend/app/ki/werkzeuge.py` (pytest-geprüft,
`tests/test_ki_werkzeuge.py`), der Transport in `backend/mcp_server.py`.

## Der Weg vom Vorschlag zur Buchung

`buchung_vorschlagen` legt den Satz in der Tabelle `ki_vorschlag` ab
(Migration 0023) — mit den Zeilen, dem vorgerechneten Satz, Vorbehalten,
Warnungen und dem wörtlichen Satz des Nutzers (`eingabe_text`), damit später
nachvollziehbar ist, warum das Modell so buchen wollte. Ein Satz, der nicht
aufgeht, wird abgelegt und als solcher gekennzeichnet; das Modell rundet
nichts zurecht.

In FibuKlar erscheint der Vorschlag unter **KI-Vorschläge** (`/ki`). Dort
gibt ein Mensch frei oder verwirft mit Grund. Freigeben bucht über
`buchen.buchen_zeilen`, denselben Weg wie Erfassungsmaske und Bankimport —
und rechnet dabei gegen die Stammdaten des Freigabetags neu. Die Buchung ist
danach unveränderbar, deshalb kommen die Warnungen bei der Freigabe noch
einmal. Dienst: `backend/app/ki/vorschlaege.py`, Schnittstelle
`backend/app/api/ki.py`, Tests `tests/test_ki_vorschlaege.py`.

## Claude Desktop anbinden

Voraussetzung: Postgres läuft, `backend/.env` ist gefüllt (`DATABASE_URL`,
`FELD_ENCRYPTION_KEY`, `MINIO_*`), `mcp` ist im venv installiert
(`pip install -e .` im Ordner `backend`).

In der Claude-Desktop-Konfiguration (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "fibuklar": {
      "command": "C:\\pfad\\zu\\fibuklar\\backend\\.venv\\Scripts\\python.exe",
      "args": ["mcp_server.py"],
      "cwd": "C:\\pfad\\zu\\fibuklar\\backend",
      "env": {
        "FIBUKLAR_MCP_MANDANT_ID": "<UUID des Mandanten, nur nötig bei mehreren>"
      }
    }
  }
}
```

Gibt es genau einen Mandanten, kann `env` entfallen. Bei mehreren ohne
Vorgabe antwortet der Server mit der Auswahl, statt zu raten.

Von Hand prüfen:

```
cd backend
.venv\Scripts\python.exe mcp_server.py
```

Der Prozess wartet dann auf stdin (MCP über stdio). Alle Konsolenausgaben
der Anwendung gehen auf stderr, weil stdout dem Protokoll gehört.

## Seit 17.10.2026: Agent-Zugang per Token

Für Programme ohne Mensch davor (Beleg-Transport aus Paperless, Beleg-Bot)
gibt es neben dem MCP-Server die HTTP-Schnittstelle `/api/agent` mit einem
Token je Bot: Belege einliefern und Vorschläge **zu einem Beleg** ablegen,
nie buchen. Ihre Vorschläge erscheinen unter `/ki` mit der Quelle `AGENT`,
samt Beleg, Konfidenz, Begründung und Fundstellen. Beschreibung in
`docs/AGENT_API.md`, Abweichungen in `docs/KORREKTUREN.md` (AGENT-01).

Für den MCP-Weg hat sich dabei zweierlei geändert: Eine Zeile mit anderen
Feldern als `konto`, `soll_haben`, `betrag`, `steuerschluessel` wird
abgewiesen (ein `steuersatz` fiel bisher still weg, und die Buchung hatte
keine Steuer), und die Vorschau rechnet mit dem Mandanten — die
Kleinunternehmer-Sperre kommt damit schon als Warnung beim Vorschlag.

## Was ausdrücklich nicht in Slice 1 ist

- ein `buchen`-Werkzeug (auch nicht mit Bestätigung); Entscheidung vom
  19.09.2026: Staging in `ki_vorschlag`, Freigabe in der Oberfläche
- Beleg an einen Vorschlag hängen (die Freigabe nimmt eine `beleg_id`
  entgegen, die Oberfläche bietet es noch nicht an)
- CSV- und Beleg-Übergabe über MCP (die Dienste existieren, `bank_csv`,
  `beleg_vorschlag`)
- Mehrbenutzer-Auth, Betrieb über Netz
- ein eingebautes Chat-Fenster (nur mit EU-/lokalem Modell denkbar)

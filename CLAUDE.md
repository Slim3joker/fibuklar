# FibuKlar — Kontext für Claude Code

Deutsche Buchhaltungs-App für EÜR-Freelancer und Kleinunternehmer.
Solo-Projekt von Hakan. Der Code entsteht mit Claude Code, Hakan gibt die Fachregeln vor und prüft.

## Vor dem Arbeiten lesen

- `docs/SECURITY.md` — bei allem, was Daten anfasst
- `docs/E_RECHNUNG.md` — E-Rechnung (XRechnung/ZUGFeRD)
- `docs/AGENT_API.md` / `docs/KI_MCP.md` — Zugänge für KI-Agenten
- `docs/STEUERBERATER_PRUEFLISTE.md` — was noch fachlich geprüft werden muss

Die Spezifikation wurde vor dem Bauen in einem Review mit 74 bestätigten
Befunden korrigiert.

## Harte Regeln

- **Beträge immer `Decimal` / `NUMERIC(15,2)`, nie `float`.** Ein Rundungsfehler ist ein GoBD-Verstoß.
- **Buchungen sind unveränderbar.** Kein UPDATE, kein DELETE — erzwungen per DB-Trigger, nicht nur im Code. Korrektur ausschließlich per Stornobuchung mit Referenz.
- **Deutsche Fachbegriffe im Code:** Mandant, Buchung, Beleg, Konto, Wirtschaftsjahr. Nicht Client/Posting/Receipt/Account. Steuerberater und Prüfer lesen den Code später mit.
- **Jedes DB-Modell braucht im Docstring die Norm, die es motiviert** (z. B. „Beleg.datei_hash — GoBD Unveränderbarkeit"). Das ist Compliance-Dokumentation.
- **Migrations werden von Hand geschrieben und geprüft**, nie blind autogeneriert.
- **Sensible Felder** (USt-ID, Steuernummer, IBAN) application-level verschlüsselt.

## Die Regel, die über allen steht: nichts erfinden

Kontonummern, Buchungsschlüssel, UStVA-Kennziffern, Fristen und Betragsgrenzen
werden **nie** aus dem Gedächtnis gesetzt. Entweder gegen eine Primärquelle
belegt — oder als unverifiziert markiert und der Nutzer wird gewarnt.

Der Spec-Review hat genau hier den schwersten Fehler gefunden: Die ursprüngliche
Steuerschlüssel-Tabelle mappte die 7-%-Umsatzsteuer auf Konto 1776, das ist die
19-%-Umsatzsteuer. Hätte man das gebaut, wären bei jedem Mandanten mit
ermäßigten Umsätzen sämtliche Voranmeldungen falsch gewesen — unbemerkt, bis
zur Betriebsprüfung.

Technisch umgesetzt in der Spalte `steuerschluessel.verifiziert`: Ein Schlüssel
mit `false` wird beim Buchen sichtbar als ungeprüft gekennzeichnet und nicht
automatisch vorgeschlagen. Neue Schlüssel kommen über
`backend/app/seed/steuerschluessel_offen.csv` herein, nachdem Hakan sie in der
Kanzlei gegen DATEV geprüft hat.

## Architektur-Entscheidungen, die nicht verhandelbar sind

**Buchung = Kopf + Positionen.** Nicht ein Soll- und ein Habenkonto pro Zeile.
Sonst ist keine Rechnung mit gemischten Steuersätzen buchbar und auch nicht der
Bewirtungs-Buchungssatz, der als Vorzeigefall des Erklär-Hint-Systems dient.
Steuerschlüssel, Steuersatz und Steuerbetrag hängen an der **Position**.

**Stornostatus wird abgeleitet, nicht gespeichert.** Über
`stornobuchung_von_id` und die View `buchung_status`. Ein nachträglich gesetztes
`storniert`-Flag wäre genau der UPDATE, den die Unveränderbarkeit verbietet.

**Aufbewahrung in zwei Klassen.** 8 Jahre für Belege und Rechnungen
(§ 147 Abs. 1 Nr. 4 AO, § 14b UStG), 10 Jahre für Bücher und Aufzeichnungen
(§ 147 Abs. 1 Nr. 1 AO). Als Spalte `aufbewahrungsklasse`, nicht als Konstante.

## Tests

Neue Backend-Features nur mit pytest-Test. Ziel 90 % Coverage.
Buchungslogik zusätzlich mit Property-Based-Tests (hypothesis) — insbesondere:
Soll gleich Haben, Steuerbetrag konsistent zum Satz, keine Rundungsdrift bei
Splitbuchungen.

Zwei Tests gelten als Regressionsschutz für den Spec-Review:
1. Das Bewirtungsbeispiel der Spezifikation (§ 7) muss als **ein** Buchungskopf mit vier
   Positionen speicherbar sein.
2. Kein Steuersatz zeigt auf zwei Schlüssel, kein Konto auf zwei Steuersätze.

## Modul-Regel

- Core: Mandant, Konto, Buchung, Beleg, Audit, Auth
- `ust/` USt-spezifisch · `eur/` EÜR-Auswertungen · `erech/` E-Rechnung
- `oss/` OSS/IOSS · `bank/` Bank-Import (MVP0.5) · `bilanz/` später

DB-Tabellen bekommen den entsprechenden Präfix. Der Core hat keinen.

## Kein Feature-Kriechen

Steht ein Vorschlag nicht im Sprint-Plan, erst zurückfragen, ob das
wirklich jetzt gebraucht wird.

## Was nicht in dieses Projekt gehört

- KassenSichV/TSE (keine Bar-Kassen-Zielgruppe)
- Rechnungen schreiben (Nutzer haben dafür eigene Tools)
- Konzern-Features
- Google Analytics, Google Fonts, US-Cloud-Provider (DSGVO)

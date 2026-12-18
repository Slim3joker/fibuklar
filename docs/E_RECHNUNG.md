# E-Rechnung-Modul (XRechnung / ZUGFeRD)

**Rechtsgrundlage:** UStG § 14 Abs. 1 S. 2 ff. (novelliert durch Wachstumschancengesetz), § 27 Abs. 38 UStG (Übergangsregelungen)

**Zeitplan Gesetzgeber:**

| Zeitpunkt | Pflicht | Ausnahmen |
|-----------|---------|-----------|
| **seit 01.01.2025** | Alle im Inland ansässigen B2B-Unternehmer müssen E-Rechnungen **empfangen** können. Papier & PDF sind keine "E-Rechnungen" mehr — sie sind "sonstige Rechnungen". | keine — die Empfangspflicht trifft auch Kleinunternehmer nach § 19 UStG |
| **ab 01.01.2027** | E-Rechnungs-**Versand** verpflichtend, wenn der **Gesamtumsatz 2026 i. S. d. § 19 Abs. 3 UStG** über 800.000 € lag (Gesamtumsatz inkl. steuerfreier Umsätze — **nicht** der B2B-Umsatz und **nicht** der Gewinn) | Ausnahmen 1–5 unten; zusätzlich EDI-Übergangsregelung bis 31.12.2027 |
| **ab 01.01.2028** | E-Rechnungs-Versand verpflichtend für alle übrigen im Inland ansässigen B2B-Unternehmer | Ausnahmen 1–4 unten — die Versandpflicht trifft Kleinunternehmer **nie** |

**Ausnahmen von der Versandpflicht:**
1. **Kleinunternehmer nach § 19 UStG** sind nach **§ 34a UStDV dauerhaft** von der Pflicht zur Ausstellung einer E-Rechnung befreit. "Ab 2028 alle B2B" ist für sie schlicht falsch. Die **Empfangspflicht** gilt für sie dagegen sehr wohl.
2. **Kleinbetragsrechnungen bis 250 €** (§ 33 UStDV) und **Fahrausweise** (§ 34 UStDV).
3. **Steuerfreie Umsätze nach § 4 Nr. 8 bis 29 UStG**.
4. Die Pflicht greift **nur zwischen im Inland ansässigen Unternehmern**. Leistungen an Endverbraucher (B2C) und ins Ausland bleiben außen vor.
5. **EDI-Übergangsregelung** bis 31.12.2027.

**Konsequenz für die App:** Die Versandpflicht wird als Regel `versandpflicht_ab(mandant, jahr)` an das bereits vorhandene Mandantenfeld `besteuerungsart: enum('SOLL','IST','KLEINUNTERNEHMER')` gehängt — bei `KLEINUNTERNEHMER` dauerhaft "keine Pflicht", sonst Prüfung gegen den Gesamtumsatz des Vorjahres nach § 19 Abs. 3 UStG. Schwelle (800.000 €) und Stichjahr (2026) als konfigurierbare Seed-Daten, **nicht hartcodiert**. Eine pauschale Warnung "Sie müssen ab 2028 E-Rechnungen versenden" darf einem Kleinunternehmer nie angezeigt werden — sie wäre eine Falschaussage.

**Warum das gut für FibuKlar ist:** E-Rechnung-XML einlesen ist **präziser als OCR**. Strukturierte Daten → nahezu 100 % korrekte Buchungsvorschläge. Wir bauen aus einer gesetzlichen Pflicht einen UX-Vorteil.

---

## Formate

**XRechnung** (rein XML, XML nach EN 16931 + deutsche Extension):
- Meistens B2G (Behörden)
- Format: CII (Cross Industry Invoice) oder UBL (Universal Business Language)
- Dateiendung: `.xml`

**ZUGFeRD** (Hybrid PDF/A-3 mit eingebettetem XML):
- Menschenlesbares PDF + maschinenlesbares XML
- Am weitesten verbreitet in B2B
- Profile: MINIMUM, BASIC WL, BASIC, EN 16931 (Comfort), EXTENDED sowie das im ZUGFeRD-Paket mitgeführte XRechnung-Profil (kein ZUGFeRD-Profil im engeren Sinn)

**Achtung — nicht jedes ZUGFeRD-Profil ist eine E-Rechnung i. S. d. § 14 UStG:**
- ZUGFeRD entspricht der EN 16931 erst **ab Version 2.0.1** und **ausdrücklich mit Ausnahme der Profile MINIMUM und BASIC WL**. Diese beiden enthalten keine Positionsdaten bzw. keine vollständigen Rechnungspflichtangaben und sind reine Buchhaltungsdatensätze — umsatzsteuerlich "sonstige Rechnung". ZUGFeRD 1.0 und 2.0 (vor 2.0.1) erfüllen die Definition ebenfalls nicht.
- Deshalb im Datenmodell zwei getrennte Felder: `format` (technisch, alle Profile) und `ist_erechnung_ustg BOOLEAN` (rechtliche Einstufung). `ist_erechnung_ustg = true` nur bei Profil BASIC, EN 16931 (Comfort), EXTENDED oder XRechnung **und** Version ≥ 2.0.1.
- Der Parser liest die Profilkennung aus `GuidelineSpecifiedDocumentContextParameter/ID` (z. B. `urn:factur-x.eu:1p0:minimum` gegenüber `urn:cen.eu:en16931:2017`) und die ZUGFeRD-Version aus demselben Kontext.
- Bei MINIMUM, BASIC WL oder Version < 2.0.1: als Beleg-Typ "sonstige Rechnung" erfassen und im UI warnen: "Dieses ZUGFeRD-Profil erfüllt die gesetzliche E-Rechnungs-Definition nicht."
- **Kein Grund, den Vorsteuerabzug zu versagen:** Enthält der PDF-Bildteil alle Pflichtangaben nach §§ 14, 14a UStG, ist der Beleg eine wirksame sonstige Rechnung und in der Übergangszeit (bzw. bei nach § 34a UStDV befreiten Ausstellern) zulässig. Es geht hier um die korrekte Klassifikation, nicht um einen Steuerschaden.

**Nicht E-Rechnung (sonstige Rechnungen — in der Übergangszeit weiterhin erlaubt, bei den Ausnahmen oben dauerhaft):**
- Reines PDF
- Papier
- E-Mail-Text
Diese heißen "sonstige Rechnungen". Sie werden im regulären B2B zum Auslaufmodell, bleiben für Kleinunternehmer (§ 34a UStDV), Kleinbetragsrechnungen, Fahrausweise, steuerfreie Umsätze nach § 4 Nr. 8–29 UStG sowie B2C und Auslandsleistungen aber dauerhaft zulässig.

---

## Zustimmung

| Rechnungsform | Zustimmung des Empfängers |
|---------------|---------------------------|
| E-Rechnung (strukturiert, EN 16931) | **nicht erforderlich** — der Empfänger muss sie seit 01.01.2025 dulden; ein einfaches E-Mail-Postfach genügt als Empfangsweg |
| Sonstige Rechnung in elektronischem Format (klassische PDF-Rechnung) | **erforderlich** (§ 14 Abs. 1 UStG) |
| Papier | nicht erforderlich |

- Die Zustimmung ist **formfrei** und kann konkludent erteilt werden — durch widerspruchslose Entgegennahme, Bezahlung der Rechnung oder eine AGB-Klausel. Ein dokumentierter Nachweis ist gesetzlich **nicht** gefordert.
- Das Zustimmungserfordernis betrifft die **Übermittlungsform**, nicht den Rechnungsinhalt. Die Pflichtangaben nach § 14 Abs. 4 UStG und damit der Vorsteuerabzug des Empfängers bleiben unberührt.
- **MVP0 (Empfang):** Die App muss auch E-Rechnungen verarbeiten können, die der Nutzer nie angefordert hat. Eine E-Rechnung kann nicht mit dem Argument "nicht zugestimmt" zurückgewiesen werden.
- **Sonderfall für unsere Zielgruppe:** Die Duldungspflicht gilt nur, soweit die Verpflichtung nach § 14 Abs. 2 S. 2 Nr. 1 UStG besteht. Versendet ein nach § 34a UStDV befreiter **Kleinunternehmer freiwillig** eine E-Rechnung, greift die Ausnahme des Halbsatzes nicht — dann ist die Zustimmung des Empfängers nach dem Wortlaut weiterhin erforderlich. Genau diese Konstellation ist für FibuKlar die häufigere.
- **MVP1 (Versand):** am Debitor die Komfortfelder `zustimmung_sonstige_rechnung BOOLEAN` und `zustimmung_erteilt_am` führen und beim PDF-Versand ohne Kennzeichen einen Hinweis anzeigen — **kein harter Versand-Blocker**, weil die Zustimmung formfrei und konkludent möglich ist.

---

## MVP0-Scope: Empfang

**Erforderlich:**
1. **Upload-Detection:** Prüft ob hochgeladene Datei E-Rechnung ist
   - PDF öffnen, nach eingebettetem `factur-x.xml` / `ZUGFeRD-invoice.xml` suchen (PDF/A-3 Attachment)
   - XML direkt: Root-Element prüfen (`CrossIndustryInvoice`, `Invoice`)
2. **XML-Parser:** Extraktion aller Rechnungsdaten
   - Rechnungsnummer, -datum, Leistungsdatum
   - Verkäufer (Name, Anschrift, USt-ID)
   - Käufer (unser Mandant)
   - Käuferreferenz **BT-10** (Buyer reference): bei B2G die **Leitweg-ID der Behörde**, im B2B eine frei vereinbarte Referenz (Bestellnummer, Kostenstelle) oder leer
   - Profilkennung und Formatversion (für `ist_erechnung_ustg`, siehe Abschnitt "Formate")
   - Positionen mit Menge, Einzelpreis, Steuersatz
   - Steuersummen pro Steuersatz
   - Zahlungsbedingungen (SEPA, Skonto, Fälligkeit)

   **Zur Leitweg-ID:** Sie ist eine reine Adressierungs-/Routing-Kennung für öffentliche Auftraggeber (B2G) und wird in BT-10 übertragen. Sie identifiziert **immer den Rechnungsempfänger** (die Behörde). Eine "Leitweg-ID des Verkäufers" gibt es fachlich nicht — der Parser darf sie nicht suchen. Für den **Empfang** von E-Rechnungen braucht ein Freelancer keine eigene Leitweg-ID; ein E-Mail-Postfach genügt (`erech_empfangs_email` am Mandanten). Was im B2B als Routing-Adresse dient, ist die Peppol-Participant-ID mit EAS-Schema (`peppol_participant_id`, `peppol_eas_schema` am Mandanten, nullable, erst in Phase 2 befüllt). Beim **Versand an Behörden** ist die Leitweg-ID Pflichtfeld am **Debitor** (Kunde), nicht am Mandanten.
3. **Buchungsvorschlag:** Direkt aus XML generiert
   - Verkäufer → Kreditor (oder Sammel-1610)
   - Positions-Kategorien → Aufwandskonto vorschlagen (KI-Klassifikation oder Regel)
   - Steuerschlüssel automatisch aus XML-Steuersatz: 19 % Vorsteuer → **BU 9** (Konto 1576), 7 % Vorsteuer → **BU 8** (Konto 1571), Reverse Charge § 13b 19 % mit Vorsteuerabzug → **BU 94**, steuerfrei mit Vorsteuerabzug → **BU 1** (kein USt-Konto)
   - Der Vorschlag wird als Kopf-/Positions-Struktur erzeugt: ein `buchung`-Kopf plus mindestens zwei `buchungsposition`-Zeilen (Soll-Summe = Haben-Summe). Mehrere Steuersätze in einer E-Rechnung ergeben entsprechend mehrere Positionen, nicht mehrere Buchungen.
   - Zu jeder erzeugten `buchungsposition` wird der Erklär-Hint über die Regeltabelle `hint_regel` aufgelöst (Match auf Steuerschlüssel und Konto, deterministisch nach Priorität mit Pflicht-Fallback) und die Treffer-ID in `buchungsposition.hint_regel_id` abgelegt. Ein Freitextfeld `erklaer_hint` am Buchungskopf gibt es nicht.
4. **Original archivieren:** GoBD-relevant. Aufbewahrungsfrist für Rechnungen und Buchungsbelege einschließlich des E-Rechnungs-XML: **8 Jahre** (§ 147 Abs. 1 Nr. 4 AO, § 14b Abs. 1 S. 1 UStG, § 257 Abs. 4 HGB — verkürzt durch das Vierte Bürokratieentlastungsgesetz, anwendbar nach Art. 97 § 19a Abs. 2 EGAO auf alles, dessen Frist am 31.12.2024 noch lief). Für Bücher, Journale und Jahresabschlüsse bleibt es bei **10 Jahren** (§ 147 Abs. 1 Nr. 1 AO).
   - Fristen zentral konfigurieren statt hartcodieren: `aufbewahrung_belege_jahre = 8`, `aufbewahrung_buecher_jahre = 10`.
   - Fristbeginn: Schluss des Kalenderjahres der Rechnungsausstellung, **nicht** das Upload-Datum. Läuft die Festsetzungsfrist noch oder hat eine Außenprüfung begonnen, verlängert sich die Frist — dafür einen zusätzlichen **Legal Hold** setzen, statt die Grundretention aufzublähen.
   - Die hochgeladene Datei geht **bytegleich** in den MinIO-Bucket mit Object Lock (referenziert über `Beleg.original_datei`); der SHA-256 in `Beleg.datei_hash` wird über genau diese Bytes gebildet. Object Lock im **Governance-Modus** mit dokumentiertem Vier-Augen-Prozess, nicht im Compliance-Modus — eine Compliance-Retention lässt sich nachträglich nicht mehr korrigieren.
   - Aufbewahrungspflichtig ist der **maschinenlesbare (strukturierte) Teil**; der Bildteil nur, soweit er zusätzliche oder abweichende aufbewahrungspflichtige Informationen enthält. Das aus dem PDF/A-3 extrahierte XML wird **1:1 als Anhangs-Bytes** übernommen (kein Re-Serialisieren durch den Parser), separat WORM abgelegt und mit eigenem `xml_hash` versehen.
   - Der Restore-Test quartalsweise um das Kriterium "Original byteidentisch wiederherstellbar" erweitern.
5. **PDF-Visualisierung:** Bei ZUGFeRD das PDF anzeigen; bei reiner XRechnung mit XSLT-Stylesheet zu HTML rendern.
   - **Vorrang des strukturierten Teils:** Bei hybriden Formaten sind nach der Rechtslage ab 2025 bei Abweichungen zwischen Bildteil und strukturiertem Teil die Daten des **XML** maßgebend (unter der alten Rechtslage war es umgekehrt). Die Beleg-Ansicht stellt daher die XML-Werte als führende Werte dar — links die strukturierten Daten, rechts die PDF-Vorschau — mit der Beschriftung: "Maßgeblich sind die strukturierten Daten (XML)."
   - Bei ZUGFeRD zusätzlich ein Abgleich: Gesamtbetrag, Steuerbeträge je Steuersatz und Rechnungsnummer aus dem XML gegen die per Text-Layer aus dem PDF extrahierten Werte. Bei Abweichung eine nicht wegklickbare Warnung anzeigen und das Ergebnis in `erech_rechnung` persistieren (`hybrid_abweichung BOOLEAN`, `abweichung_details JSONB`). Ohne diesen Abgleich bestätigt der Nutzer einen Buchungsvorschlag anhand eines Dokuments, das rechtlich nicht maßgeblich ist — bei einem Steuersatz-Delta schlägt das direkt in eine falsche Umsatzsteuer-Voranmeldung durch.

**Nicht in MVP0:** Prüfung gegen KoSIT-Validator (nur Warnung wenn strukturell defekt).

---

## MVP1-Scope: Versand

**Erforderlich:**
1. **Rechnungserstellungs-UI** (leichtgewichtig, nicht mit vollem Faktura-Modul wie Lexoffice konkurrieren)
2. **XRechnung-XML-Generierung** (CII-Format, EN 16931 + XRechnung-Extension)
3. **ZUGFeRD-PDF-Generierung** (PDF/A-3 mit eingebettetem XML) via `mustangproject`
4. **Versand-Optionen:**
   - E-Mail-Versand aus App heraus
   - Download-Link (Nutzer versendet selbst)
   - Peppol-Anbindung (Phase 2, komplex)

---

## Technik-Empfehlung

**Parser/Generator:**
- **mustangproject** (Java, Open Source, **Apache License 2.0**) — De-facto-Standard für ZUGFeRD in Deutschland
  - Apache-2.0 ist permissiv: Nutzung in einer kommerziellen, gehosteten SaaS ohne Copyleft-Pflicht erlaubt. Mitzuführen sind lediglich Lizenztext und NOTICE-Datei sowie ein Hinweis auf vorgenommene Änderungen. **Kein AGPL-Hindernis** — die früher hier notierte AGPL-Angabe war falsch (Verwechslung mit Konik.io, das tatsächlich unter AGPLv3 steht).
  - Aufruf per subprocess aus Python — Begründung ist **technisch, nicht lizenzrechtlich**: Prozessisolation und Absturzsicherheit beim Parsen fremder XML-Dateien (Sandboxing gegen XXE und Billion-Laughs).
  - Nachteil: JVM-Abhängigkeit
  - To-do Compliance: LICENSE und NOTICE von mustangproject sowie die mitgelieferten Fremdkomponenten (u. a. Apache PDFBox, das selbst unter **Apache-2.0** steht, und die darin enthaltenen Fremdbestandteile wie die Adobe-Schriftmetriken) in eine Dependency-/Lizenzliste im Repo und auf die Open-Source-Hinweisseite aufnehmen.
    > **Zu verifizieren:** die Lizenzen der von PDFBox mitgelieferten Fremdbestandteile (u. a. Adobe-Schriftmetriken) — vor Umsetzung gegen die LEGAL-/NOTICE-Dateien der tatsächlich eingebundenen Versionen prüfen. Die im Korrektur-Briefing genannte Angabe "PDFBox unter BSD" ist falsch: PDFBox selbst steht unter Apache-2.0.
- **Alternative:** Eigenes lxml + XSD-Validierung
  - Vorteil: Reines Python, weniger Overhead
  - Nachteil: Wartungsaufwand bei Format-Updates
  - Hinweis: Diese Alternative ist **kein Lizenz-Ausweichweg** mehr, sondern nur noch eine technische Option — der ursprüngliche Grund (AGPL) besteht nicht.

**Empfehlung MVP0:** mustangproject für Empfang (robust, viele Edge-Cases abgedeckt). Für Versand später eigenen Generator, weil kontrollierter.

**Alternative kommerziell:** ecosio, Basware, cbsRoot — API-basierte Dienste, kosten aber ab 100 €/Monat.

> **Zu verifizieren:** kommerzielles Support-Abo "Mustang Pro" des mustangproject als günstigere Alternative zu den EDI-Dienstleistern — Leistungsumfang und Preis (kolportiert: Jahrespreis inkl. Supportstunden und Mustang-Server-Kontingent) sind nicht belegt und vor Umsetzung direkt beim Anbieter zu prüfen.

---

## Zusätzliches Datenmodell

```
erech_rechnung
  ├── id
  ├── beleg_id → Beleg (das archivierte Original, bytegleich im MinIO-WORM-Bucket)
  ├── richtung: enum('EMPFANG', 'VERSAND')
  ├── format: enum('XRECHNUNG_CII', 'XRECHNUNG_UBL', 'ZUGFERD_MINIMUM',
  │            'ZUGFERD_BASIC_WL', 'ZUGFERD_BASIC', 'ZUGFERD_EN16931',
  │            'ZUGFERD_EXTENDED', 'ZUGFERD_PROFIL_XRECHNUNG', ...)
  │            # rein technische Einstufung
  ├── profil_urn        (GuidelineSpecifiedDocumentContextParameter/ID)
  ├── format_version    (z. B. '2.0.1' — ZUGFeRD-Version aus dem XML)
  ├── ist_erechnung_ustg BOOLEAN
  │            # rechtliche Einstufung: true nur bei BASIC / EN 16931 /
  │            # EXTENDED / XRechnung UND Version >= 2.0.1
  ├── rechnungsnummer, rechnungsdatum, leistungsdatum
  ├── verkaeufer_name, verkaeufer_ustid
  ├── kaeufer_referenz_bt10
  │            # BT-10 Buyer reference; bei B2G die Leitweg-ID, im B2B freie Referenz
  ├── betrag_netto, betrag_ust, betrag_brutto (DECIMAL)
  ├── faellig_am
  ├── hybrid_abweichung BOOLEAN   (Bildteil weicht vom strukturierten Teil ab)
  ├── abweichung_details JSONB
  ├── xml_objekt_pfad   (MinIO-Referenz auf den extrahierten strukturierten
  │                      Teil, WORM, Aufbewahrung 8 Jahre)
  ├── xml_hash          (SHA-256 über genau diese extrahierten Bytes)
  ├── xml_cache TEXT NULL
  │            # Ableitung/Suchcache, jederzeit aus dem Original neu erzeugbar
  │            # — KEIN Archiv, nicht revisionssicher
  └── created_at

erech_position
  ├── id, erech_rechnung_id
  ├── nummer, bezeichnung
  ├── menge, einheit, einzelpreis
  ├── steuersatz
  └── vorgeschlagenes_konto: nullable  (aus Regel/KI)
```

**Warum kein `raw_xml TEXT` als Archiv:** Die Postgres-Tabelle `erech_rechnung` ist kein WORM-Speicher — die Immutability-Trigger sind nur für die Tabelle `buchung` vorgesehen. Eine TEXT-Spalte kann außerdem keine NUL-Bytes speichern, und liegt das Quell-XML nicht in der Datenbank-Kodierung vor (z. B. ISO-8859-15-Prolog) oder re-serialisiert der Parser, entsteht ein Byte-Unterschied und der SHA-256 aus `Beleg.datei_hash` passt nicht mehr zum gespeicherten Inhalt. Das ist ein Risiko, kein Automatismus — aber es genügt, um die Aufbewahrung "unversehrt in ihrer ursprünglichen Form" nicht mehr nachweisen zu können. Deshalb: Original und extrahierter strukturierter Teil in MinIO mit Object Lock, `xml_cache` ausdrücklich nur als jederzeit neu erzeugbarer Suchcache.

**Felder außerhalb dieser Tabellen, die sich aus dem Obigen ergeben:**
- Mandant: `erech_empfangs_email` (Postfach, an das Lieferanten E-Rechnungen schicken), `peppol_participant_id` und `peppol_eas_schema` (nullable, erst Phase 2). Ein Feld `erech_leitweg_id` am Mandanten ist nur relevant, wenn der Mandant selbst öffentlicher Auftraggeber ist — im B2B leer lassen.
- Debitor (Kunde): Leitweg-ID als Pflichtfeld bei B2G-Kunden; `zustimmung_sonstige_rechnung BOOLEAN` und `zustimmung_erteilt_am` als Komfortkennzeichen für den PDF-Versand ab MVP1.

---

## Roadmap

| Zeitpunkt | Feature | Grund |
|-----------|---------|-------|
| **MVP0** | Empfang (Erkennen, Parsen, Buchungsvorschlag) | seit 2025 Pflicht |
| **MVP1** | Versand (XRechnung generieren, per Mail versenden) | ab 2027/2028 Pflicht — **aber nicht für Kleinunternehmer** (§ 34a UStDV dauerhaft befreit). Für unsere Kern-Zielgruppe ist das Argument Komfort und Kundenanforderung, nicht gesetzliche Pflicht. |
| **Phase 2** | Peppol-Anbindung | für automatisierten Austausch |
| **Phase 3** | Validierung gegen KoSIT | für strenge Qualitätssicherung |

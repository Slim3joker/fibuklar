# Prüfliste für die einmalige Durchsicht durch einen Steuerberater

Zweck: Paket A1 in `docs/COMMUNITY_AUSBAU.md` (Kriterium R1/R2). Hier steht, was sich aus
Primärquellen nicht belegen ließ und auch in der Kanzlei nicht prüfbar war (Entscheidung Hakan
06.12.2026). Jedes künftige Paket trägt Unbelegbares hier ein, mit Fundstelle des bisherigen Stands.

Regel: Nichts hier gilt als geprüft. Die betroffenen Zeilen bleiben `verifiziert = false`.

## 1. Gegenkonten und Steuerkonten bei § 13b und innergemeinschaftlichem Erwerb (SKR03)

Frage an den Steuerberater: Welches Konto gehört zu welchem Steuersatz? Die DATEV-Kontenliste
(Art.-Nr. 11174) führt die Konten ohne Satzangabe bzw. mit gleicher Bezeichnung.

| Konto | Bisherige Zuordnung im Seed | Befund |
|---|---|---|
| 1785 | Gegenkonto § 13b, 7 % | gleiche Bezeichnung wie 1787, Satz nicht belegt |
| 1787 | Gegenkonto § 13b, 19 % | gleiche Bezeichnung wie 1785, Satz nicht belegt |
| 1578 | Vorsteuer § 13b, 7 % | DATEV-Liste ohne Satzangabe |
| 1577 | Vorsteuer § 13b, 19 % | als 19 % belegt (Art.-Nr. 11174), Gegenstück 1578 offen |
| 1572 | Vorsteuer ig. Erwerb, 7 % | ohne Satzangabe |
| 1772 | Umsatzsteuer ig. Erwerb, 7 % | ohne Satzangabe |

Betroffene Schlüssel: FK-RC-EU-19/-7, FK-RC-AUSL-19, FK-RC-KU-19/-7, FK-RC-KU-EU-19/-7, FK-IGE-7.
Fundstellen stehen je Zeile in `backend/app/seed/steuerschluessel_offen.csv`, Spalte `quelle`.

## 2. Rechtsgrundlage der Kleinunternehmer-Schlüssel

`FK-RC-KU-19/-7` nennen „§ 13b Abs. 5 i.V.m. § 19 Abs. 1 S. 4 UStG". Der aktuelle § 19 Abs. 1
hat nur zwei Sätze (https://www.gesetze-im-internet.de/ustg_1980/__19.html). Frage: Welche Norm
schließt hier den Vorsteuerabzug aus? Text in der CSV ist unverändert, bis das geklärt ist.

## 3. Schlüssel 0 (ohne Umsatzsteuer) und Schlüssel 1 (steuerfrei mit Vorsteuerabzug)

Beide sind `verifiziert = true` mit Herkunft „Spec-Review 2026-08-24"; für Schlüssel 0 gibt es keine
Kennziffer und keine Fundstelle. Schlüssel 1 trägt seit 06.12.2026 Kz 43 (Zeile 22 des Vordrucks
USt 1 A 2026). Frage: Genügt Kz 43 für alle Fälle, die Anwender mit Schlüssel 1 buchen?
Steuerfreie Umsätze nach § 4 Nr. 8 bis 29 UStG gehören dagegen in Zeile 23 (Kz 48), ohne Vorsteuerabzug.

## 4. Nicht angelegte Schlüssel (Gruppe B, ohne Schlüsselnummer)

Kennziffern sind aus dem Vordruck eingetragen (Zeile 32: Kz 84/85, Vorsteuer Kz 67; Ausfuhr: Zeile 22,
Kz 43). Schlüsselnummer, Konten und Gegenkonto fehlen: Bauleistung, Gebäudereinigung, Schrott/Altmetall,
Mobilfunkgeräte u. ä. ab 5.000 EUR, Gas/Elektrizität, Emissionszertifikate, Ausfuhrlieferung.
Hinweis zur Steuerschuld: Bei Bau und Gebäudereinigung hängt § 13b davon ab, ob der Empfänger selbst
solche Leistungen erbringt; das ist eine Eigenschaft des Mandanten, nicht des Belegs.

/**
 * Kontenklassen des SKR03 — die erste Ziffer einer vierstelligen Kontonummer.
 *
 * Die Namen stehen nicht aus dem Gedächtnis hier, sondern so, wie sie der
 * Seed aus dem DATEV-Kontenrahmen gelesen hat: Spalte `kontenklasse` in
 * `backend/app/seed/skr03_konten.csv` (DATEV Art.-Nr. 11174, SKR03 BilRUG,
 * gültig 2026). Klasse 5 und 6 sind dort unbelegt.
 *
 * Konten mit mehr als vier Stellen (Personenkonten für Kunden und
 * Lieferanten) gehören zu keiner Klasse und kommen in eine eigene Gruppe.
 */
const NAMEN: Record<string, string> = {
  "0": "Anlage- und Kapitalkonten",
  "1": "Finanz- und Privatkonten",
  "2": "Abgrenzungskonten",
  "3": "Wareneingangs- und Bestandskonten",
  "4": "Betriebliche Aufwendungen",
  "5": "frei",
  "6": "frei",
  "7": "Bestände an Erzeugnissen",
  "8": "Erlöskonten",
  "9": "Vortrags-, Kapital- und statistische Konten",
};

export type Kontenklasse = { schluessel: string; titel: string };

export function kontenklasse(kontoNr: string): Kontenklasse {
  if (/^\d{4}$/.test(kontoNr)) {
    const ziffer = kontoNr[0];
    return { schluessel: ziffer, titel: `Klasse ${ziffer} · ${NAMEN[ziffer]}` };
  }
  return { schluessel: "P", titel: "Personenkonten und weitere" };
}

/** Kurzform des Abschlusswegs für die Tabellenspalte. Die ausführliche
 *  Erläuterung kommt mit den Daten aus `konto_abschlussweg`. */
export const WEG_KURZ: Record<string, string> = {
  AUSGLEICHEN: "muss ausgeglichen sein",
  UEBERTRAG: "Übertrag",
  UMSATZSTEUER: "über die USt verrechnet",
  ERFOLG: "in den Gewinn",
  VORTRAG: "Vortrag",
  STATISTIK: "kein Abschluss",
};

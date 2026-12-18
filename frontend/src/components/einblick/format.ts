/** Anzeige der Beträge, die der Server als String liefert. Gerechnet wird hier
 *  nicht: `Number()` nur für die Geometrie der Grafiken und für die Anzeige. */
export function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function euroGanz(wert: string): string {
  return Number(wert).toLocaleString("de-DE", { maximumFractionDigits: 0 });
}

export const MONATE_KURZ = [
  "Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez",
];

export const UST_NAME = "Umsatzsteuer – läuft nur durch";

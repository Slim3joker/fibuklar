/**
 * Beträge im Browser rechnen — ausschließlich für Anzeige und Bedienung.
 *
 * Gebucht wird immer mit dem, was der Server aus dem eingegebenen Text macht:
 * dort steht `Decimal`, hier stünde Gleitkomma. Deshalb wird hier in ganzen
 * Cent gerechnet und nie ein Zwischenergebnis an die Schnittstelle gegeben.
 *
 * Beide Funktionen liegen an einer Stelle, weil sie die Buchungsmaske und die
 * E-Rechnungs-Seite gleichermaßen brauchen — zwei Kopien einer Betragslogik
 * driften auseinander, und das fällt bei Beträgen erst spät auf.
 */

/** Nimmt „1.234,56", „1234.56" und „1234,56 €" — alles, was Nutzer tippen. */
export function alsCent(text: string): number {
  const roh = text.trim().replace(/[\s€]/g, "");
  if (!roh) return 0;
  const punktform = roh.includes(",") ? roh.replace(/\./g, "").replace(",", ".") : roh;
  const zahl = Number(punktform);
  return Number.isFinite(zahl) ? Math.round(zahl * 100) : 0;
}

/** Zurück in die deutsche Schreibweise mit Komma. */
export function ausCent(cent: number): string {
  return (cent / 100).toFixed(2).replace(".", ",");
}

/**
 * Kleine Helfer rund um Belege, die der Belegeingang und die Schnellbuchung
 * gleichermaßen brauchen. Eine Kopie je Seite würde auseinanderlaufen — und
 * dass die beiden Seiten denselben Beleg mit denselben Werten in die
 * Buchungsmaske tragen, ist der Punkt.
 */
import type { BelegEintrag, BelegLesart } from "@/lib/api";

/** Decimal-Strings tragen genau einen Punkt als Dezimaltrenner. */
export function zeigeBetrag(wert: string): string {
  return wert.replace(".", ",");
}

/**
 * Betrag und Währung, wenn der Beleg sicher eine fremde Währung nennt.
 *
 * Dann ist der gelesene Betrag KEIN Euro-Betrag: Er gehört in die
 * Umrechnung am Betragsfeld, nicht ins Euro-Feld (WAEHRUNG-02).
 */
export function fremdVom(l: BelegLesart | null | undefined): { betrag: string; waehrung: string } | null {
  const w = l?.waehrung;
  const b = l?.betrag_brutto;
  if (w?.zustand !== "GELESEN" || !w.wert || w.wert.toUpperCase() === "EUR") return null;
  if (b?.zustand !== "GELESEN" || !b.wert) return null;
  return { betrag: b.wert, waehrung: w.wert.toUpperCase() };
}

/**
 * Der Link in die Buchungsmaske. Nur sichere Werte gehen mit.
 *
 * Die Maske übernimmt den Beleg, statt ihn erneut hochladen zu lassen, und
 * trägt Betrag und Belegdatum vor.
 */
export function buchenZiel(b: BelegEintrag): string {
  const p = new URLSearchParams({ beleg: b.id });
  if (b.dateiname) p.set("name", b.dateiname);
  const l = b.lesart;
  if (l) {
    const fremd = fremdVom(l);
    if (fremd) {
      p.set("fremd_betrag", fremd.betrag);
      p.set("fremd_waehrung", fremd.waehrung);
    } else if (l.betrag_brutto?.zustand === "GELESEN" && l.betrag_brutto.wert) {
      // Die Maske erwartet die deutsche Schreibweise.
      p.set("betrag", zeigeBetrag(l.betrag_brutto.wert));
    }
    if (l.belegdatum?.zustand === "GELESEN" && l.belegdatum.wert) {
      p.set("datum", l.belegdatum.wert);
    }
    if (l.reverse_charge) p.set("rc", "1");
  }
  return `/buchen?${p.toString()}`;
}

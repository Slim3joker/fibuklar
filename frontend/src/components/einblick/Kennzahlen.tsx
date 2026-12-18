import type { Einblick } from "@/lib/api";
import { euro } from "./format";

/** Vier Kennzahlen, alle vom Server gerechnet. */
export function Kennzahlen({ daten }: { daten: Einblick }) {
  const verlust = Number(daten.ergebnis) < 0;
  const bleibt = daten.anteil_bleibt === null ? "—" : euro(daten.anteil_bleibt);
  const felder: [string, string, string, string?][] = [
    ["Betriebseinnahmen", `${euro(daten.einnahmen)} €`, "wie Anlage EÜR, mit Umsatzsteuer"],
    ["Betriebsausgaben", `${euro(daten.ausgaben)} €`, "inkl. Abschreibungen und Vorsteuer"],
    [
      verlust ? "Verlust" : "Gewinn",
      `${euro(daten.ergebnis)} €`,
      verlust ? "kann andere Einkünfte mindern" : "geht in die Einkommensteuer",
      verlust ? "text-red-700 dark:text-red-400" : "text-teal-800 dark:text-teal-300",
    ],
    ["Von 1 € Einnahme bleiben", bleibt === "—" ? "—" : `${bleibt} €`,
      verlust ? "die Kosten übersteigen die Einnahmen" : "der Rest sind Kosten"],
  ];
  return (
    <dl className="mb-6 grid grid-cols-2 border border-stone-200 lg:grid-cols-4 dark:border-stone-800">
      {felder.map(([label, wert, klein, farbe]) => (
        <div key={label} className="border-stone-200 p-4 not-last:border-r dark:border-stone-800">
          <dt className="text-xs uppercase tracking-wider text-stone-500">{label}</dt>
          <dd className={`zahlen mt-1 text-2xl ${farbe ?? ""}`}>{wert}</dd>
          <dd className="text-xs text-stone-500">{klein}</dd>
        </div>
      ))}
    </dl>
  );
}

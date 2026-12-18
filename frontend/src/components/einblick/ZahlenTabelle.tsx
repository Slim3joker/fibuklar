import { euro } from "./format";

/** Aufklappbare Tabelle mit denselben Zahlen wie die Grafik darüber —
 *  für Screenreader und für alle, die lieber Zahlen lesen. */
export function ZahlenTabelle({ titel, spalten, zeilen }: {
  titel: string;
  spalten: string[];
  zeilen: (string | { betrag: string })[][];
}) {
  return (
    <details className="mt-2 text-sm">
      <summary className="cursor-pointer text-stone-600 underline underline-offset-4 dark:text-stone-400">
        {titel} als Tabelle
      </summary>
      <table className="mt-2 w-full border-collapse">
        <thead>
          <tr>
            {spalten.map((s, i) => (
              <th key={s} className={`border-b border-stone-300 py-1 text-xs uppercase tracking-wider text-stone-500 ${i > 0 ? "text-right" : "text-left"}`}>{s}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {zeilen.map((z, i) => (
            <tr key={i} className="border-b border-stone-100 dark:border-stone-800">
              {z.map((zelle, j) => (
                <td key={j} className={`py-1 ${j > 0 ? "zahlen text-right" : ""}`}>
                  {typeof zelle === "string" ? zelle : `${euro(zelle.betrag)} €`}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

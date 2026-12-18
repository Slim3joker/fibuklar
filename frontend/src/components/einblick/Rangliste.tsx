import type { EinblickStrom } from "@/lib/api";
import { euro } from "./format";

/** Die größten Kostenarten (ohne Umsatzsteuer), höchstens sieben. */
export function Rangliste({ kostenarten }: { kostenarten: EinblickStrom[] }) {
  const liste = kostenarten.filter((k) => Number(k.betrag) > 0).slice(0, 7);
  const max = Math.max(1, ...liste.map((k) => Number(k.betrag)));
  if (liste.length === 0) {
    return <p className="text-sm text-stone-500">Noch keine Ausgaben gebucht.</p>;
  }
  return (
    <ol className="flex flex-col">
      {liste.map((k, i) => (
        <li key={k.bezeichnung}
          className="grid grid-cols-[1.5rem_1fr_auto] items-center gap-2 border-b border-stone-200 py-2 text-sm dark:border-stone-800">
          <span className="zahlen text-xs text-stone-400">{i + 1}</span>
          <span>
            {k.bezeichnung}
            <span className="mt-1 block h-1.5 bg-teal-50 dark:bg-teal-950">
              <span className="block h-full bg-teal-600" style={{ width: `${(Number(k.betrag) / max) * 100}%` }} />
            </span>
          </span>
          <span className="zahlen">{euro(k.betrag)} €</span>
        </li>
      ))}
    </ol>
  );
}

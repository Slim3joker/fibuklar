import type { Einblick } from "@/lib/api";
import { euro, MONATE_KURZ } from "./format";

/**
 * Einnahmen (grün) und Ausgaben (rot) je Monat, dazu als Linie das aufgelaufene
 * Ergebnis. Die Linie hat eine eigene Skala (rechts beschriftet), sonst würde
 * sie bei einem guten Jahr aus dem Bild laufen. `kompakt` für die Startseite.
 */
export function Monatsbalken({ monate, kompakt = false }: {
  monate: Einblick["monate"];
  kompakt?: boolean;
}) {
  const B = kompakt ? 460 : 640;
  const H = kompakt ? 150 : 300;
  const l = kompakt ? 6 : 44, r = kompakt ? 6 : 56, o = 12, u = kompakt ? 8 : 28;
  const ib = B - l - r, ih = H - o - u;
  const balkenMax = Math.max(1, ...monate.flatMap((m) => [Number(m.einnahmen), Number(m.ausgaben)]));
  const kum = monate.map((m) => Number(m.ergebnis_kumuliert));
  const kMax = Math.max(1, ...kum.map(Math.abs));
  const kMin = Math.min(0, ...kum);
  const yB = (v: number) => o + ih - (Math.max(0, v) / balkenMax) * ih;
  const yK = (v: number) => o + ih - ((v - kMin) / (kMax - kMin || 1)) * ih;
  const bw = ib / 12;
  const punkte = kum.map((v, i) => `${l + i * bw + bw / 2},${yK(v)}`).join(" ");

  return (
    <svg viewBox={`0 0 ${B} ${H}`} className="h-auto w-full" role="img"
      aria-label="Einnahmen und Ausgaben je Monat mit aufgelaufenem Ergebnis">
      {[0, 0.5, 1].map((t) => (
        <line key={t} x1={l} x2={B - r} y1={o + ih - t * ih} y2={o + ih - t * ih}
          className="stroke-stone-200 dark:stroke-stone-800" />
      ))}
      {!kompakt && [0, 0.5, 1].map((t) => (
        <text key={`t${t}`} x={l - 6} y={o + ih - t * ih + 4} textAnchor="end"
          className="fill-stone-500 text-[11px]">
          {Math.round((balkenMax * t) / 100) / 10}k
        </text>
      ))}
      {monate.map((m, i) => {
        const x = l + i * bw + bw * 0.15, w = bw * 0.32;
        const e = Number(m.einnahmen), a = Number(m.ausgaben);
        return (
          <g key={m.monat}>
            <title>{`${MONATE_KURZ[i]}: Einnahmen ${euro(m.einnahmen)} € · Ausgaben ${euro(m.ausgaben)} € · bis hier ${euro(m.ergebnis_kumuliert)} €`}</title>
            <rect x={x} y={yB(e)} width={w} height={o + ih - yB(e)} className="fill-teal-600" />
            <rect x={x + w + 2} y={yB(a)} width={w} height={o + ih - yB(a)} className="fill-red-300 dark:fill-red-400" />
            {!kompakt && (
              <text x={l + i * bw + bw / 2} y={H - 8} textAnchor="middle" className="fill-stone-500 text-[11px]">
                {MONATE_KURZ[i]}
              </text>
            )}
          </g>
        );
      })}
      <polyline points={punkte} fill="none" strokeWidth={2} className="stroke-stone-900 dark:stroke-stone-100" />
      {kum.map((v, i) => (
        <circle key={i} cx={l + i * bw + bw / 2} cy={yK(v)} r={2.5} className="fill-stone-900 dark:fill-stone-100" />
      ))}
      {!kompakt && (
        <text x={B - r + 6} y={yK(kum[11]) + 4} className="fill-current text-[11px]">
          {kum[11] < 0 ? "Verlust" : "Gewinn"}
        </text>
      )}
    </svg>
  );
}

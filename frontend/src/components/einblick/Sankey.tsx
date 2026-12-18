"use client";

import { sankey, sankeyLinkHorizontal, type SankeyGraph } from "d3-sankey";

import type { Einblick } from "@/lib/api";
import { euro, UST_NAME } from "./format";

type Art = "ein" | "mitte" | "kosten" | "ust" | "gewinn" | "verlust";
type Knoten = { name: string; art: Art; betrag: string };
type Kante = { source: number; target: number; value: number; art: Art; betrag: string };

// Volle Klassennamen (Tailwind erkennt nur ausgeschriebene Klassen).
const STRICH: Record<Art, string> = {
  ein: "stroke-teal-600/40 dark:stroke-teal-500/40",
  mitte: "",
  kosten: "stroke-red-400/40 dark:stroke-red-500/35",
  ust: "stroke-stone-400/45 dark:stroke-stone-500/45",
  gewinn: "stroke-teal-700/65 dark:stroke-teal-500/65",
  verlust: "stroke-red-600/55",
};

/** Lange Kontennamen kürzen; der volle Name steht im Tooltip. */
function kurz(name: string): string {
  return name.length > 30 ? `${name.slice(0, 29)}…` : name;
}

/**
 * Flussdiagramm: Einnahmen (links) → Einnahmen gesamt (Mitte) → Kostenarten,
 * Umsatzsteuer und Gewinn (rechts). Bei Verlust deckt ein linker Zufluss
 * „Verlust" die Lücke. Ströme ≤ 0 werden nicht gezeichnet (sie stehen in der
 * Tabelle darunter). `d3-sankey` ordnet nur an; Beträge sind die des Servers.
 */
export function Sankey({ daten }: { daten: Einblick }) {
  const knoten: Knoten[] = [];
  const kanten: Kante[] = [];
  const mitte = { name: "Einnahmen", art: "mitte" as Art, betrag: daten.einnahmen };

  const links: Knoten[] = [
    ...daten.zeichnen.quellen.map((q) => ({ name: q.bezeichnung, art: "ein" as Art, betrag: q.betrag })),
    { name: UST_NAME, art: "ust", betrag: daten.umsatzsteuer.ein },
  ];
  const ergebnis = Number(daten.ergebnis);
  if (ergebnis < 0) links.push({ name: "Verlust", art: "verlust", betrag: String(-ergebnis) });
  const rechts: Knoten[] = [
    ...daten.zeichnen.kostenarten.map((k) => ({ name: k.bezeichnung, art: "kosten" as Art, betrag: k.betrag })),
    { name: UST_NAME + " ", art: "ust", betrag: daten.umsatzsteuer.aus },
  ];
  if (ergebnis > 0) rechts.push({ name: "Gewinn", art: "gewinn", betrag: daten.ergebnis });

  const sichtbar = (k: Knoten) => Number(k.betrag) > 0;
  const l = links.filter(sichtbar);
  const r = rechts.filter(sichtbar);
  if (l.length === 0 && r.length === 0) return null;

  knoten.push(...l, mitte, ...r);
  const iMitte = l.length;
  l.forEach((k, i) =>
    kanten.push({ source: i, target: iMitte, value: Number(k.betrag), art: k.art, betrag: k.betrag }),
  );
  r.forEach((k, i) =>
    kanten.push({ source: iMitte, target: iMitte + 1 + i, value: Number(k.betrag), art: k.art, betrag: k.betrag }),
  );

  const B = 1000;
  // Platz je Knoten, damit Beschriftungen kleiner Ströme nicht übereinander liegen.
  const H = Math.max(300, 40 * Math.max(l.length, r.length));
  const layout = sankey<Knoten, Kante>()
    .nodeWidth(12)
    .nodePadding(16)
    .nodeSort(null)
    .extent([[290, 14], [B - 330, H - 14]]);
  const graph: SankeyGraph<Knoten, Kante> = layout({
    nodes: knoten.map((k) => ({ ...k })),
    links: kanten.map((k) => ({ ...k })),
  });
  const pfad = sankeyLinkHorizontal();

  return (
    <svg viewBox={`0 0 ${B} ${H}`} className="h-auto w-full" role="img"
      aria-label="Flussdiagramm: woher die Einnahmen kommen und wofür sie verwendet werden">
      {graph.links.map((k, i) => (
        <path key={i} d={pfad(k) ?? ""} fill="none"
          className={`${STRICH[k.art]} transition-opacity hover:opacity-80`}
          strokeWidth={Math.max(1, k.width ?? 1)}>
          <title>{`${(k.target as Knoten).art === "mitte" ? (k.source as Knoten).name : (k.target as Knoten).name.trim()}: ${euro(k.betrag)} €`}</title>
        </path>
      ))}
      {graph.nodes.map((n, i) => {
        const x0 = n.x0 ?? 0, x1 = n.x1 ?? 0, y0 = n.y0 ?? 0, y1 = n.y1 ?? 0;
        const linksSeite = x0 < B / 2 - 50;
        const mittig = n.art === "mitte";
        return (
          <g key={i}>
            <rect x={x0} y={y0} width={x1 - x0} height={Math.max(1, y1 - y0)}
              className={n.art === "gewinn" ? "fill-teal-800" : n.art === "kosten" ? "fill-red-800"
                : n.art === "ust" ? "fill-stone-400" : "fill-stone-900 dark:fill-stone-100"} />
            {mittig ? (
              <text x={(x0 + x1) / 2} y={y0 - 6} textAnchor="middle" className="fill-current text-[12px]">
                {ergebnis < 0
                  ? `Einnahmen ${euro(daten.einnahmen)} € + Verlust ${euro(String(-ergebnis))} €`
                  : `Einnahmen ${euro(daten.einnahmen)} €`}
              </text>
            ) : (
              <text x={linksSeite ? x0 - 8 : x1 + 8} y={(y0 + y1) / 2 + 4}
                textAnchor={linksSeite ? "end" : "start"}
                className={`fill-current text-[12px] ${n.art === "gewinn" ? "font-semibold" : ""}`}>
                <title>{`${n.name.trim()}: ${euro(n.betrag)} €`}</title>
                {kurz(n.art === "ust" ? "Umsatzsteuer (durchlaufend)" : n.name.trim())}
                <tspan className="fill-stone-500" dx={6}>{euro(n.betrag)} €</tspan>
              </text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

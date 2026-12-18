"use client";

import { useEffect, useState } from "react";

import { api } from "@/lib/api";

/**
 * Hinweisband und Fuß der öffentlichen Demo.
 *
 * Beide erscheinen NUR, wenn das Backend sich als Demo meldet
 * (UMGEBUNG=demo → `demo: true` auf /api/entwicklung/anmeldung). In der
 * Entwicklung und in Produktion rendert dieser Baustein nichts: Dort endet der
 * Aufruf mit 404 oder meldet `demo: false`.
 *
 * Die Demo steht im offenen Netz. Deshalb steht auf jeder Seite, dass die Daten
 * erfunden sind, dass nachts alles zurückgesetzt wird und dass das hier keine
 * Steuerberatung ist, und jede Seite trägt die Rechtstexte des Betreibers.
 */
function useIstDemo(): boolean | null {
  const [demo, setDemo] = useState<boolean | null>(null);
  useEffect(() => {
    let aktiv = true;
    api
      .entwicklungAnmeldungMoeglich()
      .then((a) => aktiv && setDemo(a.demo === true))
      .catch(() => aktiv && setDemo(false));
    return () => {
      aktiv = false;
    };
  }, []);
  return demo;
}

export function DemoBand() {
  if (useIstDemo() !== true) return null;
  return (
    <div
      role="note"
      className="shrink-0 border-b border-amber-300 bg-amber-100 px-4 py-2 text-center text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-100"
    >
      <strong className="font-semibold">Demo mit erfundenen Daten.</strong>{" "}
      Alles hier ist ausgedacht, nichts davon sind echte Zahlen, und nachts wird
      die Demo zurückgesetzt. Keine Steuerberatung.
    </div>
  );
}

export function DemoFuss() {
  if (useIstDemo() !== true) return null;
  return (
    <footer className="shrink-0 border-t border-stone-200 px-4 py-4 text-center text-sm text-stone-600 dark:border-stone-800 dark:text-stone-400">
      <a
        href="https://hakanai.de/impressum"
        className="underline underline-offset-4 hover:text-stone-900 dark:hover:text-stone-100"
      >
        Impressum
      </a>
      <span aria-hidden="true"> · </span>
      <a
        href="https://hakanai.de/datenschutz"
        className="underline underline-offset-4 hover:text-stone-900 dark:hover:text-stone-100"
      >
        Datenschutz
      </a>
      <span aria-hidden="true"> · </span>
      <a
        href="https://hakanai.de"
        className="underline underline-offset-4 hover:text-stone-900 dark:hover:text-stone-100"
      >
        Ein Projekt von Hakan AI
      </a>
    </footer>
  );
}

/** Für die Anmeldeseite: ist das hier die Demo? `null` heißt „noch offen". */
export { useIstDemo };

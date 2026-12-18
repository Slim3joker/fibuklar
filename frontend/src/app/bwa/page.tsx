"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiFehler, api, type BWA } from "@/lib/api";
import { Meldung } from "@/components/formular";
import { PdfKnopf } from "@/components/pdfknopf";
import { Logo } from "@/components/logo";

const MONATE = [
  "Januar", "Februar", "März", "April", "Mai", "Juni",
  "Juli", "August", "September", "Oktober", "November", "Dezember",
];

/** Beträge deutsch und rechtsbündig — Zahlenkolonnen liest man am Komma. */
function euro(wert: string | null): string {
  if (wert === null) return "—";
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function prozent(wert: string | null): string {
  if (wert === null) return "";
  return `${Number(wert).toLocaleString("de-DE", { maximumFractionDigits: 1 })} %`;
}

/**
 * Betriebswirtschaftliche Auswertung.
 *
 * Die Kaskade liest sich von oben nach unten: Was reinkam, was davon für
 * Material wegging, was die laufenden Kosten übrig lassen. Zwischensummen
 * sind hervorgehoben, Kostenblöcke eingerückt — so sieht man auf einen Blick,
 * wo das Geld bleibt, ohne eine Zahl zu suchen.
 */
export default function BWASeite() {
  const heute = new Date();
  const [jahr, setJahr] = useState(heute.getFullYear());
  const [monat, setMonat] = useState(heute.getMonth() + 1);
  const [daten, setDaten] = useState<BWA | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);

  const laden = useCallback(() => {
    setLaedt(true);
    setFehler("");
    api
      .bwa(jahr, monat)
      .then(setDaten)
      .catch((f) => {
        setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
        setDaten(null);
      })
      .finally(() => setLaedt(false));
  }, [jahr, monat]);

  useEffect(() => {
    laden();
  }, [laden]);

  const ergebnis = daten?.zeilen.find((z) => z.schluessel === "BETRIEBSERGEBNIS");

  return (
    <div className="mx-auto w-full max-w-5xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Betriebswirtschaftliche Auswertung</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Was reinkam, was rausging, was übrig bleibt.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/konten" className="underline underline-offset-4">Konten</Link>
          <Link href="/ustva" className="underline underline-offset-4">Umsatzsteuer</Link>
        </nav>
      </header>

      <div className="mb-5 flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium">Monat</span>
          <select
            value={monat}
            onChange={(e) => setMonat(Number(e.target.value))}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
          >
            {MONATE.map((m, i) => (
              <option key={m} value={i + 1}>{m}</option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium">Jahr</span>
          <input
            type="number"
            value={jahr}
            min={2000}
            max={2100}
            onChange={(e) => setJahr(Number(e.target.value))}
            className="zahlen w-28 rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
          />
        </label>
        <PdfKnopf href={`/api/bwa/pdf?jahr=${jahr}&monat=${monat}`} titel="Als PDF" />
      </div>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {laedt && (
        <p role="status" className="text-sm text-stone-600 dark:text-stone-400">
          Wird berechnet …
        </p>
      )}

      {daten && !laedt && (
        <>
          {/* Die eine Zahl, wegen der man herkommt */}
          {ergebnis && (
            <div className="mb-6 rounded-lg border border-teal-200 bg-teal-50 p-5 dark:border-teal-900 dark:bg-teal-950">
              <p className="text-sm text-teal-900 dark:text-teal-200">
                Betriebsergebnis {MONATE[monat - 1]} {jahr}
              </p>
              <p
                className={`zahlen mt-1 text-3xl font-semibold ${
                  Number(ergebnis.periode) < 0
                    ? "text-red-700 dark:text-red-400"
                    : "text-teal-900 dark:text-teal-100"
                }`}
              >
                {euro(ergebnis.periode)} €
              </p>
              <p className="mt-1 text-sm text-teal-900 dark:text-teal-300">
                Seit Jahresbeginn: <span className="zahlen">{euro(ergebnis.kumuliert)} €</span>
                {ergebnis.vormonat !== null && (
                  <> · Vormonat: <span className="zahlen">{euro(ergebnis.vormonat)} €</span></>
                )}
                {ergebnis.vorjahr !== null && (
                  <> · Vorjahresmonat: <span className="zahlen">{euro(ergebnis.vorjahr)} €</span></>
                )}
              </p>
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full min-w-[48rem] border-collapse text-sm">
              <thead>
                <tr className="border-b border-stone-300 text-left dark:border-stone-700">
                  <th className="py-2 pr-3 font-medium">Position</th>
                  <th className="py-2 pr-3 text-right font-medium">
                    {MONATE[monat - 1].slice(0, 3)} {jahr}
                  </th>
                  <th className="py-2 pr-3 text-right font-medium">% v. Umsatz</th>
                  <th className="py-2 pr-3 text-right font-medium">Kumuliert</th>
                  <th className="py-2 pr-3 text-right font-medium">Vormonat</th>
                  <th className="py-2 text-right font-medium">Vorjahr</th>
                </tr>
              </thead>
              <tbody>
                {daten.zeilen.map((z) => (
                  <tr
                    key={z.schluessel}
                    className={
                      z.ist_summe
                        ? "border-t border-stone-300 bg-stone-50 font-semibold dark:border-stone-700 dark:bg-stone-900"
                        : "border-b border-stone-100 dark:border-stone-800"
                    }
                  >
                    <td className={`py-2 pr-3 ${z.ist_summe ? "" : "pl-4"}`}>
                      <span title={z.erlaeuterung ?? undefined}>
                        {z.art === "AUFWAND" && !z.ist_summe ? "− " : ""}
                        {z.bezeichnung}
                      </span>
                      {z.erlaeuterung && (
                        <span className="ml-1 cursor-help text-stone-400" title={z.erlaeuterung}>
                          ⓘ
                        </span>
                      )}
                    </td>
                    <td
                      className={`zahlen py-2 pr-3 text-right ${
                        Number(z.periode) < 0 ? "text-red-700 dark:text-red-400" : ""
                      }`}
                    >
                      {euro(z.periode)}
                    </td>
                    <td className="zahlen py-2 pr-3 text-right text-stone-500">
                      {prozent(z.quote)}
                    </td>
                    <td className="zahlen py-2 pr-3 text-right">{euro(z.kumuliert)}</td>
                    <td className="zahlen py-2 pr-3 text-right text-stone-500">
                      {euro(z.vormonat)}
                    </td>
                    <td className="zahlen py-2 text-right text-stone-500">
                      {euro(z.vorjahr)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {daten.zeilen.length === 0 && (
            <p className="mt-4 text-sm text-stone-600 dark:text-stone-400">
              In diesem Monat wurde nichts gebucht.
            </p>
          )}

          {/* Was nirgends hinpasst — sichtbar, nicht verschwiegen */}
          {daten.nicht_zugeordnet.length > 0 && (
            <section className="mt-6 rounded-lg border border-amber-300 bg-amber-50 p-4 dark:border-amber-900 dark:bg-amber-950">
              <h2 className="mb-1 font-medium text-amber-900 dark:text-amber-100">
                Keinem Block zugeordnet
              </h2>
              <p className="mb-3 text-sm text-amber-900 dark:text-amber-200">
                Diese Konten haben Bewegung, gehören aber keiner BWA-Position an.
                Ihre Beträge fehlen in den Zwischensummen oben.
              </p>
              <ul className="flex flex-col gap-1 text-sm">
                {daten.nicht_zugeordnet.map((k) => (
                  <li key={k.konto_nr} className="flex justify-between gap-3">
                    <span>
                      <span className="zahlen">{k.konto_nr}</span> {k.bezeichnung}
                    </span>
                    <span className="zahlen">{euro(k.betrag)} €</span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="mt-6 rounded-lg border border-stone-200 bg-white p-4 text-sm dark:border-stone-800 dark:bg-stone-900">
            <h2 className="mb-2 font-medium">Was diese Zahl nicht ist</h2>
            <ul className="flex list-disc flex-col gap-2 pl-5 text-stone-700 dark:text-stone-300">
              {daten.hinweise.map((h, i) => (
                <li key={i}>{h}</li>
              ))}
            </ul>
          </section>
        </>
      )}
    </div>
  );
}

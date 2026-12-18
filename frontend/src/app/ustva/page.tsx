"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiFehler, api, type UStVA } from "@/lib/api";
import { Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

/**
 * Umsatzsteuer-Voranmeldung als Vorschau zum Abschreiben.
 *
 * Bewusst KEINE Übermittlung: Die Zahlen trägt der Nutzer selbst ins
 * ELSTER-Portal ein. Der Direktversand über ERiC kommt laut Sprint-Plan erst
 * in MVP1 — und bis dahin darf die Oberfläche nicht den Eindruck erwecken,
 * hier sei schon etwas gemeldet worden.
 */
const MONATE = [
  "Januar", "Februar", "März", "April", "Mai", "Juni",
  "Juli", "August", "September", "Oktober", "November", "Dezember",
];

export default function UStVASeite() {
  const heute = new Date();
  const [jahr, setJahr] = useState(heute.getFullYear());
  const [modus, setModus] = useState<"monat" | "quartal">("monat");
  const [monat, setMonat] = useState(heute.getMonth() + 1);
  const [quartal, setQuartal] = useState(Math.floor(heute.getMonth() / 3) + 1);

  const [daten, setDaten] = useState<UStVA | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);

  const laden = useCallback(() => {
    setLaedt(true);
    api
      .ustva(jahr, modus === "monat" ? monat : undefined, modus === "quartal" ? quartal : undefined)
      .then((d) => {
        setDaten(d);
        setFehler("");
      })
      .catch((f) => setFehler(f instanceof ApiFehler ? f.message : "Fehler"))
      .finally(() => setLaedt(false));
  }, [jahr, modus, monat, quartal]);

  useEffect(() => {
    laden();
  }, [laden]);

  const zahllast = daten ? Number(daten.summen.zahllast) : 0;

  return (
    <div className="mx-auto w-full max-w-3xl p-6">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Umsatzsteuer-Voranmeldung</h1>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
          <Link href="/konten" className="underline underline-offset-4">Konten</Link>
        </nav>
      </header>

      {/* Zeitraum */}
      <div className="mb-6 flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <label htmlFor="jahr" className="text-sm font-medium">Jahr</label>
          <input
            id="jahr"
            type="number"
            value={jahr}
            onChange={(e) => setJahr(Number(e.target.value))}
            className="zahlen w-24 rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <label htmlFor="modus" className="text-sm font-medium">Zeitraum</label>
          <select
            id="modus"
            value={modus}
            onChange={(e) => setModus(e.target.value as "monat" | "quartal")}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
          >
            <option value="monat">Monatlich</option>
            <option value="quartal">Vierteljährlich</option>
          </select>
        </div>
        {modus === "monat" ? (
          <div className="flex flex-col gap-1.5">
            <label htmlFor="monat" className="text-sm font-medium">Monat</label>
            <select
              id="monat"
              value={monat}
              onChange={(e) => setMonat(Number(e.target.value))}
              className="rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
            >
              {MONATE.map((m, i) => (
                <option key={m} value={i + 1}>{m}</option>
              ))}
            </select>
          </div>
        ) : (
          <div className="flex flex-col gap-1.5">
            <label htmlFor="quartal" className="text-sm font-medium">Quartal</label>
            <select
              id="quartal"
              value={quartal}
              onChange={(e) => setQuartal(Number(e.target.value))}
              className="rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
            >
              {[1, 2, 3, 4].map((q) => (
                <option key={q} value={q}>{q}. Quartal</option>
              ))}
            </select>
          </div>
        )}
      </div>

      {fehler && <Meldung>{fehler}</Meldung>}
      {laedt && <p role="status" className="text-sm text-stone-500">Wird berechnet …</p>}

      {daten && !laedt && (
        <div className="flex flex-col gap-5">
          {daten.hinweise.map((h, i) => (
            <Meldung key={i} art="hinweis">{h}</Meldung>
          ))}

          {/* Zahllast */}
          <section
            className={
              "rounded-lg border p-5 " +
              (daten.summen.erstattung
                ? "border-teal-300 bg-teal-50 dark:border-teal-800 dark:bg-teal-950"
                : "border-stone-300 bg-stone-100 dark:border-stone-700 dark:bg-stone-900")
            }
          >
            <p className="text-sm text-stone-600 dark:text-stone-400">
              {daten.zeitraum.bezeichnung} · {daten.zeitraum.von} bis {daten.zeitraum.bis}
            </p>
            <p className="zahlen mt-2 text-3xl font-semibold">
              {Math.abs(zahllast).toFixed(2).replace(".", ",")} €
            </p>
            <p className="mt-1 font-medium">
              {daten.summen.erstattung
                ? "Erstattung — dieser Betrag kommt vom Finanzamt zurück."
                : "Zahllast — dieser Betrag ist ans Finanzamt zu überweisen."}
            </p>
            {/* Die Kennziffer steht dabei, weil der Nutzer die Zahl abtippt
                und im Formular das passende Feld sucht. Der Vorbehalt gilt
                hier wie bei jeder anderen Kennziffer dieses Projekts. */}
            <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
              Kennziffer {daten.summen.zahllast_kennziffer}
              {!daten.summen.zahllast_kennziffer_verifiziert && (
                <span className="ml-2 rounded bg-amber-100 px-2 py-0.5 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                  ungeprüft
                </span>
              )}
            </p>
            <dl className="mt-4 grid grid-cols-2 gap-2 text-sm">
              <dt className="text-stone-600 dark:text-stone-400">Umsatzsteuer</dt>
              <dd className="zahlen text-right">{daten.summen.umsatzsteuer}</dd>
              <dt className="text-stone-600 dark:text-stone-400">abzüglich Vorsteuer</dt>
              <dd className="zahlen text-right">{daten.summen.vorsteuer}</dd>
            </dl>
          </section>

          {/* Formularzeilen */}
          {daten.zeilen.length > 0 && (
            <section>
              <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
                Zum Übertragen ins ELSTER-Formular
              </h2>
              <div className="overflow-x-auto rounded-lg border border-stone-200 bg-white dark:border-stone-800 dark:bg-stone-900">
                <table className="w-full min-w-[26rem] text-sm">
                  <thead>
                    <tr className="border-b border-stone-200 text-left text-xs uppercase text-stone-500 dark:border-stone-700">
                      <th scope="col" className="px-4 py-2">Kennziffer</th>
                      <th scope="col" className="px-4 py-2">Bedeutung</th>
                      <th scope="col" className="px-4 py-2 text-right">Betrag</th>
                    </tr>
                  </thead>
                  <tbody>
                    {daten.zeilen.map((z, i) => (
                      <tr key={i} className="border-b border-stone-100 last:border-0 dark:border-stone-800">
                        <td className="zahlen px-4 py-2 font-semibold">{z.kennziffer}</td>
                        <td className="px-4 py-2 text-stone-700 dark:text-stone-300">
                          {z.bezeichnung}
                          {!z.verifiziert && (
                            <span className="ml-2 text-xs text-amber-700 dark:text-amber-500">
                              ungeprüft
                            </span>
                          )}
                        </td>
                        <td className="zahlen px-4 py-2 text-right">{z.betrag}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {/* Nicht zuordenbare Beträge */}
          {daten.nicht_zugeordnet.length > 0 && (
            <section className="rounded-lg border border-amber-300 bg-amber-50 p-5 dark:border-amber-800 dark:bg-amber-950">
              <h2 className="mb-2 font-medium text-amber-900 dark:text-amber-200">
                Noch keiner Formularzeile zugeordnet
              </h2>
              {/* KEIN Pauschalsatz mehr. Es gibt zwei Fälle, und sie
                  unterscheiden sich in genau der Frage, die den Nutzer
                  interessiert: Ist der Betrag in der Zahllast oben enthalten?

                  Bei einem Schlüssel ohne hinterlegte Art überspringt die
                  Berechnung die Summenbildung — der Betrag fehlt dann im
                  Formular UND in der Zahllast. Der frühere Satz behauptete
                  für beide Fälle, die Beträge zählten in die Zahllast. Für
                  den ersten war das falsch, und zwar auf dem Bildschirm, von
                  dem der Nutzer ins ELSTER-Portal abschreibt. */}
              <p className="mb-3 text-sm text-amber-900 dark:text-amber-200">
                Diese Beträge haben keine Kennziffer und fehlen deshalb im
                Formular. Was mit ihnen in der Zahllast oben passiert, steht
                bei jedem einzeln — das gehört vor der Abgabe geklärt.
              </p>
              <ul className="flex flex-col gap-3 text-sm">
                {daten.nicht_zugeordnet.map((o, i) => (
                  <li key={i} className="text-amber-900 dark:text-amber-200">
                    <p>
                      <span className="zahlen font-semibold">
                        Schlüssel {o.steuerschluessel}
                      </span>
                      {o.bezeichnung ? ` — ${o.bezeichnung}` : ""}
                      <span className="zahlen">
                        {" "}
                        · Bemessung {o.bemessung} · Steuer {o.steuer}
                      </span>
                    </p>
                    <p className="mt-0.5 text-xs">{o.grund}</p>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <p className="rounded-md border border-stone-300 bg-stone-50 p-4 text-sm text-stone-700 dark:border-stone-700 dark:bg-stone-950 dark:text-stone-300">
            {daten.abgabe}
          </p>
        </div>
      )}
    </div>
  );
}

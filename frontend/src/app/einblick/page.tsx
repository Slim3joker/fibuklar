"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ApiFehler, api, type Einblick } from "@/lib/api";
import { Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";
import { Kennzahlen } from "@/components/einblick/Kennzahlen";
import { Monatsbalken } from "@/components/einblick/Monatsbalken";
import { Rangliste } from "@/components/einblick/Rangliste";
import { Sankey } from "@/components/einblick/Sankey";
import { ZahlenTabelle } from "@/components/einblick/ZahlenTabelle";
import { MONATE_KURZ, UST_NAME } from "@/components/einblick/format";

/**
 * Einblick (EINBLICK-01): die Anlage EÜR als Bild. Dieselben Zahlen wie das
 * Formular, aufgeteilt nach Herkunft, Kostenart und Monat.
 */
export default function EinblickSeite() {
  const [jahr, setJahr] = useState(new Date().getFullYear());
  const [daten, setDaten] = useState<Einblick | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);

  useEffect(() => {
    let aktiv = true;
    api
      .einblick(jahr)
      .then((d) => aktiv && setDaten(d))
      .catch((f) => {
        if (!aktiv) return;
        setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
        setDaten(null);
      })
      .finally(() => aktiv && setLaedt(false));
    return () => {
      aktiv = false;
    };
  }, [jahr]);

  const leer = daten && Number(daten.einnahmen) === 0 && Number(daten.ausgaben) === 0;

  return (
    <div className="mx-auto w-full max-w-5xl p-6">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-3 border-b border-stone-900 pb-4 dark:border-stone-200">
        <div>
          <Logo />
          <h1 className="mt-1 text-3xl font-semibold">Einblick</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Wie steht das Geschäft steuerlich da? Dieselben Zahlen wie in der Anlage EÜR.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-sm">
            <span className="sr-only">Jahr</span>
            <input type="number" value={jahr} min={2000} max={2100}
              onChange={(e) => {
                setLaedt(true);
                setFehler("");
                setJahr(Number(e.target.value));
              }}
              className="zahlen w-24 rounded-md border border-stone-300 bg-white px-3 py-1.5 dark:border-stone-700 dark:bg-stone-900" />
          </label>
          <div className="flex overflow-hidden rounded-sm border border-stone-900 text-xs uppercase tracking-wider dark:border-stone-200"
            role="group" aria-label="Sicht">
            <span className="bg-stone-900 px-3 py-1.5 text-white dark:bg-stone-100 dark:text-stone-900">Steuer-Sicht</span>
            <button type="button" disabled title="kommt in einer späteren Stufe"
              className="cursor-not-allowed px-3 py-1.5 text-stone-400">Geld-Sicht</button>
          </div>
          <nav className="flex gap-4 text-sm">
            <Link href="/" className="underline underline-offset-4">Übersicht</Link>
            <Link href="/eur" className="underline underline-offset-4">Anlage EÜR</Link>
            <Link href="/bwa" className="underline underline-offset-4">BWA</Link>
          </nav>
        </div>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {laedt && <p role="status" className="text-sm text-stone-600 dark:text-stone-400">Wird berechnet …</p>}

      {daten && !laedt && (daten.hinweise.length > 0 || daten.stand.vorlaeufig) && (
        <aside className="mb-5 rounded-md border border-stone-300 bg-stone-50 p-3 text-sm dark:border-stone-700 dark:bg-stone-900">
          {daten.stand.vorlaeufig && (
            <p>Vorläufig: Das Jahr {daten.jahr} ist noch nicht abgeschlossen.
              {daten.stand.letzte_buchung && <> Letzte Buchung am <span className="zahlen">{new Date(daten.stand.letzte_buchung).toLocaleDateString("de-DE")}</span>.</>}
            </p>
          )}
          {daten.hinweise.length > 0 && (
            <details className="mt-1">
              <summary className="cursor-pointer text-stone-600 underline underline-offset-4 dark:text-stone-400">
                {daten.hinweise.length === 1 ? "1 Hinweis zur Anlage EÜR" : `${daten.hinweise.length} Hinweise zur Anlage EÜR`}
              </summary>
              <ul className="mt-1 list-disc pl-5 text-stone-600 dark:text-stone-400">
                {daten.hinweise.map((h) => <li key={h}>{h}</li>)}
              </ul>
            </details>
          )}
        </aside>
      )}

      {daten && !laedt && leer && (
        <p className="text-sm text-stone-600 dark:text-stone-400">Für {daten.jahr} ist noch nichts gebucht.</p>
      )}

      {daten && !laedt && !leer && (
        <>
          <Kennzahlen daten={daten} />

          <section className="mb-8">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-stone-500">Wohin fließen die Einnahmen?</h2>
            <p className="mb-3 mt-1 max-w-3xl text-sm text-stone-600 dark:text-stone-400">
              Links kommt das Geld herein, rechts siehst du, wofür es verwendet wurde. Fahr mit der Maus über einen Strom für den Betrag.
            </p>
            <div className="border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-950">
              <Sankey daten={daten} />
            </div>
            <p className="mt-3 border-l-4 border-teal-700 bg-teal-50 px-4 py-2 text-sm dark:bg-teal-950">
              <b>Steuerlich gedacht:</b> Versteuert wird nur, was als Gewinn übrig bleibt. Jeder Euro, der als Betriebsausgabe gebucht ist, senkt den Gewinn.
              Der graue Strom ist die Umsatzsteuer: Sie kommt mit den Einnahmen herein und geht als Vorsteuer und Zahlung ans Finanzamt wieder hinaus – über die Zeit gleicht sie sich aus.
            </p>
            <ZahlenTabelle titel="Flussdiagramm" spalten={["Strom", "Betrag"]} zeilen={[
              ...daten.quellen.map((q) => [`Einnahme: ${q.bezeichnung}`, { betrag: q.betrag }]),
              [`Einnahme: ${UST_NAME}`, { betrag: daten.umsatzsteuer.ein }],
              ...daten.kostenarten.map((k) => [`Ausgabe: ${k.bezeichnung}`, { betrag: k.betrag }]),
              [`Ausgabe: ${UST_NAME}`, { betrag: daten.umsatzsteuer.aus }],
              [Number(daten.ergebnis) < 0 ? "Verlust" : "Gewinn", { betrag: daten.ergebnis }],
            ]} />
          </section>

          <div className="grid gap-6 lg:grid-cols-[3fr_2fr]">
            <section>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-stone-500">Monat für Monat</h2>
              <p className="mb-3 mt-1 text-sm text-stone-600 dark:text-stone-400">
                Grün: Einnahmen. Rot: Ausgaben. Die Linie zeigt, wie sich das Ergebnis übers Jahr aufbaut.
              </p>
              <div className="border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-950">
                <Monatsbalken monate={daten.monate} />
              </div>
              <ZahlenTabelle titel="Monatsverlauf" spalten={["Monat", "Einnahmen", "Ausgaben", "Bis hier"]}
                zeilen={daten.monate.map((m) => [MONATE_KURZ[m.monat - 1], { betrag: m.einnahmen }, { betrag: m.ausgaben }, { betrag: m.ergebnis_kumuliert }])} />
            </section>
            <section>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-stone-500">Größte Kostenarten</h2>
              <p className="mb-3 mt-1 text-sm text-stone-600 dark:text-stone-400">Wofür das meiste Geld ausgegeben wurde, ohne Umsatzsteuer.</p>
              <div className="border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-950">
                <Rangliste kostenarten={daten.kostenarten} />
              </div>
            </section>
          </div>
        </>
      )}
    </div>
  );
}

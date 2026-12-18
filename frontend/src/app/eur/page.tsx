"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useState } from "react";

import { ApiFehler, api, type AnlageEUR } from "@/lib/api";
import { Meldung } from "@/components/formular";
import { PdfKnopf } from "@/components/pdfknopf";
import { Logo } from "@/components/logo";

function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

const BLOCKNAME: Record<string, string> = {
  BETRIEBSEINNAHMEN: "Betriebseinnahmen",
  BETRIEBSAUSGABEN: "Betriebsausgaben",
  ERGEBNIS: "Ergebnis",
};

/**
 * Anlage EÜR.
 *
 * Die Seite ist zum Abschreiben gebaut, nicht zum Anschauen: links die
 * Zeilennummer des Formulars, rechts der Betrag, dazwischen so wenig wie
 * möglich. Wer in ELSTER sitzt, geht die Liste von oben nach unten durch.
 *
 * Der Vorbehalt steht oben und nicht unten. Die Zeilennummern sind nicht
 * gegen das amtliche Formular geprüft — das muss man wissen, bevor man
 * anfängt zu tippen, nicht danach.
 */
export default function EURSeite() {
  const heute = new Date();
  // Voreinstellung ist das Vorjahr: Die Erklärung macht man rückwirkend.
  const [jahr, setJahr] = useState(heute.getFullYear() - 1);
  const [daten, setDaten] = useState<AnlageEUR | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);

  const laden = useCallback(() => {
    setLaedt(true);
    setFehler("");
    api
      .anlageEur(jahr)
      .then(setDaten)
      .catch((f) => {
        setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
        setDaten(null);
      })
      .finally(() => setLaedt(false));
  }, [jahr]);

  useEffect(() => {
    laden();
  }, [laden]);

  let letzterBlock = "";

  return (
    <div className="mx-auto w-full max-w-4xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Anlage EÜR</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Zeile für Zeile zum Abschreiben in ELSTER. Übermittelt wird nichts.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/bwa" className="underline underline-offset-4">BWA</Link>
          <Link href="/ustva" className="underline underline-offset-4">Umsatzsteuer</Link>
          <Link href="/einkommensteuer" className="underline underline-offset-4">Einkommensteuer</Link>
        </nav>
      </header>

      <div className="mb-5 flex items-end gap-3">
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium">Veranlagungszeitraum</span>
          <input
            type="number"
            value={jahr}
            min={2000}
            max={2100}
            onChange={(e) => setJahr(Number(e.target.value))}
            className="zahlen w-28 rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
          />
        </label>
        <PdfKnopf href={`/api/eur/pdf?jahr=${jahr}`} titel="Als PDF zum Abschreiben" />
      </div>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {laedt && (
        <p role="status" className="text-sm text-stone-600 dark:text-stone-400">
          Wird berechnet …
        </p>
      )}

      {daten && !laedt && (
        <>
          {!daten.verifiziert && (
            <div className="mb-5">
              <Meldung>
                <strong>Die Zeilennummern sind nicht geprüft.</strong> Sie sind nicht
                gegen den amtlichen Vordruck der Anlage EÜR{" "}
                {daten.veranlagungszeitraum} abgeglichen. Gleiche jede Zeile ab,
                bevor du sie überträgst — die Beträge stimmen, die Zeilennummern
                können abweichen.
              </Meldung>
            </div>
          )}
          {daten.verifiziert && !daten.zuordnung_verifiziert && (
            <div className="mb-5">
              <Meldung art="hinweis">
                <strong>Zeilennummern geprüft, Kontenzuordnung nicht.</strong> Nummern
                und Bezeichnungen entsprechen dem amtlichen Vordruck{" "}
                {daten.veranlagungszeitraum}. Welche Konten in welche Zeile laufen, ist
                aus den Kontenbezeichnungen abgeleitet und nicht gegen DATEV geprüft —
                Summe und Gewinn stimmen, die Aufteilung auf die Einzelzeilen prüfe
                beim Übertragen.
              </Meldung>
            </div>
          )}

          <div className="mb-6 rounded-lg border border-teal-200 bg-teal-50 p-5 dark:border-teal-900 dark:bg-teal-950">
            <p className="text-sm text-teal-900 dark:text-teal-200">
              Steuerpflichtiger Überschuss {daten.veranlagungszeitraum}
            </p>
            <p
              className={`zahlen mt-1 text-3xl font-semibold ${
                Number(daten.gewinn) < 0
                  ? "text-red-700 dark:text-red-400"
                  : "text-teal-900 dark:text-teal-100"
              }`}
            >
              {euro(daten.gewinn)} €
            </p>
            <p className="mt-1 text-xs text-teal-900 dark:text-teal-300">
              Ausgangspunkt für die Erklärung, nicht ihr Ergebnis — Kürzungen sind
              nicht berücksichtigt.
            </p>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full min-w-[34rem] border-collapse text-sm">
              <tbody>
                {daten.zeilen.map((z) => {
                  const neuerBlock = z.block !== letzterBlock;
                  letzterBlock = z.block;
                  return (
                    <Fragment key={z.zeile}>
                      {neuerBlock && (
                        <tr>
                          <td
                            colSpan={3}
                            className="pt-5 pb-1 text-xs font-semibold uppercase tracking-wider text-stone-500"
                          >
                            {BLOCKNAME[z.block]}
                          </td>
                        </tr>
                      )}
                      <tr
                        className={
                          z.ist_summe
                            ? "border-t border-stone-300 bg-stone-50 font-semibold dark:border-stone-700 dark:bg-stone-900"
                            : "border-b border-stone-100 dark:border-stone-800"
                        }
                      >
                        <td className="zahlen w-14 py-2 pr-3 align-top text-stone-500">
                          {z.ist_summe ? "" : z.zeile}
                        </td>
                        <td className="py-2 pr-3">
                          {z.bezeichnung}
                          {z.erlaeuterung && (
                            <p className="mt-0.5 text-xs text-stone-500">
                              {z.erlaeuterung}
                            </p>
                          )}
                          {z.nicht_abziehbar !== null && (
                            <p className="mt-0.5 text-xs text-stone-700 dark:text-stone-300">
                              Spalte „nicht abziehbar“:{" "}
                              <span className="zahlen font-medium">
                                {euro(z.nicht_abziehbar)} €
                              </span>{" "}
                              — geht nicht in die Summe
                            </p>
                          )}
                        </td>
                        <td
                          className={`zahlen w-32 py-2 text-right align-top ${
                            Number(z.betrag) === 0 && !z.ist_summe
                              ? "text-stone-300 dark:text-stone-700"
                              : Number(z.betrag) < 0
                                ? "text-red-700 dark:text-red-400"
                                : ""
                          }`}
                        >
                          {euro(z.betrag)}
                        </td>
                      </tr>
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Was nirgends hinpasst */}
          {daten.nicht_zugeordnet.length > 0 && (
            <section className="mt-6 rounded-lg border border-amber-300 bg-amber-50 p-4 dark:border-amber-900 dark:bg-amber-950">
              <h2 className="mb-1 font-medium text-amber-900 dark:text-amber-100">
                Keiner Formularzeile zugeordnet
              </h2>
              <p className="mb-3 text-sm text-amber-900 dark:text-amber-200">
                Diese Konten haben Bewegung, gehören aber keiner Zeile an. Ihre
                Beträge fehlen im Überschuss oben.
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

          {/* Kontrollrechnung */}
          <section
            className={`mt-6 rounded-lg border p-4 text-sm ${
              daten.kontrolle.stimmt
                ? "border-stone-200 bg-white dark:border-stone-800 dark:bg-stone-900"
                : "border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950"
            }`}
          >
            <h2 className="mb-2 font-medium">
              Kontrollrechnung{" "}
              {daten.kontrolle.stimmt ? (
                <span className="text-teal-800 dark:text-teal-400">geht auf</span>
              ) : (
                <span className="text-red-700 dark:text-red-400">
                  weicht ab — bitte prüfen
                </span>
              )}
            </h2>
            <p className="mb-3 text-stone-600 dark:text-stone-400">
              Der Überschuss muss dem Ergebnis aller Erfolgskonten zuzüglich der
              Umsatzsteuerzeilen entsprechen. Geht die Rechnung nicht auf, stimmt
              etwas an der Zuordnung.
            </p>
            <dl className="grid grid-cols-[1fr_auto] gap-x-6 gap-y-1">
              {[
                ["Ergebnis aller Erfolgskonten (netto)", daten.kontrolle.ergebnis_alle_erfolgskonten],
                ["Wirkung der Umsatzsteuerzeilen", daten.kontrolle.wirkung_umsatzsteuerzeilen],
                ["zuzüglich nicht abziehbar", daten.kontrolle.nicht_abziehbar],
                ["abzüglich nicht zugeordnet (Ertrag − Aufwand)", daten.kontrolle.nicht_zugeordnet],
                ["erwarteter Überschuss", daten.kontrolle.erwarteter_gewinn],
                ["ausgewiesener Überschuss", daten.kontrolle.ausgewiesener_gewinn],
                ["Differenz", daten.kontrolle.differenz],
              ].map(([label, wert]) => (
                <div key={label} className="contents">
                  <dt className="text-stone-600 dark:text-stone-400">{label}</dt>
                  <dd className="zahlen text-right">{euro(wert)} €</dd>
                </div>
              ))}
            </dl>
          </section>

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

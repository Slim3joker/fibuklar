"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import {
  ApiFehler,
  api,
  type WertabgabeArt,
  type WertabgabeEingabeart,
  type WertabgabeErgebnis,
  type WertabgabeUebersicht,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { alsCent, ausCent } from "@/lib/betrag";
import { Logo } from "@/components/logo";

function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function datumDeutsch(iso: string): string {
  const [j, m, t] = iso.split("-");
  return `${t}.${m}.${j}`;
}

/** Die Überschriften der Gruppen aus dem Seed — in der Reihenfolge des Seeds. */
const GRUPPEN_TITEL: Record<string, string> = {
  KFZ: "Fahrzeug",
  TELEFON: "Telefon und Internet",
  WARE: "Waren",
  LEISTUNG: "Leistungen",
  NUTZUNG: "Andere Gegenstände",
};

/**
 * Unentgeltliche Wertabgaben (S6.11).
 *
 * Wer Waren aus dem eigenen Regal nimmt oder den Firmenwagen privat fährt, hat
 * eine Betriebseinnahme. Ohne diese Maske bleiben die Zeilen 20 und 21 der
 * Anlage EÜR still leer — das Formular sieht vollständig aus, und trotzdem
 * fehlt Geld auf der Einnahmenseite.
 *
 * Zwei Entscheidungen, die man der Seite ansehen soll:
 *
 * **Eingegeben wird brutto, umschaltbar auf netto.** Brutto ist die Zahl, die
 * ein Mensch im Kopf hat, und dieselbe Lesart wie in der Buchungsmaske.
 * Gerechnet und in die EÜR getragen wird aber immer der Nettowert — die
 * Bemessungsgrundlage nach § 10 Abs. 4 UStG. Netto braucht, wer einen
 * amtlichen Pauschbetrag oder einen Einkaufspreis ansetzt; die stehen netto in
 * der Quelle, und wer so einen Wert ins Bruttofeld tippt, setzt eine zu
 * niedrige Betriebseinnahme an. Deshalb ist die Lesart ein sichtbarer Schalter
 * und keine Annahme, und die Vorschau zeigt stets alle drei Zahlen.
 *
 * **Die Zielzeile steht vor dem Buchen da**, nicht erst hinterher. Sie ist der
 * eigentliche Zweck des Vorgangs, und sie ist ungeprüft — der amberfarbene
 * Hinweis an der Art sagt das.
 */
export default function WertabgabeSeite() {
  const heute = new Date();
  const [jahr, setJahr] = useState(heute.getFullYear());
  const [uebersicht, setUebersicht] = useState<WertabgabeUebersicht | null>(null);

  const [art, setArt] = useState("");
  // Leer heisst „noch nicht angefasst" — dann gilt der Jahresletzte des
  // gewaehlten Jahres. Das wird abgeleitet und nicht in einem Effekt gesetzt:
  // Ein Datum aus dem falschen Jahr waere die haeufigste stille Fehlbedienung
  // (die Umsatzsteuer entstuende im falschen Zeitraum), und eine abgeleitete
  // Groesse kann gar nicht erst hinter dem Jahr zurueckbleiben.
  const [datumEingabe, setDatumEingabe] = useState("");
  const [betrag, setBetrag] = useState("");
  // Brutto ist die Vorgabe: dieselbe Lesart wie in der Buchungsmaske und die
  // Zahl, die ein Mensch im Kopf hat. Der Schalter steht trotzdem da, weil die
  // amtlichen Pauschbeträge netto in der Tabelle stehen — wer so einen Wert
  // ins Bruttofeld tippt, setzt eine zu niedrige Betriebseinnahme an.
  const [eingabeart, setEingabeart] = useState<WertabgabeEingabeart>("BRUTTO");
  const [beschreibung, setBeschreibung] = useState("");

  const [fehler, setFehler] = useState("");
  const [ergebnis, setErgebnis] = useState<WertabgabeErgebnis | null>(null);
  const [laedt, setLaedt] = useState(false);

  const laden = useCallback(() => {
    api
      .wertabgabeUebersicht(jahr)
      .then(setUebersicht)
      .catch(() => setUebersicht(null));
  }, [jahr]);

  useEffect(() => {
    laden();
  }, [laden]);

  const datum =
    datumEingabe && datumEingabe.startsWith(`${jahr}-`)
      ? datumEingabe
      : `${jahr}-12-31`;

  const arten = useMemo(() => uebersicht?.arten ?? [], [uebersicht]);
  const gewaehlt: WertabgabeArt | undefined = arten.find((a) => a.art === art);

  const gruppen = useMemo(() => {
    const reihenfolge: string[] = [];
    const nach: Record<string, WertabgabeArt[]> = {};
    for (const a of arten) {
      if (!nach[a.gruppe]) {
        nach[a.gruppe] = [];
        reihenfolge.push(a.gruppe);
      }
      nach[a.gruppe].push(a);
    }
    return reihenfolge.map((g) => ({ gruppe: g, arten: nach[g] }));
  }, [arten]);

  /**
   * Vorschau — nur zur Anzeige, gerechnet wird am Server.
   *
   * Sie zeigt immer alle drei Zahlen, unabhängig von der Lesart. Das ist der
   * eigentliche Schutz gegen die vertauschte Eingabeart: Wer 119 € eingibt und
   * darunter „Bemessungsgrundlage 100,00 €" liest, merkt sofort, wenn er den
   * falschen Schalter stehen hat.
   */
  const vorschau = useMemo(() => {
    if (!gewaehlt) return null;
    const eingegeben = alsCent(betrag);
    if (eingegeben <= 0) return null;
    const satz = gewaehlt.steuersatz ? Number(gewaehlt.steuersatz) : 0;
    if (satz === 0) return { netto: eingegeben, steuer: 0, brutto: eingegeben };
    if (eingabeart === "BRUTTO") {
      // Dieselbe Rechnung wie `steuerlogik.steuer_aus_brutto` am Server.
      const steuer = Math.round((eingegeben * satz) / (100 + satz));
      return { netto: eingegeben - steuer, steuer, brutto: eingegeben };
    }
    const steuer = Math.round((eingegeben * satz) / 100);
    return { netto: eingegeben, steuer, brutto: eingegeben + steuer };
  }, [gewaehlt, betrag, eingabeart]);

  async function buchen(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setErgebnis(null);
    if (!gewaehlt) {
      setFehler("Bitte zuerst eine Entnahmeart wählen.");
      return;
    }
    const cent = alsCent(betrag);
    if (cent <= 0) {
      setFehler("Bitte eine Bemessungsgrundlage größer als null eintragen.");
      return;
    }
    setLaedt(true);
    try {
      const r = await api.wertabgabeBuchen({
        art: gewaehlt.art,
        datum,
        // Punktform für den Server: dort wird daraus ein Decimal.
        betrag: (cent / 100).toFixed(2),
        eingabeart,
        beschreibung: beschreibung.trim() || null,
      });
      setErgebnis(r);
      setBetrag("");
      setBeschreibung("");
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  const gebucht = uebersicht?.gebucht ?? [];
  // Ohne Steuersatz ist der Umschalter gegenstandslos — dann steht er auch
  // nicht da. Ein Schalter ohne Wirkung ist eine Einladung zum Rätseln.
  const ohneSteuer = !gewaehlt?.steuersatz;

  return (
    <div className="mx-auto w-full max-w-4xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Unentgeltliche Wertabgaben</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Was privat aus dem Betrieb geht, ist eine Betriebseinnahme: Waren
            aus dem eigenen Regal, der Firmenwagen am Wochenende, der private
            Anteil am Telefon. Jede Buchung bekommt einen Eigenbeleg, den die
            App selbst erzeugt.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/eur" className="underline underline-offset-4">Anlage EÜR</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      <div className="mb-5 flex items-center gap-2">
        <label htmlFor="jahr" className="text-sm font-medium">Wirtschaftsjahr</label>
        <input
          id="jahr"
          type="number"
          value={jahr}
          onChange={(e) => setJahr(Number(e.target.value))}
          className="w-28 rounded-md border border-stone-300 bg-white px-3 py-1.5 text-stone-900 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100 zahlen"
        />
      </div>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {ergebnis && (
        <div className="mb-4">
          <Meldung art="erfolg">
            {ergebnis.hinweis}{" "}
            <Link
              href={`/api/beleg/${ergebnis.eigenbeleg_id}`}
              className="underline underline-offset-2"
            >
              Eigenbeleg ansehen
            </Link>
          </Meldung>
          {ergebnis.warnungen.length > 0 && (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-stone-600 dark:text-stone-400">
              {ergebnis.warnungen.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <form
        onSubmit={buchen}
        noValidate
        className="rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900"
      >
        <div className="flex flex-col gap-1.5">
          <label htmlFor="art" className="text-sm font-medium">Was wurde entnommen?</label>
          <select
            id="art"
            value={art}
            onChange={(e) => setArt(e.target.value)}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
          >
            <option value="">— bitte wählen —</option>
            {gruppen.map(({ gruppe, arten: g }) => (
              <optgroup key={gruppe} label={GRUPPEN_TITEL[gruppe] ?? gruppe}>
                {g.map((a) => (
                  <option key={a.art} value={a.art}>
                    {a.bezeichnung}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </div>

        {gewaehlt && (
          <div className="mt-3 rounded-md border border-stone-200 bg-stone-50 p-3 text-sm dark:border-stone-800 dark:bg-stone-950">
            <p className="text-stone-700 dark:text-stone-300">
              Bucht auf {gewaehlt.ertragskonto} {gewaehlt.ertrag_bezeichnung}
              {" · "}
              <strong>Anlage EÜR Zeile {gewaehlt.eur_zeile}</strong>
              {" · "}
              {gewaehlt.steuersatz
                ? `${euro(gewaehlt.steuersatz)} % Umsatzsteuer`
                : "ohne Umsatzsteuer"}
              {" · "}
              {gewaehlt.paragraph}
            </p>
            {gewaehlt.erlaeuterung && (
              <p className="mt-2 text-stone-700 dark:text-stone-300">
                {gewaehlt.erlaeuterung}
              </p>
            )}
            {!gewaehlt.verifiziert && (
              <p className="mt-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-amber-900 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-200">
                Konto, Steuerschlüssel und Formularzeile dieser Entnahmeart sind
                noch nicht gegen DATEV und die amtliche Anleitung zur Anlage EÜR
                geprüft. Der Eigenbeleg wird entsprechend gekennzeichnet.
              </p>
            )}
          </div>
        )}

        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <Feld
            label="Tag der Entnahme"
            type="date"
            value={datum}
            onChange={(e) => setDatumEingabe(e.target.value)}
            hinweis="Die Umsatzsteuer entsteht in diesem Zeitraum. Bei monatlicher Kfz-Nutzung also je Monat eine Buchung, nicht alles auf den 31.12."
          />
          <div>
            <Feld
              label={eingabeart === "BRUTTO" ? "Wert (brutto)" : "Wert (netto)"}
              value={betrag}
              onChange={(e) => setBetrag(e.target.value)}
              inputMode="decimal"
              className="zahlen"
              hinweis={
                ohneSteuer
                  ? "Ohne Umsatzsteuer sind netto und brutto dasselbe."
                  : eingabeart === "BRUTTO"
                    ? "Die Umsatzsteuer wird herausgerechnet."
                    : "Die Umsatzsteuer kommt obendrauf (§ 10 Abs. 4 UStG)."
              }
            />
            {!ohneSteuer && (
              <fieldset className="mt-2">
                <legend className="sr-only">Wie ist der Betrag zu lesen?</legend>
                <div className="flex gap-4 text-sm">
                  {(["BRUTTO", "NETTO"] as WertabgabeEingabeart[]).map((wahl) => (
                    <label key={wahl} className="flex items-center gap-1.5">
                      <input
                        type="radio"
                        name="eingabeart"
                        value={wahl}
                        checked={eingabeart === wahl}
                        onChange={() => setEingabeart(wahl)}
                      />
                      {wahl === "BRUTTO" ? "brutto (mit USt)" : "netto (ohne USt)"}
                    </label>
                  ))}
                </div>
              </fieldset>
            )}
          </div>
        </div>

        {eingabeart === "NETTO" && !ohneSteuer && (
          <p className="mt-2 text-xs text-stone-600 dark:text-stone-400">
            Netto ist richtig, wenn der Wert aus einer Quelle kommt, die ohne
            Umsatzsteuer rechnet — die amtlichen Pauschbeträge für
            Warenentnahmen und der Einkaufspreis nach § 10 Abs. 4 S. 1 Nr. 1
            UStG stehen so da.
          </p>
        )}

        <div className="mt-4 flex flex-col gap-1.5">
          <label htmlFor="ermittlung" className="text-sm font-medium">
            Wie wurde der Wert ermittelt?
          </label>
          <p className="text-xs text-stone-600 dark:text-stone-400">
            Der Wert einer Entnahme ist eine Schätzung. Ohne festgehaltene
            Grundlage lässt sie sich in einer Prüfung nicht verteidigen
            (§ 162 AO). Beispiel: &bdquo;1-%-Regelung, Bruttolistenpreis
            40.000 &euro;&ldquo; oder &bdquo;30 % privater Telefonanteil,
            Dreimonatsaufzeichnung&ldquo;.
          </p>
          <textarea
            id="ermittlung"
            value={beschreibung}
            onChange={(e) => setBeschreibung(e.target.value)}
            rows={2}
            maxLength={1000}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
          />
        </div>

        {vorschau && gewaehlt && (
          <p className="mt-4 rounded-md border border-stone-200 bg-stone-50 px-3 py-2 text-sm text-stone-700 dark:border-stone-800 dark:bg-stone-950 dark:text-stone-300">
            Bemessungsgrundlage <strong>{ausCent(vorschau.netto)} €</strong>
            {" + "}
            Umsatzsteuer <strong>{ausCent(vorschau.steuer)} €</strong>
            {" = gebucht "}
            <strong>{ausCent(vorschau.brutto)} €</strong>. In Zeile{" "}
            {gewaehlt.eur_zeile} der Anlage EÜR erscheint die
            Bemessungsgrundlage.
          </p>
        )}

        <div className="mt-4">
          <Knopf type="submit" laedt={laedt}>Buchen</Knopf>
        </div>
      </form>

      {/* ---------------------------------------------------------------- */}
      {/* Was bisher gebucht ist — und was daraus im Formular wird.         */}
      {/* ---------------------------------------------------------------- */}
      <section className="mt-8">
        <h2 className="mb-3 text-lg font-semibold">Gebucht im Jahr {jahr}</h2>

        {(uebersicht?.je_eur_zeile.length ?? 0) > 0 && (
          <div className="mb-4 rounded-md border border-teal-200 bg-teal-50 p-3 text-sm dark:border-teal-900 dark:bg-teal-950">
            <p className="mb-1 font-medium text-teal-900 dark:text-teal-200">
              Das steht damit in der Anlage EÜR:
            </p>
            <ul className="space-y-0.5 text-teal-900 dark:text-teal-200">
              {uebersicht?.je_eur_zeile.map((z) => (
                <li key={z.eur_zeile}>
                  Zeile {z.eur_zeile}: <strong>{euro(z.summe)} €</strong>
                </li>
              ))}
            </ul>
            <p className="mt-1 text-xs text-teal-900/80 dark:text-teal-200/80">
              Netto — die Umsatzsteuer darauf läuft über die
              Umsatzsteuerzeilen, nicht über die Entnahmezeilen.
            </p>
          </div>
        )}

        {gebucht.length === 0 ? (
          <Meldung art="hinweis">
            Für {jahr} ist noch keine Wertabgabe gebucht. Das ist nur dann
            richtig, wenn tatsächlich nichts privat aus dem Betrieb gegangen
            ist — die Zeilen 20 und 21 der Anlage EÜR bleiben sonst leer, ohne
            dass das Formular es anzeigt.
          </Meldung>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-stone-200 dark:border-stone-800">
            <table className="w-full text-sm">
              <thead className="bg-stone-100 text-left dark:bg-stone-900">
                <tr>
                  <th className="px-3 py-2 font-medium">Datum</th>
                  <th className="px-3 py-2 font-medium">Vorgang</th>
                  <th className="px-3 py-2 text-right font-medium">Netto</th>
                  <th className="px-3 py-2 text-right font-medium">USt</th>
                  <th className="px-3 py-2 text-center font-medium">EÜR</th>
                  <th className="px-3 py-2 font-medium">Beleg</th>
                </tr>
              </thead>
              <tbody>
                {gebucht.map((g) => (
                  <tr
                    key={g.id}
                    className="border-t border-stone-200 align-top dark:border-stone-800"
                  >
                    <td className="px-3 py-2 zahlen">{datumDeutsch(g.datum)}</td>
                    <td className="px-3 py-2">
                      {g.bezeichnung}
                      {g.beschreibung && (
                        <span className="block text-xs text-stone-600 dark:text-stone-400">
                          {g.beschreibung}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-right zahlen">
                      {euro(g.bemessungsgrundlage)} €
                    </td>
                    <td className="px-3 py-2 text-right zahlen">
                      {euro(g.umsatzsteuer)} €
                    </td>
                    <td className="px-3 py-2 text-center zahlen">{g.eur_zeile ?? "—"}</td>
                    <td className="px-3 py-2">
                      <Link
                        href={`/api/beleg/${g.eigenbeleg_id}`}
                        className="underline underline-offset-2"
                      >
                        Eigenbeleg
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {gebucht.length > 0 && (
          <p className="mt-2 text-xs text-stone-600 dark:text-stone-400">
            Buchungen sind unveränderbar. Stimmt etwas nicht, hilft nur ein{" "}
            <Link href="/journal" className="underline underline-offset-2">
              Storno im Journal
            </Link>{" "}
            — danach lässt sich die Wertabgabe neu buchen.
          </p>
        )}
      </section>

      {uebersicht && arten.length === 0 && (
        <div className="mt-6">
          <Meldung art="hinweis">
            Für {jahr} ist keine Entnahmeart hinterlegt. Bitte
            app/seed/wertabgabe_art.csv laden.
          </Meldung>
        </div>
      )}
    </div>
  );
}

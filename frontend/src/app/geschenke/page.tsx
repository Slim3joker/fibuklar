"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  ApiFehler,
  api,
  type GeschenkErgebnis,
  type GeschenkVorschau,
  type GeschenkeUebersicht,
  type Kategorie,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { Hinweistafel } from "@/components/hinweistafel";
import { Logo } from "@/components/logo";

function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

const eingabeStil =
  "rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100";

/**
 * Geschenke an Geschäftspartner (S6.14, § 4 Abs. 5 S. 1 Nr. 1 EStG).
 *
 * Die Freigrenze gilt je Empfänger und Wirtschaftsjahr. Deshalb ist der
 * Empfänger Pflicht, und die Vorschau zeigt, was an ihn schon gebucht ist:
 * Das dritte Geschenk zu 20 € kann die beiden ersten nachträglich nicht
 * abziehbar machen. Die Seite kann die früheren nicht umbuchen — Buchungen
 * sind unveränderbar —, sie nennt sie und verlangt Storno und Neubuchung.
 *
 * Der Server entscheidet (netto oder brutto, welches Konto); die Seite zeigt.
 */
export default function GeschenkeSeite() {
  const heute = new Date().toISOString().slice(0, 10);
  const [datum, setDatum] = useState(heute);
  const [betrag, setBetrag] = useState("");
  const [empfaenger, setEmpfaenger] = useState("");
  const [gegenstand, setGegenstand] = useState("");
  const [zahlungswege, setZahlungswege] = useState<Kategorie[]>([]);
  const [zahlungsweg, setZahlungsweg] = useState("1200");
  const [vorschau, setVorschau] = useState<GeschenkVorschau | null>(null);
  const [fehler, setFehler] = useState("");
  const [ergebnis, setErgebnis] = useState<GeschenkErgebnis | null>(null);
  const [laedt, setLaedt] = useState(false);
  const [uebersicht, setUebersicht] = useState<GeschenkeUebersicht | null>(null);

  const jahr = Number(datum.slice(0, 4)) || new Date().getFullYear();

  useEffect(() => {
    api
      .kategorien(jahr)
      .then((k) => {
        setZahlungswege(k.zahlungswege);
        if (k.zahlungswege.length && !k.zahlungswege.some((z) => z.konto_nr === zahlungsweg)) {
          setZahlungsweg(k.zahlungswege[0].konto_nr);
        }
      })
      .catch(() => setZahlungswege([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jahr]);

  const laden = useCallback(() => {
    api
      .geschenke(jahr)
      .then(setUebersicht)
      .catch(() => setUebersicht(null));
  }, [jahr]);

  useEffect(() => {
    laden();
  }, [laden]);

  useEffect(() => {
    const unvollstaendig = !empfaenger.trim() || !betrag.trim() || !datum;
    // Das Leeren laeuft ebenfalls verzoegert — kein setState direkt im Effekt.
    const t = setTimeout(() => {
      if (unvollstaendig) {
        setVorschau(null);
        return;
      }
      api
        .geschenkVorschau({ datum, betrag, zahlungsweg, empfaenger })
        .then((v) => {
          setVorschau(v);
          setFehler("");
        })
        .catch((f) => {
          setVorschau(null);
          setFehler(f instanceof ApiFehler ? f.message : "Vorschau nicht möglich.");
        });
    }, unvollstaendig ? 0 : 400);
    return () => clearTimeout(t);
  }, [empfaenger, betrag, datum, zahlungsweg]);

  async function buchen(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setErgebnis(null);
    setLaedt(true);
    try {
      const r = await api.geschenkBuchen({
        datum,
        betrag,
        zahlungsweg,
        empfaenger,
        gegenstand: gegenstand || null,
      });
      setErgebnis(r);
      setBetrag("");
      setGegenstand("");
      setVorschau(null);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  const regel = uebersicht?.regel ?? vorschau?.regel ?? null;

  return (
    <div className="mx-auto w-full max-w-5xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Geschenke an Geschäftspartner</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Abziehbar nur bis zur Freigrenze je Empfänger und Jahr
            {uebersicht?.freigrenze ? ` — ${euro(uebersicht.freigrenze)} €` : ""}.
            Ein Cent darüber, und das ganze Geschenk zählt nicht mehr.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/bewirtung" className="underline underline-offset-4">Bewirtung</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      {regel && !regel.verifiziert && (
        <p className="mb-4 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-200">
          Freigrenze, Konten und Geltungszeitraum dieser Regel ({regel.paragraph}) sind
          noch nicht gegen den Gesetzestext und DATEV geprüft.
        </p>
      )}

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {ergebnis && (
        <div className="mb-4">
          <Meldung art={ergebnis.abziehbar ? "erfolg" : "hinweis"}>
            Gebucht: {euro(ergebnis.brutto)} € an {ergebnis.empfaenger} auf {ergebnis.konto}
            {ergebnis.abziehbar ? " — abziehbar." : " — nicht abziehbar."}{" "}
            Stand im Jahr: {euro(ergebnis.summe_neu)} € von {euro(ergebnis.freigrenze)} €.{" "}
            <Link href="/journal" className="underline underline-offset-2">Im Journal</Link>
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

      <div className="grid gap-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <form onSubmit={buchen} className="flex flex-col gap-4" noValidate>
          <Feld
            label="Empfänger (Pflicht — die Freigrenze zählt je Empfänger)"
            value={empfaenger}
            onChange={(e) => setEmpfaenger(e.target.value)}
            placeholder="Müller GmbH"
            required
          />
          <div className="grid grid-cols-2 gap-3">
            <Feld
              label="Betrag (brutto)"
              value={betrag}
              onChange={(e) => setBetrag(e.target.value)}
              inputMode="decimal"
              placeholder="47,60"
              className="zahlen"
              required
            />
            <Feld
              label="Datum"
              type="date"
              value={datum}
              onChange={(e) => setDatum(e.target.value)}
              required
            />
          </div>
          <Feld
            label="Was wurde geschenkt? (freiwillig)"
            value={gegenstand}
            onChange={(e) => setGegenstand(e.target.value)}
            placeholder="Weinpräsent zu Weihnachten"
          />
          <div className="flex flex-col gap-1.5">
            <label htmlFor="zahlungsweg" className="text-sm font-medium text-stone-800 dark:text-stone-200">
              Bezahlt über
            </label>
            <select
              id="zahlungsweg"
              value={zahlungsweg}
              onChange={(e) => setZahlungsweg(e.target.value)}
              className={eingabeStil}
            >
              {zahlungswege.length === 0 && <option value="1200">Bank (1200)</option>}
              {zahlungswege.map((z) => (
                <option key={z.schluessel} value={z.konto_nr}>
                  {z.bezeichnung}
                </option>
              ))}
            </select>
          </div>

          <div>
            <Knopf type="submit" laedt={laedt} disabled={!vorschau?.vorschau.ausgeglichen}>
              Buchen
            </Knopf>
          </div>
        </form>

        <div className="flex flex-col gap-4">
          {vorschau && (
            <section
              className={
                "rounded-lg border p-4 " +
                (vorschau.abziehbar
                  ? "border-stone-200 bg-white dark:border-stone-800 dark:bg-stone-900"
                  : "border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950")
              }
            >
              <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-600 dark:text-stone-400">
                {vorschau.abziehbar ? "Abziehbar" : "Nicht abziehbar"}
              </h2>
              <p className="mt-1 text-sm">
                Zählt mit <strong>{euro(vorschau.wert)} €</strong>
                {vorschau.vorsteuerabzug ? " (netto)" : " (brutto, kein Vorsteuerabzug)"}.
                Bisher an {vorschau.empfaenger}: {euro(vorschau.summe_bisher)} €, danach{" "}
                <strong>{euro(vorschau.summe_neu)} €</strong> von {euro(vorschau.freigrenze)} €.
              </p>
              <table className="zahlen mt-3 w-full text-sm">
                <tbody>
                  {vorschau.vorschau.positionen.map((p) => (
                    <tr key={p.position_nr} className="border-t border-stone-100 dark:border-stone-800">
                      <td className="py-1 pr-2 text-stone-500">{p.soll_haben}</td>
                      <td className="py-1 pr-2">{p.konto_nr}</td>
                      <td className="py-1 pr-2">{p.konto_bezeichnung}</td>
                      <td className="py-1 text-right">{euro(p.betrag)} €</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {vorschau.bisherige.length > 0 && (
                <div className="mt-3 text-xs text-stone-600 dark:text-stone-400">
                  <p className="font-medium">Bisher an diesen Empfänger im Jahr:</p>
                  <ul className="mt-1 list-disc pl-4">
                    {vorschau.bisherige.map((g) => (
                      <li key={g.id}>
                        {g.datum}: {euro(g.brutto)} € brutto
                        {g.gegenstand ? ` (${g.gegenstand})` : ""} —{" "}
                        {g.abziehbar ? "als abziehbar gebucht" : "nicht abziehbar"}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </section>
          )}

          {vorschau && vorschau.warnungen.length > 0 && (
            <Meldung art="hinweis">
              <ul className="list-disc space-y-1 pl-4">
                {vorschau.warnungen.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </Meldung>
          )}

          {vorschau ? (
            <Hinweistafel hint={vorschau.vorschau.zeilen[0].hint} />
          ) : (
            <Hinweistafel
              hint={null}
              leer="Trage Empfänger und Betrag ein — dann steht hier, ob das Geschenk abziehbar ist und warum."
            />
          )}
        </div>
      </div>

      <section className="mt-8">
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-600 dark:text-stone-400">
          Empfänger {jahr}
        </h2>
        {!uebersicht || uebersicht.empfaenger.length === 0 ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">Noch kein Geschenk gebucht.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-stone-500">
              <tr>
                <th className="py-1 pr-2">Empfänger</th>
                <th className="py-1 pr-2 text-right">Geschenke</th>
                <th className="py-1 pr-2 text-right">Summe (zählt)</th>
                <th className="py-1">Stand</th>
              </tr>
            </thead>
            <tbody>
              {uebersicht.empfaenger.map((e) => (
                <tr key={e.empfaenger} className="border-t border-stone-200 dark:border-stone-800">
                  <td className="py-1 pr-2">{e.empfaenger}</td>
                  <td className="zahlen py-1 pr-2 text-right">{e.anzahl}</td>
                  <td className="zahlen py-1 pr-2 text-right">{euro(e.summe_wert)} €</td>
                  <td className="py-1">
                    {e.korrektur_noetig ? (
                      <span className="rounded bg-red-100 px-2 py-0.5 text-xs text-red-900 dark:bg-red-950 dark:text-red-200">
                        Freigrenze überschritten — frühere Geschenke stornieren und neu buchen
                      </span>
                    ) : e.ueberschritten ? (
                      <span className="text-xs text-stone-600 dark:text-stone-400">nicht abziehbar</span>
                    ) : (
                      <span className="text-xs text-teal-800 dark:text-teal-400">abziehbar</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}

"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiFehler,
  api,
  type BankAnalyse,
  type BankUebersicht,
  type BankUmsatz,
  type Kategorien,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

// Privatkonten nach SKR03: 1890 Privateinlagen, 1800 Privatentnahmen allgemein.
// Fundstelle: backend/app/seed/skr03_konten.csv (DATEV Art.-Nr. 11174). Es sind
// Bestandskonten ohne Steuer: Privates geht weder in den Gewinn noch in die
// Umsatzsteuer ein.
const KONTO_PRIVATEINLAGE = "1890";
const KONTO_PRIVATENTNAHME = "1800";

/**
 * Bankumsätze einlesen und zuordnen.
 *
 * Der Punkt, an dem eine Betriebsprüfung wirklich hängt, ist die Kette
 * Beleg ↔ Buchung ↔ Zahlung. Bei der Einnahmen-Überschuss-Rechnung ist die
 * Zahlung sogar das wichtigste Glied: Nach § 11 EStG zählt der
 * Zahlungszeitpunkt, und der steht im Kontoauszug.
 *
 * Drei Entscheidungen, die diese Seite prägen:
 *
 * 1. **Kein hinterlegtes Bankformat.** Die Spaltenzuordnung wird aus den
 *    Überschriften der Datei vorgeschlagen und hier bestätigt. Sie
 *    entscheidet, ob ein Betrag Einnahme oder Ausgabe ist — ein Bankprofil,
 *    das zu 90 % stimmt, ordnet die zehnte Spalte still falsch zu.
 * 2. **Der Import bucht nicht.** Ein eingelesener Umsatz ist ein Vorschlag.
 *    Buchungen sind unveränderbar; ein automatisch erzeugter Fehler wäre nur
 *    noch per Storno zu beheben.
 * 3. **Keine geratene Kategorie.** Die Regel-Engine (B4) ist nicht gebaut.
 *    Wer eine Liste im Takt bestätigt, sieht den einen falschen Vorschlag
 *    nicht — deshalb lieber gar keinen.
 */

/** Deutsche Schreibweise — dieselbe wie auf Übersicht, BWA und EÜR.
 *  Ein Betrag, der auf einer Seite „-47.60“ heisst und auf der naechsten
 *  „-47,60“, laesst den Leser jedes Mal kurz nachrechnen. */
function euro(wert: string): string {
  const zahl = Number(wert);
  if (Number.isNaN(zahl)) return wert;
  return zahl.toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

const FELDNAMEN: Record<string, string> = {
  buchungstag: "Buchungstag",
  betrag: "Betrag",
  waehrung: "Währung",
  verwendungszweck: "Verwendungszweck",
  gegenpartei: "Empfänger oder Auftraggeber",
  vorzeichen: "Soll-/Haben-Kennzeichen",
};

export default function BankSeite() {
  const [uebersicht, setUebersicht] = useState<BankUebersicht | null>(null);
  const [stamm, setStamm] = useState<Kategorien | null>(null);

  const [datei, setDatei] = useState<File | null>(null);
  const [analyse, setAnalyse] = useState<BankAnalyse | null>(null);
  const [zuordnung, setZuordnung] = useState<Record<string, string | null>>({});
  const [sachkonto, setSachkonto] = useState("1200");
  const dateiFeld = useRef<HTMLInputElement>(null);

  const [fehler, setFehler] = useState("");
  const [nachtraeglich, setNachtraeglich] = useState<string[]>([]);
  // Die unlesbaren Zeilen des letzten Imports, je eine Meldung.
  // NICHT in `nachtraeglich`: dort stehen Buchungswarnungen. Beides in
  // einen Topf zu werfen hieße, dass ein Importfehler nach der nächsten
  // Buchung noch dasteht — oder umgekehrt verschwindet.
  const [importFehler, setImportFehler] = useState<string[]>([]);
  const [erfolg, setErfolg] = useState("");
  const [laedt, setLaedt] = useState(false);

  // Welcher Umsatz gerade zugeordnet wird, und womit.
  const [offenerUmsatz, setOffenerUmsatz] = useState<string | null>(null);
  const [kategorie, setKategorie] = useState("");
  const [steuersatz, setSteuersatz] = useState("9");
  const [grund, setGrund] = useState("");
  // Regel merken: aus einer bestaetigten Zuordnung wird ein Vorschlag fuer
  // kuenftige Umsaetze. Eine Regel bucht nie, sie fuellt die Maske nur vor.
  const [merken, setMerken] = useState(false);
  const [muster, setMuster] = useState("");

  const laden = useCallback(() => {
    api.bankUmsaetze().then(setUebersicht).catch(() => setUebersicht(null));
  }, []);

  useEffect(() => {
    laden();
  }, [laden]);

  useEffect(() => {
    api
      .kategorien(new Date().getFullYear())
      .then(setStamm)
      .catch(() => setStamm(null));
  }, []);

  async function dateiWaehlen(e: React.ChangeEvent<HTMLInputElement>) {
    const gewaehlt = e.target.files?.[0] ?? null;
    setDatei(gewaehlt);
    setAnalyse(null);
    setFehler("");
    setErfolg("");
    if (!gewaehlt) return;
    setLaedt(true);
    try {
      const a = await api.bankAnalyse(gewaehlt);
      setAnalyse(a);
      setZuordnung(a.zuordnung);
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Die Datei ließ sich nicht lesen.");
    } finally {
      setLaedt(false);
    }
  }

  async function importieren() {
    if (!datei) return;
    setFehler("");
    setImportFehler([]);
    setLaedt(true);
    try {
      const e = await api.bankImport(datei, zuordnung, sachkonto);
      setErfolg(
        `${e.neu} neue Umsätze übernommen` +
          (e.dubletten ? `, ${e.dubletten} bereits vorhanden` : "") +
          (e.fehler.length ? `, ${e.fehler.length} Zeilen nicht lesbar` : "") +
          ".",
      );
      // `e.fehler` ist eine Liste wie „Zeile 12: '31.02.2026' ist kein Datum".
      // Bis hierher wurde nur ihre LÄNGE gelesen und der Text verworfen — und
      // zwar endgültig: Eine Zeile, die nicht gelesen werden konnte, wird auch
      // nicht gespeichert, und die Importhistorie merkt sich nur die Anzahl.
      // „3 Zeilen nicht lesbar" ließ den Nutzer mit der Aufgabe zurück, die
      // CSV-Datei von Hand gegen die übernommenen Umsätze zu vergleichen.
      setImportFehler(e.fehler);
      setDatei(null);
      setAnalyse(null);
      if (dateiFeld.current) dateiFeld.current.value = "";
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Der Import ist fehlgeschlagen.");
    } finally {
      setLaedt(false);
    }
  }

  function oeffnen(u: BankUmsatz, schliessen: boolean) {
    if (schliessen) {
      setOffenerUmsatz(null);
      return;
    }
    setOffenerUmsatz(u.id);
    // Eine passende Regel fuellt die Maske vor — mehr nicht.
    const r = u.regel;
    setKategorie(r?.aktion === "KATEGORIE" ? (r.kategorie_schluessel ?? "") : "");
    setSteuersatz(r?.aktion === "KATEGORIE" && r.steuerschluessel ? r.steuerschluessel : "9");
    setGrund(r?.aktion === "ABLEGEN" ? (r.grund ?? "") : "");
    setMerken(false);
    setMuster(u.muster_vorschlag);
  }

  // Die Regel nach einer erfolgreichen Zuordnung merken. Scheitert das, ist
  // die Buchung trotzdem durch — also nur melden, nicht zurueckrollen.
  async function regelMerken(daten: Parameters<typeof api.bankRegelAnlegen>[0]) {
    try {
      const r = await api.bankRegelAnlegen(daten);
      return r.ersetzt ? " Regel aktualisiert." : " Regel gemerkt.";
    } catch (f) {
      return ` Die Regel ließ sich nicht merken: ${
        f instanceof ApiFehler ? f.message : "unerwarteter Fehler"
      }`;
    }
  }

  async function regelAus(id: string) {
    setFehler("");
    try {
      await api.bankRegelDeaktivieren(id);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    }
  }

  async function buchen(u: BankUmsatz) {
    const auswahl =
      u.richtung === "AUSGABE" ? (stamm?.ausgaben ?? []) : (stamm?.einnahmen ?? []);
    const gewaehlt = auswahl.find((k) => k.schluessel === kategorie) ?? auswahl[0];
    if (!gewaehlt) return;

    const schluessel =
      u.richtung === "EINNAHME"
        ? (gewaehlt.steuerschluessel_vorschlag ?? "0")
        : steuersatz;
    const seite = u.richtung === "AUSGABE" ? "S" : "H";
    const gegenseite = u.richtung === "AUSGABE" ? "H" : "S";

    setFehler("");
    setLaedt(true);
    try {
      const ergebnis = await api.buchen({
        zeilen: [
          {
            konto: gewaehlt.konto_nr,
            soll_haben: seite as "S" | "H",
            betrag: u.vorschlag.betrag,
            steuerschluessel: schluessel || null,
          },
          {
            konto: u.sachkonto_nr,
            soll_haben: gegenseite as "S" | "H",
            betrag: u.vorschlag.betrag,
            steuerschluessel: null,
          },
        ],
        datum: u.buchungstag,
        buchungstext: u.vorschlag.buchungstext,
        bank_umsatz_id: u.id,
      });
      const regelText =
        merken && muster.trim().length >= 3
          ? await regelMerken({
              muster,
              richtung: u.richtung,
              aktion: "KATEGORIE",
              kategorie_schluessel: gewaehlt.schluessel,
              steuerschluessel: u.richtung === "AUSGABE" ? steuersatz : null,
            })
          : "";
      setErfolg(`Gebucht: ${u.vorschlag.buchungstext}.${regelText}`);
      // Der Server prueft jede Buchung und liefert seine Hinweise mit —
      // Aktivierungspflicht, ungeprueftes Konto, auffaellige Betraege.
      // Diese Seite hat sie bisher weggeworfen: Von den vier
      // Buchungswegen waren zwei stumm, und ausgerechnet der
      // Bankimport bucht in Serie.
      setNachtraeglich(ergebnis.warnungen);
      setOffenerUmsatz(null);
      setKategorie("");
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  // Geld von privat aufs Geschaeftskonto (Einlage) oder vom Geschaeftskonto
  // fuer Privates (Entnahme). Zwei Zeilen, keine Steuer — ueber denselben Weg
  // wie jede andere Buchung, und auch hier erst nach dem Klick.
  async function privatBuchen(u: BankUmsatz) {
    const einlage = u.richtung === "EINNAHME";
    const privatKonto = einlage ? KONTO_PRIVATEINLAGE : KONTO_PRIVATENTNAHME;
    setFehler("");
    setLaedt(true);
    try {
      const ergebnis = await api.buchen({
        zeilen: [
          {
            konto: privatKonto,
            // Einlage: Privatkonto im Haben, Bank im Soll. Entnahme umgekehrt.
            soll_haben: (einlage ? "H" : "S") as "S" | "H",
            betrag: u.vorschlag.betrag,
            steuerschluessel: null,
          },
          {
            konto: u.sachkonto_nr,
            soll_haben: (einlage ? "S" : "H") as "S" | "H",
            betrag: u.vorschlag.betrag,
            steuerschluessel: null,
          },
        ],
        datum: u.buchungstag,
        buchungstext: `${einlage ? "Privateinlage" : "Privatentnahme"}${
          u.gegenpartei ? ` — ${u.gegenpartei}` : ""
        }`.slice(0, 200),
        bank_umsatz_id: u.id,
      });
      setErfolg(`${einlage ? "Privateinlage" : "Privatentnahme"} gebucht.`);
      setNachtraeglich(ergebnis.warnungen);
      setOffenerUmsatz(null);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  async function ignorieren(u: BankUmsatz) {
    setFehler("");
    setLaedt(true);
    try {
      await api.bankIgnorieren(u.id, grund);
      const regelText =
        merken && muster.trim().length >= 3
          ? await regelMerken({
              muster,
              richtung: u.richtung,
              aktion: "ABLEGEN",
              grund,
            })
          : "";
      setErfolg(`Umsatz abgelegt.${regelText}`);
      setOffenerUmsatz(null);
      setGrund("");
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  const eingabeStil =
    "rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100";

  return (
    <div className="mx-auto w-full max-w-5xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Bankumsätze</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Kontoauszug einlesen und zuordnen. Bei der EÜR zählt der
            Zahlungszeitpunkt (§ 11 EStG) — der steht hier.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/buchen" className="underline underline-offset-4">Buchen</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {erfolg && <div className="mb-4"><Meldung art="erfolg">{erfolg}</Meldung></div>}
      {nachtraeglich.map((w, i) => (
        <div key={i} className="mb-4">
          <Meldung art="hinweis">{w}</Meldung>
        </div>
      ))}
      {importFehler.length > 0 && (
        <div className="mb-4">
          <Meldung art="hinweis">
            <p className="mb-1 font-medium">
              Diese Zeilen konnten nicht gelesen und deshalb nicht übernommen
              werden. Sie fehlen im Bestand — bitte von Hand nachtragen.
            </p>
            <ul className="list-disc space-y-1 pl-4">
              {importFehler.map((f, i) => (
                <li key={i}>{f}</li>
              ))}
            </ul>
          </Meldung>
        </div>
      )}

      {/* ---------------- Einlesen ---------------- */}
      <section className="mb-6 rounded-lg border-2 border-dashed border-stone-300 bg-white p-5 dark:border-stone-700 dark:bg-stone-900">
        <label htmlFor="csv" className="mb-1 block font-medium">
          Kontoauszug einlesen (CSV)
        </label>
        <p className="mb-3 text-sm text-stone-600 dark:text-stone-400">
          Export aus dem Onlinebanking. Es ist kein Bankformat hinterlegt — die
          Spalten werden aus der Kopfzeile vorgeschlagen und von dir bestätigt.
        </p>
        <input
          id="csv"
          ref={dateiFeld}
          type="file"
          accept=".csv,text/csv,text/plain"
          onChange={dateiWaehlen}
          disabled={laedt}
          className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm file:mr-3 file:rounded file:border-0 file:bg-stone-100 file:px-3 file:py-1 file:text-sm dark:border-stone-700 dark:bg-stone-900 dark:file:bg-stone-800"
        />

        {analyse && (
          <div className="mt-5 flex flex-col gap-4">
            <p className="text-sm">
              <strong>{analyse.zeilen_gesamt} Zeilen</strong> gelesen · Kodierung{" "}
              {analyse.kodierung} · Trennzeichen „{analyse.trennzeichen}“
            </p>

            <div className="grid gap-3 sm:grid-cols-2">
              {Object.keys(FELDNAMEN).map((feld) => (
                <div key={feld} className="flex flex-col gap-1.5">
                  <label
                    htmlFor={`feld-${feld}`}
                    className="text-sm font-medium text-stone-800 dark:text-stone-200"
                  >
                    {FELDNAMEN[feld]}
                    {analyse.pflichtfelder.includes(feld) && " *"}
                  </label>
                  <select
                    id={`feld-${feld}`}
                    value={zuordnung[feld] ?? ""}
                    onChange={(e) =>
                      setZuordnung({ ...zuordnung, [feld]: e.target.value || null })
                    }
                    className={eingabeStil}
                  >
                    <option value="">— keine Spalte —</option>
                    {analyse.spalten.map((s) => (
                      <option key={s} value={s}>{s}</option>
                    ))}
                  </select>
                </div>
              ))}
            </div>

            <Feld
              label="Auf welches Konto gehören die Umsätze?"
              value={sachkonto}
              onChange={(e) => setSachkonto(e.target.value)}
              className="zahlen w-40"
              hinweis="1200 Bank, 1000 Kasse, oder ein zweites Bankkonto"
            />

            {analyse.beispiele.length > 0 && (
              <div>
                <p className="mb-2 text-sm font-medium">So werden die ersten Zeilen gelesen:</p>
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-stone-200 text-left text-xs uppercase text-stone-500 dark:border-stone-700">
                      <th scope="col" className="pb-2">Datum</th>
                      <th scope="col" className="pb-2">Zweck</th>
                      <th scope="col" className="pb-2">Gegenseite</th>
                      <th scope="col" className="pb-2 text-right">Betrag</th>
                    </tr>
                  </thead>
                  <tbody>
                    {analyse.beispiele.map((b, i) => (
                      <tr key={i} className="border-b border-stone-100 dark:border-stone-800">
                        <td className="zahlen py-1.5">{b.buchungstag}</td>
                        <td className="py-1.5">{b.verwendungszweck?.slice(0, 40)}</td>
                        <td className="py-1.5">{b.gegenpartei?.slice(0, 28)}</td>
                        <td
                          className={
                            "zahlen py-1.5 text-right " +
                            (b.betrag.startsWith("-") ? "" : "text-teal-800 dark:text-teal-400")
                          }
                        >
                          {euro(b.betrag)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {analyse.fehler.map((f, i) => (
              <Meldung key={i} art="hinweis">{f}</Meldung>
            ))}

            <Meldung art="hinweis">{analyse.hinweis}</Meldung>

            <div>
              <Knopf
                type="button"
                onClick={importieren}
                laedt={laedt}
                disabled={analyse.pflichtfelder.some((f) => !zuordnung[f])}
              >
                {analyse.zeilen_gesamt} Zeilen übernehmen
              </Knopf>
            </div>
          </div>
        )}
      </section>

      {/* ---------------- Offene Umsätze ---------------- */}
      <section>
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">
            Offen
          </h2>
          {uebersicht && (
            <p className="text-sm text-stone-600 dark:text-stone-400">
              {uebersicht.stand.offen} offen · {uebersicht.stand.gebucht} gebucht ·{" "}
              {uebersicht.stand.ignoriert} abgelegt
            </p>
          )}
        </div>

        {!uebersicht || uebersicht.offene.length === 0 ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">
            Keine offenen Umsätze.
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {uebersicht.offene.map((u) => {
              const auswahl =
                u.richtung === "AUSGABE"
                  ? (stamm?.ausgaben ?? [])
                  : (stamm?.einnahmen ?? []);
              const offen = offenerUmsatz === u.id;
              return (
                <li
                  key={u.id}
                  className="rounded-lg border border-stone-200 bg-white p-3 dark:border-stone-800 dark:bg-stone-900"
                >
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <div className="min-w-0">
                      <span className="zahlen text-sm text-stone-500">{u.buchungstag}</span>{" "}
                      <span className="font-medium">{u.gegenpartei ?? "ohne Angabe"}</span>
                      <p className="truncate text-sm text-stone-600 dark:text-stone-400">
                        {u.verwendungszweck ?? ""}
                      </p>
                      {u.regel && (
                        <p className="mt-1 inline-block rounded-sm border border-teal-700/40 px-2 py-0.5 text-xs text-teal-800 dark:text-teal-400">
                          {u.regel.aktion === "KATEGORIE"
                            ? `Vorschlag nach Regel: ${u.regel.kategorie_bezeichnung ?? u.regel.kategorie_schluessel}`
                            : `Vorschlag nach Regel: ablegen (${u.regel.grund})`}
                        </p>
                      )}
                    </div>
                    <div className="flex items-center gap-3">
                      <span
                        className={
                          "zahlen font-medium " +
                          (u.richtung === "AUSGABE"
                            ? "text-stone-900 dark:text-stone-100"
                            : "text-teal-800 dark:text-teal-400")
                        }
                      >
                        {euro(u.betrag)} €
                      </span>
                      <button
                        type="button"
                        onClick={() => oeffnen(u, offen)}
                        className="rounded-md border border-stone-300 px-3 py-1 text-sm hover:bg-stone-100 dark:border-stone-700 dark:hover:bg-stone-800"
                      >
                        {offen ? "Schließen" : "Zuordnen"}
                      </button>
                    </div>
                  </div>

                  {offen && (
                    <div className="mt-3 flex flex-col gap-3 border-t border-stone-200 pt-3 dark:border-stone-700">
                      <div className="grid gap-3 sm:grid-cols-[1fr_10rem_auto]">
                        <div className="flex flex-col gap-1.5">
                          <label
                            htmlFor={`kat-${u.id}`}
                            className="text-sm font-medium text-stone-800 dark:text-stone-200"
                          >
                            {u.richtung === "AUSGABE" ? "Was war das?" : "Wofür kam das Geld?"}
                          </label>
                          <select
                            id={`kat-${u.id}`}
                            value={kategorie || (auswahl[0]?.schluessel ?? "")}
                            onChange={(e) => setKategorie(e.target.value)}
                            className={eingabeStil}
                          >
                            {auswahl.map((k) => (
                              <option key={k.schluessel} value={k.schluessel}>
                                {k.bezeichnung}
                              </option>
                            ))}
                          </select>
                        </div>
                        {u.richtung === "AUSGABE" && (
                          <div className="flex flex-col gap-1.5">
                            <label
                              htmlFor={`ust-${u.id}`}
                              className="text-sm font-medium text-stone-800 dark:text-stone-200"
                            >
                              Umsatzsteuer
                            </label>
                            <select
                              id={`ust-${u.id}`}
                              value={steuersatz}
                              onChange={(e) => setSteuersatz(e.target.value)}
                              className={eingabeStil}
                            >
                              <option value="9">19 %</option>
                              <option value="8">7 %</option>
                              <option value="0">keine</option>
                            </select>
                          </div>
                        )}
                        <div className="flex items-end">
                          <Knopf type="button" onClick={() => buchen(u)} laedt={laedt}>
                            Buchen
                          </Knopf>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-3 border-t border-stone-200 pt-3 dark:border-stone-700">
                        <button
                          type="button"
                          onClick={() => privatBuchen(u)}
                          disabled={laedt}
                          className="rounded-md border border-teal-700 px-4 py-2 text-sm text-teal-800 hover:bg-teal-50 disabled:cursor-not-allowed disabled:opacity-50 dark:text-teal-400 dark:hover:bg-stone-800"
                        >
                          {u.richtung === "EINNAHME"
                            ? "Als Privateinlage buchen"
                            : "Als Privatentnahme buchen"}
                        </button>
                        <p className="text-xs text-stone-600 dark:text-stone-400">
                          {u.richtung === "EINNAHME"
                            ? `Geld von dir privat aufs Geschäftskonto: Bank an ${KONTO_PRIVATEINLAGE} Privateinlagen. Kein Umsatz, kein Gewinn.`
                            : `Privates vom Geschäftskonto bezahlt: ${KONTO_PRIVATENTNAHME} Privatentnahmen an Bank. Zählt nicht als Betriebsausgabe.`}
                        </p>
                      </div>

                      <div className="grid gap-3 sm:grid-cols-[1fr_auto]">
                        <Feld
                          label="Oder ablegen, ohne zu buchen"
                          value={grund}
                          onChange={(e) => setGrund(e.target.value)}
                          maxLength={500}
                          hinweis="Grund — zum Beispiel: privat, oder Umbuchung zwischen eigenen Konten"
                        />
                        <div className="flex items-end">
                          <button
                            type="button"
                            onClick={() => ignorieren(u)}
                            disabled={grund.trim().length < 3 || laedt}
                            className="rounded-md border border-stone-300 px-4 py-2 text-sm hover:bg-stone-100 disabled:cursor-not-allowed disabled:opacity-50 dark:border-stone-700 dark:hover:bg-stone-800"
                          >
                            Ablegen
                          </button>
                        </div>
                      </div>
                      <div className="flex flex-col gap-2 border-t border-stone-200 pt-3 dark:border-stone-700">
                        <label className="flex items-center gap-2 text-sm">
                          <input
                            type="checkbox"
                            checked={merken}
                            onChange={(e) => setMerken(e.target.checked)}
                          />
                          Für künftige Umsätze merken (nur als Vorschlag, gebucht wird weiter erst nach deinem Klick)
                        </label>
                        {merken && (
                          <Feld
                            label="Gilt, wenn die Gegenpartei dies enthält"
                            value={muster}
                            onChange={(e) => setMuster(e.target.value)}
                            maxLength={200}
                            hinweis={`Richtung: ${u.richtung === "AUSGABE" ? "Ausgabe" : "Einnahme"}. Eine Rückerstattung trifft diese Regel nicht.`}
                          />
                        )}
                      </div>
                      <p className="text-xs text-stone-600 dark:text-stone-400">
                        Gebucht wird auf {u.sachkonto_nr}{" "}
                        {u.sachkonto_bezeichnung} zum {u.buchungstag}.{" "}
                        {u.regel
                          ? `Der Vorschlag kommt aus deiner Regel „${u.regel.muster}“; er ist nicht geprüft, bis du buchst.`
                          : "Für diese Gegenpartei gibt es noch keine Regel."}
                      </p>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* ---------------- Gemerkte Regeln ---------------- */}
      {uebersicht && uebersicht.regeln.length > 0 && (
        <section className="mt-8">
          <h2 className="text-xs font-semibold uppercase tracking-widest text-stone-500">
            Gemerkte Regeln
          </h2>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Eine Regel schlägt nur vor und bucht nie. Abschalten löscht nichts;
            die Regel bleibt als Nachweis gespeichert.
          </p>
          <ul className="mt-3 flex flex-col gap-2">
            {uebersicht.regeln.map((r) => (
              <li
                key={r.id}
                className="flex flex-wrap items-baseline justify-between gap-2 rounded-lg border border-stone-200 bg-white p-3 text-sm dark:border-stone-800 dark:bg-stone-900"
              >
                <span>
                  <span className="zahlen">{r.muster}</span>{" "}
                  <span className="text-stone-500">
                    ({r.richtung === "AUSGABE" ? "Ausgabe" : "Einnahme"})
                  </span>{" "}
                  →{" "}
                  {r.aktion === "KATEGORIE"
                    ? (r.kategorie_bezeichnung ?? r.kategorie_schluessel)
                    : `ablegen: ${r.grund}`}
                </span>
                <button
                  type="button"
                  onClick={() => regelAus(r.id)}
                  className="rounded-md border border-stone-300 px-3 py-1 text-xs hover:bg-stone-100 dark:border-stone-700 dark:hover:bg-stone-800"
                >
                  Abschalten
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* ---------------- Was schon eingelesen wurde ---------------- */}
      {uebersicht && uebersicht.importe.length > 0 && (
        <section className="mt-8">
          <h2 className="text-xs font-semibold uppercase tracking-widest text-stone-500">
            Eingelesene Dateien
          </h2>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Mit welcher Spaltenzuordnung eine Datei gelesen wurde, gehört in
            die Verfahrensdokumentation, die die GoBD verlangen. Es ist auch die
            Antwort auf die Frage, ob der August schon drin ist.
          </p>
          <ul className="mt-3 flex flex-col gap-2">
            {uebersicht.importe.map((i) => (
              <li
                key={i.id}
                className="rounded-lg border border-stone-200 bg-white p-3 text-sm dark:border-stone-800 dark:bg-stone-900"
              >
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <span className="font-medium">{i.dateiname}</span>
                  <span className="zahlen text-xs text-stone-500">
                    {i.importiert_am.slice(0, 16).replace("T", " ")}
                  </span>
                </div>
                <p className="mt-1 text-xs text-stone-600 dark:text-stone-400">
                  Konto {i.sachkonto_nr} · {i.gelesen} Zeilen gelesen,{" "}
                  {i.neu} übernommen
                  {i.dubletten > 0 && `, ${i.dubletten} bereits vorhanden`}
                  {i.fehler > 0 && `, ${i.fehler} nicht lesbar`}
                </p>
                <p className="mt-1 text-xs text-stone-500">
                  {Object.entries(i.spaltenzuordnung)
                    .filter(([, spalte]) => spalte)
                    .map(([feld, spalte]) => `${FELDNAMEN[feld] ?? feld}: ${spalte}`)
                    .join(" · ")}
                </p>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

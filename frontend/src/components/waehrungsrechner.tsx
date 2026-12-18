"use client";

import { useEffect, useRef, useState } from "react";

import { api, type Umrechnung } from "@/lib/api";

/**
 * Fremdwährung → Euro, direkt am Betragsfeld (WAEHRUNG-02).
 *
 * Zwei Teile, weil sie an verschiedenen Stellen der Maske stehen: der kleine
 * Knopf neben der Beschriftung „Betrag" und das Feld, das darunter aufgeht.
 * Den offenen Zustand hält die Maske (`useState`), damit beide zusammenpassen.
 *
 * Zwei Kurse nebeneinander, weil das Gesetz zwei kennt (WAEHRUNG-01): Für
 * Umsatzsteuer und Vorsteuer gilt der Monatskurs, den das BMF bekanntgibt
 * (§ 16 Abs. 6 UStG); den Tageskurs nur, wenn das Finanzamt es gestattet.
 * Der EZB-Referenzkurs ist dieser Tageskurs. Gerechnet wird auf dem Server,
 * in Dezimalzahlen — der Browser zeigt nur an.
 */
const deZahl = (wert: string) => wert.replace(".", ",");
const deDatum = (iso: string) => iso.split("-").reverse().join(".");
const MONATE = [
  "Januar", "Februar", "März", "April", "Mai", "Juni",
  "Juli", "August", "September", "Oktober", "November", "Dezember",
];

/** Die drei, mit denen Selbständige hier am häufigsten zu tun haben. */
export const SCHNELLWAHL = [
  { code: "USD", zeichen: "$", name: "US-Dollar" },
  { code: "GBP", zeichen: "£", name: "Pfund" },
  { code: "CHF", zeichen: "Fr.", name: "Franken" },
] as const;

/** Ein auf dem Beleg gelesener Betrag in fremder Währung. */
export type FremdVorgabe = { betrag: string; waehrung: string };

/**
 * Der kleine Knopf neben der Beschriftung des Betragsfelds. Leicht
 * ausgegraut, bis er gebraucht wird; hervorgehoben, wenn der Beleg selbst
 * eine fremde Währung nennt.
 */
export function FremdwaehrungKnopf({
  offen,
  onClick,
  hervorheben = false,
  steuert,
}: {
  offen: boolean;
  onClick: () => void;
  /** Der Beleg nennt eine fremde Währung. */
  hervorheben?: boolean;
  /** id des Felds, das der Knopf auf- und zuklappt. */
  steuert: string;
}) {
  const farbe = offen || hervorheben
    ? "border-teal-700 bg-teal-50 text-teal-900 dark:border-teal-400 dark:bg-teal-950 dark:text-teal-200"
    : "border-stone-300 text-stone-500 hover:border-stone-500 hover:text-stone-800 dark:border-stone-600 dark:text-stone-400 dark:hover:text-stone-200";
  return (
    <button
      type="button"
      onClick={onClick}
      aria-expanded={offen}
      aria-controls={steuert}
      aria-label="Betrag in Fremdwährung eingeben und in Euro umrechnen"
      title="Betrag in Dollar, Pfund, Franken oder einer anderen Währung? Hier eingeben, umgerechnet wird in Euro."
      className={`zahlen rounded border px-1.5 py-0 text-xs leading-5 ${farbe}`}
    >
      $ £ Fr.
    </button>
  );
}

/**
 * Das Feld unter dem Betrag: Fremdbetrag, Währung, Tag — und das Ergebnis
 * zu beiden amtlichen Kursen. „Übernehmen" setzt den Euro-Betrag ins
 * Betragsfeld und gibt eine Notiz für den Buchungstext mit.
 */
export function FremdwaehrungFeld({
  id,
  datum,
  vorgabe,
  onUebernehmen,
  onSchliessen,
}: {
  id: string;
  /** Datum der Buchung bzw. des Belegs; gilt, bis hier ein eigenes eingetragen wird. */
  datum: string;
  /** Vom Beleg gelesen: wird vorgetragen. */
  vorgabe?: FremdVorgabe | null;
  /** Euro-Betrag (deutsche Schreibweise) und Notiz für den Buchungstext. */
  onUebernehmen: (euro: string, notiz: string) => void;
  onSchliessen: () => void;
}) {
  const [waehrung, setWaehrung] = useState(vorgabe?.waehrung ?? "USD");
  const [betrag, setBetrag] = useState(vorgabe ? deZahl(vorgabe.betrag) : "");
  const [eigenesDatum, setEigenesDatum] = useState<string | null>(null);
  const [liste, setListe] = useState<string[]>([]);
  // Antwort und Fehler gelten nur für die Eingabe, zu der sie geholt wurden.
  const [antwort, setAntwort] = useState<{ fuer: string; wert: Umrechnung | null; fehler: string } | null>(null);
  const betragFeld = useRef<HTMLInputElement>(null);
  const tag = eigenesDatum ?? datum;
  const code = waehrung.trim().toUpperCase();
  const istSchnellwahl = SCHNELLWAHL.some((s) => s.code === code);
  const roh = betrag.trim();
  const vollstaendig = Boolean(roh) && code.length === 3 && Boolean(tag);
  const schluessel = vollstaendig ? `${code}|${tag}|${roh}` : "";
  const passend = antwort && antwort.fuer === schluessel ? antwort : null;
  const ergebnis = passend?.wert ?? null;
  const fehler = passend?.fehler ?? "";
  const laedt = vollstaendig && !passend;

  useEffect(() => {
    betragFeld.current?.focus();
    api.waehrungen().then(setListe).catch(() => setListe([]));
  }, []);

  // Rechnet von selbst, sobald Betrag, Währung und Tag da sind — kurz nach
  // der letzten Eingabe, damit nicht jeder Tastendruck den Server fragt.
  useEffect(() => {
    if (!schluessel) return;
    const [w, t, b] = schluessel.split("|");
    let abgebrochen = false;
    const zeitgeber = setTimeout(() => {
      api
        .waehrungUmrechnen(w, t, b)
        .then((e) => {
          if (!abgebrochen) setAntwort({ fuer: schluessel, wert: e, fehler: "" });
        })
        .catch((err) => {
          if (!abgebrochen)
            setAntwort({
              fuer: schluessel,
              wert: null,
              fehler: err instanceof Error ? err.message : "Die Umrechnung ist fehlgeschlagen.",
            });
        });
    }, 350);
    return () => {
      abgebrochen = true;
      clearTimeout(zeitgeber);
    };
  }, [schluessel]);

  const fremd = ergebnis?.betrag
    ? `${Number(ergebnis.betrag).toLocaleString("de-DE", { minimumFractionDigits: 2 })} ${ergebnis.waehrung}`
    : "";

  const zeile = (
    titel: string,
    unterzeile: string,
    k: { kurs: string; euro: string | null; fundstelle: string } | null,
    meldung: string | null,
    notiz: string,
    haupt: boolean,
  ) => (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-stone-200 pt-2 dark:border-stone-700">
      <div className="min-w-0 flex-1">
        <p className="font-medium text-stone-800 dark:text-stone-200">{titel}</p>
        <p className="text-xs text-stone-600 dark:text-stone-400">{unterzeile}</p>
        {k ? (
          <p className="text-xs text-stone-500 dark:text-stone-400" title={k.fundstelle}>
            1 € = {deZahl(k.kurs)} {ergebnis?.waehrung} · {k.fundstelle}
          </p>
        ) : (
          <p className="text-xs text-amber-800 dark:text-amber-400">{meldung}</p>
        )}
      </div>
      {k?.euro && (
        <>
          <span className="zahlen text-base font-semibold">{deZahl(k.euro)} €</span>
          <button
            type="button"
            onClick={() => onUebernehmen(deZahl(k.euro!), notiz)}
            className={
              haupt
                ? "rounded-md bg-teal-700 px-3 py-1.5 text-sm text-white hover:bg-teal-800"
                : "rounded-md border border-teal-700 px-3 py-1.5 text-sm text-teal-800 hover:bg-teal-50 dark:border-teal-500 dark:text-teal-300 dark:hover:bg-teal-950"
            }
          >
            Übernehmen
          </button>
        </>
      )}
    </div>
  );

  return (
    // Kein <form>: Das Feld steht in einer Buchungsmaske, und die ist selbst
    // eines. Enter rechnet hier nicht ab, Escape klappt zu.
    <div
      id={id}
      role="group"
      aria-label="Betrag in Fremdwährung"
      onKeyDown={(e) => {
        if (e.key === "Enter") e.preventDefault();
        if (e.key === "Escape") {
          e.preventDefault();
          onSchliessen();
        }
      }}
      className="flex flex-col gap-3 rounded-md border border-teal-200 bg-teal-50/40 p-3 text-sm dark:border-teal-900 dark:bg-stone-950"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="font-medium text-stone-800 dark:text-stone-200">
          Betrag in Fremdwährung — wird in Euro umgerechnet
        </p>
        <button
          type="button"
          onClick={onSchliessen}
          aria-label="Fremdwährung schließen"
          className="rounded px-1.5 text-stone-500 hover:bg-stone-200 hover:text-stone-800 dark:hover:bg-stone-800 dark:hover:text-stone-200"
        >
          ×
        </button>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-xs font-medium text-stone-700 dark:text-stone-300">Betrag</span>
          <input
            ref={betragFeld}
            value={betrag}
            onChange={(e) => setBetrag(e.target.value)}
            inputMode="decimal"
            placeholder="0,00"
            className="zahlen w-32 rounded-md border border-stone-300 bg-white px-2 py-1.5 text-right dark:border-stone-700 dark:bg-stone-900"
          />
        </label>

        <div className="flex flex-col gap-1">
          <span className="text-xs font-medium text-stone-700 dark:text-stone-300">Währung</span>
          <div className="flex flex-wrap items-center gap-1.5">
            {SCHNELLWAHL.map((s) => (
              <button
                key={s.code}
                type="button"
                onClick={() => setWaehrung(s.code)}
                aria-pressed={code === s.code}
                title={s.name}
                className={`zahlen rounded-md border px-2 py-1.5 ${
                  code === s.code
                    ? "border-teal-700 bg-teal-700 text-white"
                    : "border-stone-300 bg-white text-stone-800 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
                }`}
              >
                {s.zeichen} {s.code}
              </button>
            ))}
            <input
              value={istSchnellwahl ? "" : waehrung}
              onChange={(e) => setWaehrung(e.target.value.toUpperCase())}
              list={`${id}-liste`}
              maxLength={3}
              placeholder="andere"
              aria-label="Andere Währung, dreistelliger Code"
              className={`zahlen w-20 rounded-md border bg-white px-2 py-1.5 uppercase dark:bg-stone-900 ${
                !istSchnellwahl && code ? "border-teal-700" : "border-stone-300 dark:border-stone-700"
              }`}
            />
            <datalist id={`${id}-liste`}>
              {liste.map((w) => (
                <option key={w} value={w} />
              ))}
            </datalist>
          </div>
        </div>

        <label className="flex flex-col gap-1">
          <span className="text-xs font-medium text-stone-700 dark:text-stone-300">
            Tag der Rechnung oder Zahlung
          </span>
          <input
            type="date"
            value={tag}
            onChange={(e) => setEigenesDatum(e.target.value)}
            className="rounded-md border border-stone-300 bg-white px-2 py-1.5 dark:border-stone-700 dark:bg-stone-900"
          />
        </label>
      </div>

      {laedt && <p className="text-xs text-stone-600 dark:text-stone-400">Rechnet …</p>}
      {fehler && <p className="text-sm text-red-700 dark:text-red-400">{fehler}</p>}

      {ergebnis && (
        <div className="flex flex-col gap-2">
          {zeile(
            "Umsatzsteuer-Umrechnungskurs des BMF",
            `Monatskurs ${MONATE[Number(ergebnis.tag.slice(5, 7)) - 1]} ${ergebnis.tag.slice(0, 4)} — gilt für Umsatzsteuer und Vorsteuer (§ 16 Abs. 6 UStG).`,
            ergebnis.bmf,
            ergebnis.bmf_meldung,
            ergebnis.bmf
              ? `${fremd} zu ${deZahl(ergebnis.bmf.kurs)} (USt-Kurs ${ergebnis.bmf.monat.slice(5)}/${ergebnis.bmf.monat.slice(0, 4)})`
              : "",
            true,
          )}
          {zeile(
            "EZB-Referenzkurs",
            ergebnis.ezb && ergebnis.ezb.tag !== ergebnis.tag
              ? `Tageskurs vom ${deDatum(ergebnis.ezb.tag)} — am ${deDatum(ergebnis.tag)} wurde keiner festgestellt.`
              : "Tageskurs. Für die Umsatzsteuer nur, wenn das Finanzamt es gestattet.",
            ergebnis.ezb,
            ergebnis.ezb_meldung,
            ergebnis.ezb
              ? `${fremd} zu ${deZahl(ergebnis.ezb.kurs)} (EZB ${deDatum(ergebnis.ezb.tag)})`
              : "",
            !ergebnis.bmf,
          )}
        </div>
      )}

      <p className="text-xs text-stone-600 dark:text-stone-400">
        Bezahlt von einem Euro-Konto, steht der abgebuchte Euro-Betrag auf dem Kontoauszug.
        Banken und Zahlungsdienste wie Wise rechnen mit eigenem Kurs und eigenen Gebühren —
        hier stehen die amtlichen Kurse, nicht dieser Betrag. Fremdbetrag und Kurs kommen in
        den Buchungstext.
      </p>
    </div>
  );
}

/** Hängt die Notiz an den Buchungstext, ohne sie zu verdoppeln. */
export function notizAnhaengen(alt: string, notiz: string, laenge: number): string {
  if (!notiz || alt.includes(notiz)) return alt;
  // Eine ältere Umrechnung im Text wird ersetzt, nicht gestapelt.
  const ohneAlte = alt.replace(/\s*·\s*[\d.,]+ [A-Z]{3} zu [\d,]+ \((?:USt-Kurs|EZB) [^)]*\)/g, "").trim();
  return (ohneAlte ? `${ohneAlte} · ${notiz}` : notiz).slice(0, laenge);
}

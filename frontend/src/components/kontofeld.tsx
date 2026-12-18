"use client";

import { Fragment, useEffect, useId, useMemo, useRef, useState } from "react";

import { api, type Konto } from "@/lib/api";

/**
 * Kontoeingabe mit Suche.
 *
 * Der SKR03 hat über 1500 Konten. Niemand tippt die aus dem Kopf — und wer es
 * versucht, verwechselt 1571 mit 1576, also die Vorsteuer zu 7 % mit der zu
 * 19 %. Genau diese Verwechslung war einer der schwersten Befunde im
 * Spec-Review.
 *
 * Deshalb: Man tippt Nummer ODER Bezeichnung, und die Liste zeigt beides.
 * Bestätigt wird bewusst per Auswahl, nicht durch bloßes Tippen.
 *
 * Die Liste zeigt den ganzen Kontenrahmen, nach Kontenklassen gegliedert und
 * filterbar. Vorher kamen höchstens 40 Treffer der Suche — wer nichts tippte,
 * sah nur die Konten ab 0005 und nie die Aufwandskonten der Klasse 4.
 */

/** Kontenklassen des SKR03, benannt wie im DATEV-Kontenrahmen. */
const KLASSEN: [string, string][] = [
  ["0", "Anlage- und Kapitalkonten"],
  ["1", "Finanz- und Privatkonten"],
  ["2", "Abgrenzungskonten"],
  ["3", "Wareneingangs- und Bestandskonten"],
  ["4", "Betriebliche Aufwendungen"],
  ["7", "Bestände an Erzeugnissen"],
  ["8", "Erlöskonten"],
  ["9", "Vortrags-, Kapital- und statistische Konten"],
];
const KLASSENNAME = new Map(KLASSEN);

// Einmal je Seitenaufruf laden; alle Kontofelder der Maske teilen sich die Liste.
let kontenrahmen: Promise<Konto[]> | null = null;
function ladeKontenrahmen(): Promise<Konto[]> {
  if (!kontenrahmen) {
    kontenrahmen = api.kontenAlle().catch((e) => {
      kontenrahmen = null;
      throw e;
    });
  }
  return kontenrahmen;
}

export function KontoFeld({
  label,
  wert,
  onChange,
  bezeichnung,
  labelVersteckt = false,
  bezeichnungVoll = false,
  onFocusZeile,
}: {
  label: string;
  wert: string;
  onChange: (nummer: string) => void;
  bezeichnung?: string;
  /**
   * In einer Zeilentabelle steht die Spaltenueberschrift schon darueber; ein
   * sichtbares Label je Zeile waere Wiederholung. Das <label> bleibt trotzdem
   * im Markup — ohne waere das Feld fuer Screenreader namenlos.
   */
  labelVersteckt?: boolean;
  /**
   * Die Bezeichnung unter dem Feld ganz lesen, in normaler Schriftgröße und
   * umbrochen — für Listen, in denen man am Namen erkennt, ob das Konto
   * stimmt, statt eine abgeschnittene Zeile zu erraten.
   */
  bezeichnungVoll?: boolean;
  onFocusZeile?: () => void;
}) {
  const id = useId();
  const listenId = `${id}-liste`;
  const [suche, setSuche] = useState("");
  // Erst wenn getippt wurde, filtert der Text. Beim Öffnen steht die
  // Kontonummer im Feld, die Liste zeigt dann deren ganze Klasse.
  const [getippt, setGetippt] = useState(false);
  const [klasse, setKlasse] = useState("");
  const [alleKonten, setAlleKonten] = useState<Konto[] | null>(null);
  const [ladefehler, setLadefehler] = useState(false);
  const [offen, setOffen] = useState(false);
  const huelle = useRef<HTMLDivElement>(null);
  const liste = useRef<HTMLUListElement>(null);

  // Klick außerhalb schließt die Liste
  useEffect(() => {
    function beiKlick(e: MouseEvent) {
      if (huelle.current && !huelle.current.contains(e.target as Node)) {
        setOffen(false);
      }
    }
    document.addEventListener("mousedown", beiKlick);
    return () => document.removeEventListener("mousedown", beiKlick);
  }, []);

  const treffer = useMemo(() => {
    if (!alleKonten) return [];
    const begriff = getippt ? suche.trim().toLowerCase() : "";
    return alleKonten.filter(
      (k) =>
        (!klasse || k.klasse === klasse) &&
        (!begriff ||
          k.nummer.startsWith(begriff) ||
          k.bezeichnung.toLowerCase().includes(begriff)),
    );
  }, [alleKonten, getippt, suche, klasse]);

  // Das gewählte Konto in der Liste sichtbar machen, ohne die Seite zu rollen.
  useEffect(() => {
    if (!offen || getippt || !liste.current) return;
    const gewaehlt = liste.current.querySelector<HTMLElement>('[aria-selected="true"]');
    if (gewaehlt) liste.current.scrollTop = Math.max(0, gewaehlt.offsetTop - 48);
  }, [offen, getippt, treffer]);

  function oeffnen() {
    setSuche(wert);
    setGetippt(false);
    setKlasse(/^\d/.test(wert) ? wert[0] : "");
    setOffen(true);
    onFocusZeile?.();
    ladeKontenrahmen()
      .then((k) => {
        setAlleKonten(k);
        setLadefehler(false);
      })
      .catch(() => setLadefehler(true));
  }

  const chipKlasse = (aktiv: boolean) =>
    `shrink-0 rounded-full border px-2.5 py-0.5 text-xs ${
      aktiv
        ? "border-teal-700 bg-teal-700 text-white dark:border-teal-500 dark:bg-teal-600"
        : "border-stone-300 text-stone-700 hover:bg-stone-100 dark:border-stone-600 dark:text-stone-300 dark:hover:bg-stone-800"
    }`;

  return (
    <div className="relative flex flex-col gap-1.5" ref={huelle}>
      <label
        htmlFor={id}
        className={
          labelVersteckt
            ? "sr-only"
            : "text-sm font-medium text-stone-800 dark:text-stone-200"
        }
      >
        {label}
      </label>
      <input
        id={id}
        value={offen ? suche : wert}
        onChange={(e) => {
          setSuche(e.target.value);
          // Gesucht wird im ganzen Kontenrahmen, nicht nur in der Klasse.
          setGetippt(true);
          setKlasse("");
          // Reine Ziffern gelten direkt als Kontonummer
          if (/^\d{4,10}$/.test(e.target.value.trim())) {
            onChange(e.target.value.trim());
          }
        }}
        onFocus={oeffnen}
        role="combobox"
        aria-expanded={offen}
        aria-controls={listenId}
        aria-autocomplete="list"
        autoComplete="off"
        placeholder="Nummer oder Bezeichnung"
        className="zahlen rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm placeholder:text-stone-600 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100 dark:placeholder:text-stone-400"
      />
      {!offen && bezeichnung && (
        <p
          className={
            bezeichnungVoll
              ? "break-words text-sm text-stone-700 dark:text-stone-300"
              : "truncate text-xs text-stone-600 dark:text-stone-400"
          }
          title={bezeichnung}
        >
          {bezeichnung}
        </p>
      )}

      {offen && (
        // Breiter als das Feld: Die Liste ist dazu da, das Konto am Namen zu
        // erkennen, und SKR03-Bezeichnungen sind lang („Reisekosten
        // Arbeitnehmer Fahrtkosten"). In der Breite des Eingabefelds stünde
        // bei zehn Konten zehnmal derselbe Wortanfang.
        <div className="absolute left-0 top-full z-20 mt-1 w-[38rem] min-w-full max-w-[calc(100vw-2rem)] rounded-md border border-stone-300 bg-white shadow-lg dark:border-stone-600 dark:bg-stone-900">
          <div
            className="flex flex-wrap gap-1.5 border-b border-stone-200 px-3 py-2 dark:border-stone-700"
            role="group"
            aria-label="Nach Kontenklasse filtern"
          >
            {/* onMouseDown verhindert, dass das Eingabefeld den Fokus verliert:
                Nach dem Klick auf eine Klasse soll man weitertippen können. */}
            <button
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => setKlasse("")}
              aria-pressed={klasse === ""}
              className={chipKlasse(klasse === "")}
            >
              Alle
            </button>
            {KLASSEN.map(([nr, name]) => (
              <button
                key={nr}
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => setKlasse(nr)}
                aria-pressed={klasse === nr}
                title={name}
                className={chipKlasse(klasse === nr)}
              >
                {nr} · {name}
              </button>
            ))}
          </div>
          <p className="px-3 pt-1.5 text-xs text-stone-600 dark:text-stone-400">
            {ladefehler
              ? "Die Kontenliste ließ sich nicht laden."
              : !alleKonten
                ? "Kontenliste wird geladen …"
                : `${treffer.length} ${treffer.length === 1 ? "Konto" : "Konten"}${
                    klasse ? ` in Klasse ${klasse}` : ""
                  }${getippt && suche.trim() ? ` mit „${suche.trim()}“` : ""}`}
          </p>
          <ul
            id={listenId}
            ref={liste}
            role="listbox"
            aria-label={`Vorschläge für ${label}`}
            className="relative max-h-80 overflow-y-auto py-1"
          >
            {treffer.map((k, i) => {
              const neueKlasse = i === 0 || treffer[i - 1].klasse !== k.klasse;
              return (
                <Fragment key={k.nummer}>
                  {/* Eigenes Listenelement, damit die Überschrift beim Rollen
                      oben stehen bleibt, bis die nächste Klasse beginnt. */}
                  {neueKlasse && !klasse && (
                    <li
                      role="presentation"
                      className="sticky top-0 z-10 bg-stone-100 px-3 py-1 text-xs font-semibold uppercase tracking-wide text-stone-600 dark:bg-stone-800 dark:text-stone-300"
                    >
                      Klasse {k.klasse}
                      {KLASSENNAME.has(k.klasse) ? ` · ${KLASSENNAME.get(k.klasse)}` : ""}
                    </li>
                  )}
                  <li role="option" aria-selected={k.nummer === wert}>
                  <button
                    type="button"
                    onClick={() => {
                      onChange(k.nummer);
                      setOffen(false);
                    }}
                    className={`flex w-full items-baseline gap-2 px-3 py-1.5 text-left text-sm hover:bg-teal-50 dark:hover:bg-teal-950 ${
                      k.nummer === wert ? "bg-teal-50 font-medium dark:bg-teal-950" : ""
                    }`}
                  >
                    <span className="zahlen w-14 shrink-0">{k.nummer}</span>
                    {/* Umbrechen statt abschneiden; nur die sehr langen
                        Sammelbezeichnungen enden nach drei Zeilen. */}
                    <span className="min-w-0 flex-1 line-clamp-3" title={k.bezeichnung}>
                      {k.bezeichnung}
                    </span>
                    {!k.verifiziert && (
                      <span
                        className="shrink-0 text-xs text-amber-700 dark:text-amber-500"
                        title="Bezeichnung noch nicht geprüft"
                      >
                        ungeprüft
                      </span>
                    )}
                  </button>
                  </li>
                </Fragment>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

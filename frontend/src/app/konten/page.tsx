"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ApiFehler, api, type Saldenliste, type SaldoZeile } from "@/lib/api";
import { alsCent } from "@/lib/betrag";
import { WEG_KURZ, kontenklasse } from "@/lib/kontenklasse";
import { Meldung } from "@/components/formular";
import { PdfKnopf } from "@/components/pdfknopf";
import { Logo } from "@/components/logo";

/**
 * Summen- und Saldenliste.
 *
 * Bewusst als Liste und nicht als Raster aus T-Konten: Bei vielen bebuchten
 * Konten braucht man Überblick und Vergleichbarkeit, nicht Anschaulichkeit.
 * Die anschauliche Form gibt es einen Klick weiter im Kontenblatt.
 */
const ART_LABEL: Record<string, string> = {
  AUFWAND: "Aufwand",
  ERTRAG: "Ertrag",
  AKTIV: "Aktiv",
  PASSIV: "Passiv",
  NEUTRAL: "Bestand",
};

/** Zweite Zeile unter der Kontobezeichnung: was am Jahresende geschieht.
 *  Die ausführliche Erläuterung steht im Tooltip und im Kontenblatt. */
function Abschluss({ zeile }: { zeile: SaldoZeile }) {
  const a = zeile.abschluss;
  if (!a) {
    return <span className="block text-xs text-stone-400">Abschluss: nicht zugeordnet</span>;
  }
  return (
    <span
      title={a.erlaeuterung}
      className={
        "block text-xs " +
        (zeile.nicht_ausgeglichen ? "font-medium text-red-700 dark:text-red-400" : "text-stone-500")
      }
    >
      {zeile.nicht_ausgeglichen ? "Muss ausgeglichen sein, steht nicht auf null" : WEG_KURZ[a.weg]}
      {a.weg === "UEBERTRAG" && a.ziel_konto && (
        <>
          {" "}auf <span className="zahlen">{a.ziel_konto}</span>
          {a.ziel_bezeichnung && ` ${a.ziel_bezeichnung.slice(0, 24)}`}
        </>
      )}
      {!a.verifiziert && <span className="ml-1 text-amber-700 dark:text-amber-500">· ungeprüft</span>}
    </span>
  );
}

type Gruppe = {
  schluessel: string;
  titel: string;
  zeilen: SaldoZeile[];
  soll: string;
  haben: string;
  saldo: string;
};

/** Summe in der Schreibweise der Zeilen ("1234.56"). Gerechnet in ganzen
 *  Cent, damit keine Gleitkomma-Reste in einer Klassensumme stehen. */
function summe(werte: string[]): string {
  return (werte.reduce((s, w) => s + alsCent(w), 0) / 100).toFixed(2);
}

/**
 * Gliedert die Saldenliste nach Kontenklassen, wie DATEV sie zeigt.
 *
 * Die Klassensummen sind reine Anzeige: Die Kontrollsumme "Soll gleich
 * Haben" über alle Konten kommt weiter fertig aus dem Backend.
 */
function nachKlassen(zeilen: SaldoZeile[]): Gruppe[] {
  const gruppen = new Map<string, Gruppe>();
  for (const z of zeilen) {
    const k = kontenklasse(z.konto_nr);
    const g = gruppen.get(k.schluessel) ?? {
      ...k,
      zeilen: [],
      soll: "",
      haben: "",
      saldo: "",
    };
    g.zeilen.push(z);
    gruppen.set(k.schluessel, g);
  }
  return [...gruppen.values()].map((g) => ({
    ...g,
    soll: summe(g.zeilen.map((z) => z.soll)),
    haben: summe(g.zeilen.map((z) => z.haben)),
    saldo: summe(g.zeilen.map((z) => z.saldo)),
  }));
}

export default function KontenSeite() {
  const [jahr, setJahr] = useState(new Date().getFullYear());
  const [daten, setDaten] = useState<Saldenliste | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);
  // Zugeklappte Klassen. Leer heißt: alles offen — beim ersten Besuch soll
  // man jedes bebuchte Konto sehen, ohne erst klicken zu müssen.
  const [zu, setZu] = useState<Set<string>>(new Set());

  useEffect(() => {
    api
      .saldenliste(jahr)
      .then(setDaten)
      .catch((f) => setFehler(f instanceof ApiFehler ? f.message : "Fehler"))
      .finally(() => setLaedt(false));
  }, [jahr]);

  const zeilen = daten?.zeilen ?? [];
  const gruppen = nachKlassen(zeilen);

  function umschalten(schluessel: string) {
    setZu((alt) => {
      const neu = new Set(alt);
      if (neu.has(schluessel)) neu.delete(schluessel);
      else neu.add(schluessel);
      return neu;
    });
  }
  // Die Summen kommen aus dem Backend. Hier nur noch anzeigen — im Browser
  // gerechnet waeren es Gleitkommazahlen, und die Kontrollsumme "Soll gleich
  // Haben" waere damit die einzige unzuverlaessige Zahl auf der Seite.
  const stimmtNicht = daten !== null && daten.differenz !== "0.00";

  return (
    <div className="mx-auto w-full max-w-4xl p-6">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Konten und Salden</h1>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
          <Link href="/buchen" className="underline underline-offset-4">Neue Buchung</Link>
        </nav>
      </header>

      <div className="mb-5 flex items-end gap-3">
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium">Wirtschaftsjahr</span>
          <input
            type="number"
            value={jahr}
            min={2000}
            max={2100}
            onChange={(e) => {
              setLaedt(true);
              setFehler("");
              setJahr(Number(e.target.value));
            }}
            className="zahlen w-28 rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
          />
        </label>
        <PdfKnopf href={`/api/saldenliste/pdf?jahr=${jahr}`} titel="Als PDF" />
        {gruppen.length > 1 && (
          <div className="ml-auto flex gap-3 text-sm">
            <button
              type="button"
              onClick={() => setZu(new Set())}
              className="underline underline-offset-4"
            >
              Alle aufklappen
            </button>
            <button
              type="button"
              onClick={() => setZu(new Set(gruppen.map((g) => g.schluessel)))}
              className="underline underline-offset-4"
            >
              Alle zuklappen
            </button>
          </div>
        )}
      </div>

      {fehler && <Meldung>{fehler}</Meldung>}
      {laedt && <p role="status" className="text-sm text-stone-500">Wird geladen …</p>}

      {/* Die Warnung steht über der Tabelle, nicht nur in der Zeile: Eine
          zugeklappte Klasse soll sie nicht verstecken können. */}
      {daten && daten.nicht_ausgeglichen.length > 0 && (
        <div className="mb-4">
          <Meldung>
            {daten.nicht_ausgeglichen.length === 1
              ? "Ein Verrechnungskonto steht nicht auf null: "
              : `${daten.nicht_ausgeglichen.length} Verrechnungskonten stehen nicht auf null: `}
            {daten.nicht_ausgeglichen.map((nr, i) => (
              <span key={nr}>
                {i > 0 && ", "}
                <Link
                  href={`/konten/${nr}?jahr=${jahr}`}
                  className="zahlen underline underline-offset-4"
                >
                  {nr}
                </Link>
              </span>
            ))}
            .{" "}
            {daten.nicht_ausgeglichen.length === 1
              ? "Zum Jahresende muss es ausgeglichen sein"
              : "Zum Jahresende müssen sie ausgeglichen sein"}{" "}
            — meist fehlt noch eine Gegenbuchung, oder etwas ist auf dem
            falschen Konto gelandet.
          </Meldung>
        </div>
      )}

      {!laedt && zeilen.length === 0 && (
        <p className="text-sm text-stone-600 dark:text-stone-400">
          Für {jahr} ist noch nichts gebucht.{" "}
          <Link href="/buchen" className="underline underline-offset-4">
            Erste Buchung erfassen
          </Link>
        </p>
      )}

      {zeilen.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-stone-200 bg-white dark:border-stone-800 dark:bg-stone-900">
          <table className="w-full min-w-[34rem] text-sm">
            <caption className="sr-only">
              Summen- und Saldenliste aller bebuchten Konten
            </caption>
            <thead>
              <tr className="border-b border-stone-200 text-left text-xs uppercase tracking-wider text-stone-500 dark:border-stone-700">
                <th scope="col" className="px-4 py-2">Konto</th>
                <th scope="col" className="px-4 py-2">Bezeichnung</th>
                <th scope="col" className="px-4 py-2 text-right">Soll</th>
                <th scope="col" className="px-4 py-2 text-right">Haben</th>
                <th scope="col" className="px-4 py-2 text-right">Saldo</th>
              </tr>
            </thead>
            {/* Ein tbody je Kontenklasse: So bleibt es eine Tabelle, und die
                Kopfzeile der Klasse gehört für Screenreader zu ihren Konten. */}
            {gruppen.map((g) => {
              const offen = !zu.has(g.schluessel);
              const warnt = g.zeilen.some((z) => z.nicht_ausgeglichen);
              return (
                <tbody key={g.schluessel}>
                  <tr className="border-b border-stone-200 bg-stone-100 dark:border-stone-700 dark:bg-stone-950">
                    <th scope="rowgroup" colSpan={2} className="px-4 py-2 text-left font-normal">
                      <button
                        type="button"
                        onClick={() => umschalten(g.schluessel)}
                        aria-expanded={offen}
                        className="flex items-baseline gap-2 text-left"
                      >
                        <span aria-hidden="true" className="zahlen w-3 text-stone-500">
                          {offen ? "−" : "+"}
                        </span>
                        <span className="font-serif text-base font-medium">{g.titel}</span>
                        <span className="text-xs text-stone-500">
                          {g.zeilen.length} {g.zeilen.length === 1 ? "Konto" : "Konten"}
                        </span>
                        {warnt && (
                          <span className="text-xs font-medium text-red-700 dark:text-red-400">
                            · nicht ausgeglichen
                          </span>
                        )}
                      </button>
                    </th>
                    <td className="zahlen px-4 py-2 text-right text-stone-600 dark:text-stone-400">{g.soll}</td>
                    <td className="zahlen px-4 py-2 text-right text-stone-600 dark:text-stone-400">{g.haben}</td>
                    <td className="zahlen px-4 py-2 text-right font-medium">{g.saldo}</td>
                  </tr>
                  {offen &&
                    g.zeilen.map((z) => (
                      <tr
                        key={z.konto_nr}
                        className={
                          "border-b border-stone-100 last:border-0 dark:border-stone-800 " +
                          (z.nicht_ausgeglichen
                            ? "bg-red-50 dark:bg-red-950"
                            : "hover:bg-stone-50 dark:hover:bg-stone-800")
                        }
                      >
                        <td className="px-4 py-2 pl-9">
                          <Link
                            href={`/konten/${z.konto_nr}?jahr=${jahr}`}
                            className="zahlen underline underline-offset-4"
                          >
                            {z.konto_nr}
                          </Link>
                        </td>
                        <td className="px-4 py-2">
                          <span className="text-stone-700 dark:text-stone-300">
                            {z.bezeichnung.slice(0, 40)}
                          </span>
                          <span className="ml-2 text-xs text-stone-500">
                            {ART_LABEL[z.art] ?? z.art}
                          </span>
                          <Abschluss zeile={z} />
                        </td>
                        <td className="zahlen px-4 py-2 text-right">{z.soll}</td>
                        <td className="zahlen px-4 py-2 text-right">{z.haben}</td>
                        <td
                          className={
                            "zahlen px-4 py-2 text-right font-medium " +
                            (z.nicht_ausgeglichen
                              ? "text-red-700 dark:text-red-400"
                              : Number(z.saldo) === 0
                                ? "text-stone-400"
                                : "")
                          }
                        >
                          {z.saldo}
                        </td>
                      </tr>
                    ))}
                </tbody>
              );
            })}
            <tfoot>
              <tr className="border-t-2 border-stone-300 font-semibold dark:border-stone-600">
                <td className="px-4 py-2" colSpan={2}>
                  Summe
                </td>
                <td className="zahlen px-4 py-2 text-right">{daten?.summe_soll}</td>
                <td className="zahlen px-4 py-2 text-right">{daten?.summe_haben}</td>
                <td
                  className={
                    "zahlen px-4 py-2 text-right " +
                    (stimmtNicht ? "text-red-700 dark:text-red-400" : "")
                  }
                >
                  {daten?.differenz}
                </td>
              </tr>
            </tfoot>
          </table>
        </div>
      )}

      {stimmtNicht && (
        <div className="mt-4">
          <Meldung>
            Soll und Haben gehen um {daten?.differenz} € auseinander. Das darf
            nicht vorkommen — jede Buchung wird auf beiden Seiten erfasst. Bitte
            melden, bevor du weiterbuchst.
          </Meldung>
        </div>
      )}

      {zeilen.length > 0 && (
        <p className="mt-4 text-xs text-stone-600 dark:text-stone-400">
          Die Liste zeigt nur das Wirtschaftsjahr {jahr}. Die Summen von Soll und
          Haben müssen übereinstimmen — jede Buchung wird auf beiden Seiten
          erfasst. Die Konten sind nach den Kontenklassen des SKR03 gegliedert;
          ein Klick auf die Kopfzeile einer Klasse klappt sie zu. Ein Klick auf
          die Kontonummer zeigt das Kontenblatt als T-Konto, dort kommst du mit
          den Pfeilen zum vorigen und nächsten Konto. Unter jedem Konto steht,
          was zum Jahresende damit geschieht. „Ungeprüft“ heißt: Die Zuordnung
          ist ein Vorschlag und noch nicht gegen DATEV geprüft.
        </p>
      )}
    </div>
  );
}

"use client";

import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { ApiFehler, api, type Bewegung, type Kontenblatt, type SaldoZeile } from "@/lib/api";
import { Meldung } from "@/components/formular";
import { WEG_KURZ } from "@/lib/kontenklasse";
import { PdfKnopf } from "@/components/pdfknopf";

/**
 * Eine Bewegungszeile des Kontenblatts.
 *
 * WARUM EIN BAUTEIL
 *
 * Es gab diese Zeile zweimal — einmal für die Soll-, einmal für die
 * Habenseite, bis auf den `key` und den Rahmen zeichengleich. Zwei Kopien
 * derselben Anzeige laufen auseinander; in diesem Projekt ist genau das schon
 * einmal passiert (siehe `components/hinweistafel.tsx`).
 *
 * WAS DIE ZEILE JETZT ZUSÄTZLICH ZEIGT
 *
 * Der Dienst liefert je Bewegung acht Felder (`services/storno.py`, Aufbau des
 * Rückgabe-Dicts). Der Bildschirm zeigte davon Datum, Text und Betrag.
 * `storniert` steuerte allein den Durchstreich-Stil, `beleg_nr` und
 * `ist_stornobuchung` kamen überhaupt nicht vor — obwohl das PDF derselben
 * Daten beide zeigt (`services/berichte.py`, Funktion `kontenblatt`). Der
 * Bildschirm zeigte also weniger als sein eigener Ausdruck, und der Knopf
 * dafür steht auf derselben Seite.
 *
 * Die **Belegnummer** ist der Bezug zwischen Buchung und Papier. Ohne sie
 * muss man eine Zeile des Kontenblatts über das Journal suchen, statt sie zu
 * lesen.
 *
 * Der **Vermerk** ist wörtlich der des PDF: „(Storno)" für die Stornobuchung
 * selbst, „(storniert)" für die Zeile, die sie aufhebt. Das sind zwei
 * verschiedene Sachverhalte — die eine hebt auf, die andere ist aufgehoben —
 * und ein Durchstreichen für beide wäre eine Vermischung. Deshalb bleibt der
 * Durchstrich bei `storniert` und der Stornobuchung wird ein eigener Vermerk
 * gegeben.
 *
 * Nicht angetastet: Summe und Saldo. Beide rechnen Original und Storno mit,
 * und weil sie sich betragsgleich gegenüberstehen, heben sie sich exakt auf.
 * Das PDF rechnet genauso. Hier etwas herauszurechnen hieße, zwei Ansichten
 * derselben Zahlen auseinanderlaufen zu lassen.
 */
function Bewegungszeile({ b }: { b: Bewegung }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-stone-100 px-4 py-2 text-sm dark:border-stone-800">
      <span className="min-w-0">
        <span className="zahlen text-xs text-stone-500">
          {b.beleg_nr} · {b.datum.slice(8, 10)}.{b.datum.slice(5, 7)}.
        </span>{" "}
        <span className={b.storniert ? "line-through opacity-60" : ""}>
          {b.text.slice(0, 28)}
        </span>
        {b.ist_stornobuchung && (
          <span className="ml-1 text-xs text-amber-700 dark:text-amber-500">
            (Storno)
          </span>
        )}
        {b.storniert && (
          <span className="ml-1 text-xs text-stone-500">(storniert)</span>
        )}
      </span>
      <span className="zahlen whitespace-nowrap">{b.betrag}</span>
    </div>
  );
}

/**
 * Kontenblatt in T-Form.
 *
 * Warum ausgerechnet hier ein T-Konto und nicht überall: Es zeigt *räumlich*,
 * was eine Spaltenliste nur behauptet — links steht, was ins Konto geht,
 * rechts, was herausgeht. Für jemanden ohne Vorwissen wird daran zum ersten
 * Mal sichtbar, warum ein Saldo entsteht und auf welcher Seite er steht.
 *
 * Der Saldo steht bewusst auf der KLEINEREN Seite. Das ist keine Spielerei,
 * sondern die klassische Darstellung: Beide Seiten schließen dadurch mit
 * derselben Summe ab, und genau das ist die Aussage des Kontenabschlusses.
 *
 * Das Wirtschaftsjahr kommt als Abfrageparameter aus der Saldenliste, damit
 * beide Ansichten denselben Zeitraum zeigen. `useSearchParams` verlangt in
 * dieser Next-Fassung eine Suspense-Grenze — ohne sie schlaegt der
 * Produktionsbau fehl (siehe next/dist/docs .../use-search-params.md).
 */
function KontenblattInhalt() {
  const params = useParams<{ nummer: string }>();
  const nummer = params?.nummer ?? "";
  const suche = useSearchParams();
  const jahrParam = Number(suche.get("jahr"));
  const [jahr, setJahr] = useState(
    Number.isInteger(jahrParam) && jahrParam >= 2000 && jahrParam <= 2100
      ? jahrParam
      : new Date().getFullYear(),
  );

  const router = useRouter();
  const [blatt, setBlatt] = useState<Kontenblatt | null>(null);
  // Die bebuchten Konten desselben Jahres, in der Reihenfolge der
  // Saldenliste — daraus ergeben sich voriges und nächstes Konto.
  const [konten, setKonten] = useState<SaldoZeile[]>([]);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);

  useEffect(() => {
    if (!nummer) return;
    api
      .kontenblatt(nummer, jahr)
      .then(setBlatt)
      .catch((f) => setFehler(f instanceof ApiFehler ? f.message : "Fehler"))
      .finally(() => setLaedt(false));
  }, [nummer, jahr]);

  useEffect(() => {
    api
      .saldenliste(jahr)
      .then((l) => setKonten(l.zeilen))
      .catch(() => setKonten([]));
  }, [jahr]);

  const stelle = konten.findIndex((k) => k.konto_nr === nummer);
  const vorher = stelle > 0 ? konten[stelle - 1] : null;
  const nachher = stelle >= 0 && stelle < konten.length - 1 ? konten[stelle + 1] : null;

  function gehe(ziel: SaldoZeile | null) {
    if (!ziel) return;
    setLaedt(true);
    setFehler("");
    setBlatt(null);
    router.push(`/konten/${ziel.konto_nr}?jahr=${jahr}`);
  }

  // Blättern mit den Pfeiltasten, wie durch die Kontenblätter in DATEV.
  // Nicht, solange ein Eingabefeld den Fokus hat: Dort bewegen die Pfeile
  // den Cursor, und ein Seitenwechsel mitten im Tippen wäre ein Ärgernis.
  useEffect(() => {
    function taste(e: KeyboardEvent) {
      if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      const ziel = e.target as HTMLElement | null;
      if (ziel && ["INPUT", "TEXTAREA", "SELECT"].includes(ziel.tagName)) return;
      if (ziel?.isContentEditable) return;
      if (e.key === "ArrowLeft" && vorher) gehe(vorher);
      if (e.key === "ArrowRight" && nachher) gehe(nachher);
    }
    window.addEventListener("keydown", taste);
    return () => window.removeEventListener("keydown", taste);
  });

  const soll = blatt?.bewegungen.filter((b) => b.soll_haben === "S") ?? [];
  const haben = blatt?.bewegungen.filter((b) => b.soll_haben === "H") ?? [];
  const saldoBetrag = blatt ? Math.abs(Number(blatt.saldo)).toFixed(2) : "0.00";
  // Abschlusssumme: beide Seiten schließen mit demselben Wert ab
  const abschluss = blatt
    ? Math.max(Number(blatt.summe_soll), Number(blatt.summe_haben)).toFixed(2)
    : "0.00";

  return (
    <div className="mx-auto w-full max-w-4xl p-6">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <p className="text-xs font-semibold uppercase tracking-widest text-teal-800 dark:text-teal-500">
            Kontenblatt
          </p>
          <h1 className="zahlen mt-1 text-2xl font-semibold">
            {nummer}{" "}
            <span className="font-sans text-lg font-normal text-stone-600 dark:text-stone-400">
              {blatt?.bezeichnung}
            </span>
          </h1>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/konten" className="underline underline-offset-4">Alle Konten</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
          <Link href="/buchen" className="underline underline-offset-4">Neue Buchung</Link>
        </nav>
      </header>

      {stelle >= 0 && konten.length > 1 && (
        <nav
          aria-label="Durch die bebuchten Konten blättern"
          className="mb-5 grid grid-cols-[1fr_auto_1fr] items-center gap-3 text-sm"
        >
          <div>
            {vorher && (
              <button
                type="button"
                onClick={() => gehe(vorher)}
                className="group flex max-w-full items-baseline gap-2 text-left"
                aria-keyshortcuts="ArrowLeft"
              >
                <span aria-hidden="true">←</span>
                <span className="zahlen underline underline-offset-4">{vorher.konto_nr}</span>
                <span className="truncate text-stone-500 group-hover:text-stone-700 dark:group-hover:text-stone-300">
                  {vorher.bezeichnung.slice(0, 28)}
                </span>
              </button>
            )}
          </div>
          <p className="zahlen text-xs text-stone-500">
            Konto {stelle + 1} von {konten.length}
          </p>
          <div className="flex justify-end">
            {nachher && (
              <button
                type="button"
                onClick={() => gehe(nachher)}
                className="group flex max-w-full items-baseline gap-2 text-right"
                aria-keyshortcuts="ArrowRight"
              >
                <span className="truncate text-stone-500 group-hover:text-stone-700 dark:group-hover:text-stone-300">
                  {nachher.bezeichnung.slice(0, 28)}
                </span>
                <span className="zahlen underline underline-offset-4">{nachher.konto_nr}</span>
                <span aria-hidden="true">→</span>
              </button>
            )}
          </div>
        </nav>
      )}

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
        <PdfKnopf
              href={`/api/kontenblatt/${encodeURIComponent(nummer)}/pdf?jahr=${jahr}`}
              titel="Als PDF"
            />
      </div>

      {fehler && <Meldung>{fehler}</Meldung>}
      {laedt && <p role="status" className="text-sm text-stone-500">Wird geladen …</p>}

      {blatt && blatt.bewegungen.length === 0 && (
        <p className="text-sm text-stone-600 dark:text-stone-400">
          Auf diesem Konto wurde im Wirtschaftsjahr {jahr} nichts gebucht.
        </p>
      )}

      {blatt && blatt.bewegungen.length > 0 && (
        <>
          {!blatt.verifiziert && (
            <div className="mb-4">
              <Meldung art="hinweis">
                Die Bezeichnung dieses Kontos stammt aus einer maschinellen Auswertung
                der SKR03-Unterlagen und ist noch nicht geprüft.
              </Meldung>
            </div>
          )}

          {blatt.nicht_ausgeglichen && (
            <div className="mb-4">
              <Meldung>
                Dieses Konto muss zum Jahresende ausgeglichen sein, steht aber
                auf {Math.abs(Number(blatt.saldo)).toFixed(2)} €. Meist fehlt
                noch eine Gegenbuchung, oder etwas ist auf dem falschen Konto
                gelandet.
              </Meldung>
            </div>
          )}

          {blatt.abschluss && (
            <section className="mb-4 border-l-2 border-teal-700 bg-stone-100 px-4 py-3 text-sm dark:bg-stone-900">
              <p className="text-xs uppercase text-stone-500">Zum Jahresende</p>
              <p className="mt-1 font-medium">
                {WEG_KURZ[blatt.abschluss.weg]}
                {blatt.abschluss.weg === "UEBERTRAG" && blatt.abschluss.ziel_konto && (
                  <>
                    {" "}auf{" "}
                    <Link
                      href={`/konten/${blatt.abschluss.ziel_konto}?jahr=${jahr}`}
                      className="zahlen underline underline-offset-4"
                    >
                      {blatt.abschluss.ziel_konto}
                    </Link>{" "}
                    {blatt.abschluss.ziel_bezeichnung}
                  </>
                )}
              </p>
              <p className="mt-1 text-stone-700 dark:text-stone-300">
                {blatt.abschluss.erlaeuterung}
              </p>
              {!blatt.abschluss.verifiziert && (
                <p className="mt-1 text-xs text-amber-700 dark:text-amber-500">
                  Ungeprüft: Die Zuordnung ist ein Vorschlag und noch nicht gegen
                  DATEV geprüft ({blatt.abschluss.fundstelle}).
                </p>
              )}
            </section>
          )}

          {/* Das T-Konto */}
          <div className="overflow-x-auto">
            <div className="min-w-[36rem] rounded-lg border-2 border-stone-800 bg-white dark:border-stone-300 dark:bg-stone-900">
              {/* Kopfbalken mit den beiden Seiten */}
              <div className="grid grid-cols-2 border-b-2 border-stone-800 dark:border-stone-300">
                <div className="border-r-2 border-stone-800 px-4 py-2 text-center text-sm font-semibold uppercase tracking-wider dark:border-stone-300">
                  Soll
                </div>
                <div className="px-4 py-2 text-center text-sm font-semibold uppercase tracking-wider">
                  Haben
                </div>
              </div>

              <div className="grid grid-cols-2">
                {/* Sollseite */}
                <div className="border-r-2 border-stone-800 dark:border-stone-300">
                  {soll.length === 0 && (
                    <p className="p-4 text-sm text-stone-400">—</p>
                  )}
                  {soll.map((b, i) => (
                    <Bewegungszeile key={`s-${i}`} b={b} />
                  ))}
                </div>

                {/* Habenseite */}
                <div>
                  {haben.length === 0 && <p className="p-4 text-sm text-stone-400">—</p>}
                  {haben.map((b, i) => (
                    <Bewegungszeile key={`h-${i}`} b={b} />
                  ))}
                </div>
              </div>

              {/* Saldo auf der kleineren Seite — dadurch schließen beide gleich ab */}
              <div className="grid grid-cols-2 border-t border-stone-300 bg-stone-50 dark:border-stone-700 dark:bg-stone-950">
                <div className="border-r-2 border-stone-800 px-4 py-2 text-sm dark:border-stone-300">
                  {blatt.saldo_seite === "S" && Number(saldoBetrag) > 0 && (
                    <div className="flex justify-between font-medium text-teal-800 dark:text-teal-400">
                      <span>Saldo</span>
                      <span className="zahlen">{saldoBetrag}</span>
                    </div>
                  )}
                </div>
                <div className="px-4 py-2 text-sm">
                  {blatt.saldo_seite === "H" && Number(saldoBetrag) > 0 && (
                    <div className="flex justify-between font-medium text-teal-800 dark:text-teal-400">
                      <span>Saldo</span>
                      <span className="zahlen">{saldoBetrag}</span>
                    </div>
                  )}
                </div>
              </div>

              {/* Abschlusssummen */}
              <div className="grid grid-cols-2 border-t-2 border-double border-stone-800 dark:border-stone-300">
                <div className="flex justify-between border-r-2 border-stone-800 px-4 py-2 text-sm font-semibold dark:border-stone-300">
                  <span>Summe</span>
                  <span className="zahlen">{abschluss}</span>
                </div>
                <div className="flex justify-between px-4 py-2 text-sm font-semibold">
                  <span>Summe</span>
                  <span className="zahlen">{abschluss}</span>
                </div>
              </div>
            </div>
          </div>

          <section className="mt-6 rounded-lg border border-teal-200 bg-teal-50 p-5 text-sm dark:border-teal-900 dark:bg-teal-950">
            <h2 className="mb-2 font-semibold uppercase tracking-wider text-teal-800 dark:text-teal-400">
              Was du hier siehst
            </h2>
            <p className="text-teal-950 dark:text-teal-100">
              Links steht, was auf diesem Konto im Soll gebucht wurde, rechts das
              Haben. Der <strong>Saldo</strong> ist die Differenz und steht auf der
              kleineren Seite — dadurch schließen beide Seiten mit derselben Summe ab.
              {blatt.saldo_seite === "H"
                ? " Hier überwiegt das Soll, der Ausgleich steht also im Haben."
                : " Hier überwiegt das Haben, der Ausgleich steht also im Soll."}
            </p>
            <p className="mt-2 text-xs text-teal-700 dark:text-teal-400">
              Bei der Einnahmen-Überschuss-Rechnung nach § 4 Abs. 3 EStG werden diese
              Konten nicht über ein Eigenkapitalkonto abgeschlossen — es gibt keine
              Bilanz und keine Gewinn- und Verlustrechnung im handelsrechtlichen Sinne.
              Das Kontenblatt dient hier der Nachvollziehbarkeit, nicht dem Abschluss.
            </p>
          </section>
        </>
      )}
    </div>
  );
}


export default function KontenblattSeite() {
  return (
    <Suspense
      fallback={
        <p role="status" className="p-6 text-sm text-stone-500">
          Wird geladen …
        </p>
      }
    >
      <KontenblattInhalt />
    </Suspense>
  );
}

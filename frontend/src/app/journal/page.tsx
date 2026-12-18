"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  ApiFehler,
  api,
  type JournalEintrag,
  type KettenZustand,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

/**
 * Journal — alle Buchungen chronologisch.
 *
 * Die GoBD verlangen ein Journal, aus dem sich jeder Geschäftsvorfall
 * nachvollziehen lässt. Stornierte Buchungen bleiben sichtbar und werden
 * gekennzeichnet; sie verschwinden nicht, denn genau das wäre der Mangel, den
 * die Unveränderbarkeit verhindern soll.
 */
export default function JournalSeite() {
  const [eintraege, setEintraege] = useState<JournalEintrag[]>([]);
  const [kette, setKette] = useState<KettenZustand | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);

  // Storno-Dialog
  const [stornoZu, setStornoZu] = useState<string | null>(null);
  const [grund, setGrund] = useState("");
  const [passwort, setPasswort] = useState("");
  const [passwortNoetig, setPasswortNoetig] = useState(false);
  const [stornoFehler, setStornoFehler] = useState("");
  const [stornoLaeuft, setStornoLaeuft] = useState(false);

  const laden = useCallback(() => {
    api
      .journal()
      .then(setEintraege)
      .catch((f) => setFehler(f instanceof ApiFehler ? f.message : "Fehler"))
      .finally(() => setLaedt(false));
  }, []);

  useEffect(() => {
    laden();
  }, [laden]);

  useEffect(() => {
    api.kettenZustand().then(setKette).catch(() => setKette(null));
  }, []);

  async function stornieren(e: React.FormEvent) {
    e.preventDefault();
    if (!stornoZu) return;
    setStornoFehler("");
    setStornoLaeuft(true);
    try {
      await api.stornieren(stornoZu, grund, passwort || undefined);
      setStornoZu(null);
      setGrund("");
      setPasswort("");
      setPasswortNoetig(false);
      laden();
    } catch (f) {
      if (f instanceof ApiFehler && f.status === 403) {
        // Die Anmeldung liegt zu lange zurück. Storno gilt als sensible Aktion
        // und verlangt eine frische Bestätigung (SECURITY.md §2).
        setPasswortNoetig(true);
      }
      setStornoFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setStornoLaeuft(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-4xl p-6">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Journal</h1>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/konten" className="underline underline-offset-4">Konten</Link>
          <Link href="/buchen" className="underline underline-offset-4">Neue Buchung</Link>
        </nav>
      </header>

      {/* Der Zustand der Hash-Kette. Dreiteilig, und der zweite und dritte
          Satz stehen auch dann da, wenn alles in Ordnung ist:

          Ein Bildschirm, der nur die verketteten Zeilen kennt und „in Ordnung"
          meldet, wäre genau das Fehlermuster, das die Kette beseitigen soll.
          Und ohne extern verwahrten Ketten-Kopf beweist sie nur interne
          Konsistenz — wer Schreibrechte auf die Datenbank hat, kann sie neu
          berechnen. Deshalb steht hier eine ZUSTANDSANGABE, keine
          Detektionszusage: kein „fälschungssicher", kein „revisionssicher",
          kein „manipulationssicher". */}
      {kette && kette.begonnen && (
        <section className="mb-5 rounded-lg border border-stone-200 bg-stone-50 p-3 text-xs text-stone-600 dark:border-stone-800 dark:bg-stone-900 dark:text-stone-400">
          <p>
            Buchungen ab Beleg-Nr. {kette.erste_beleg_nr} sind fortlaufend
            miteinander verkettet (SHA-256).{" "}
            {kette.verkettet === 1
              ? "Eine Buchung"
              : `${kette.verkettet} Buchungen`}{" "}
            gehören zur Kette.
          </p>
          {kette.ohne_kette > 0 && (
            <p className="mt-1">
              {kette.ohne_kette === 1
                ? "Eine Buchung wurde davor erfasst und liegt"
                : `${kette.ohne_kette} Buchungen wurden davor erfasst und liegen`}{" "}
              außerhalb der Kette. Nachtragen lässt sich das nicht — Buchungen
              sind unveränderbar.
            </p>
          )}
          <p className="mt-1">
            Der Ketten-Kopf wird noch nicht außerhalb der Datenbank verwahrt.
            Bis dahin zeigt die Prüfung, dass die Daten in sich stimmig sind —
            mehr nicht.
          </p>
        </section>
      )}

      {fehler && <Meldung>{fehler}</Meldung>}
      {laedt && <p role="status" className="text-sm text-stone-500">Wird geladen …</p>}

      {!laedt && eintraege.length === 0 && (
        <p className="text-sm text-stone-600 dark:text-stone-400">
          Noch keine Buchungen.{" "}
          <Link href="/buchen" className="underline underline-offset-4">
            Erste Buchung erfassen
          </Link>
        </p>
      )}

      <ul className="flex flex-col gap-3">
        {eintraege.map((e) => (
          <li
            key={e.id}
            className="rounded-lg border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-900"
          >
            <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
              <div className="flex items-baseline gap-3">
                <span className="zahlen text-xs text-stone-500">Beleg {e.beleg_nr}</span>
                <span
                  className={"font-medium " + (e.storniert ? "line-through opacity-70" : "")}
                >
                  {e.buchungstext}
                </span>
              </div>
              <div className="flex items-center gap-2">
                {e.storniert && (
                  <span className="rounded bg-red-100 px-2 py-0.5 text-xs text-red-800 dark:bg-red-950 dark:text-red-300">
                    storniert
                  </span>
                )}
                {e.ist_stornobuchung && (
                  <span className="rounded bg-stone-100 px-2 py-0.5 text-xs text-stone-700 dark:bg-stone-800 dark:text-stone-300">
                    Stornobuchung
                  </span>
                )}
                {e.beleg_id && (
                  <a
                    href={`/api/beleg/${e.beleg_id}`}
                    target="_blank"
                    rel="noopener"
                    className="rounded bg-teal-100 px-2 py-0.5 text-xs text-teal-900 underline underline-offset-2 dark:bg-teal-950 dark:text-teal-300"
                  >
                    Beleg ansehen
                  </a>
                )}
                <span className="zahlen text-xs text-stone-500">{e.buchungsdatum}</span>
                {!e.storniert && !e.ist_stornobuchung && (
                  <button
                    type="button"
                    onClick={() => {
                      setStornoZu(e.id);
                      setGrund("");
                      setStornoFehler("");
                    }}
                    className="rounded border border-stone-300 px-2 py-0.5 text-xs hover:border-red-600 hover:text-red-700 dark:border-stone-700"
                  >
                    Stornieren
                  </button>
                )}
              </div>
            </div>

            {stornoZu === e.id && (
              <form
                onSubmit={stornieren}
                className="mb-3 flex flex-col gap-3 rounded-md border border-red-200 bg-red-50 p-3 dark:border-red-900 dark:bg-red-950"
              >
                <p className="text-sm text-red-900 dark:text-red-200">
                  Die Buchung wird nicht gelöscht. Es entsteht eine spiegelbildliche
                  Gegenbuchung, und beide bleiben im Journal sichtbar — so verlangt es
                  die GoBD.
                </p>
                {stornoFehler && <Meldung>{stornoFehler}</Meldung>}
                <Feld
                  label="Grund für das Storno"
                  value={grund}
                  onChange={(ev) => setGrund(ev.target.value)}
                  required
                  minLength={3}
                  maxLength={500}
                  hinweis="Wird dauerhaft im Prüfprotokoll festgehalten."
                />
                {passwortNoetig && (
                  <Feld
                    label="Passwort zur Bestätigung"
                    type="password"
                    value={passwort}
                    onChange={(ev) => setPasswort(ev.target.value)}
                    autoComplete="current-password"
                    required
                  />
                )}
                <div className="flex items-center gap-2">
                  <Knopf
                    type="submit"
                    laedt={stornoLaeuft}
                    className="bg-red-700 hover:bg-red-800"
                  >
                    Storno buchen
                  </Knopf>
                  <button
                    type="button"
                    onClick={() => setStornoZu(null)}
                    className="rounded-md px-4 py-2 text-sm underline underline-offset-4"
                  >
                    Abbrechen
                  </button>
                </div>
              </form>
            )}

            <table className="w-full text-sm">
              <tbody>
                {e.positionen.map((p) => (
                  <tr
                    key={p.position_nr}
                    className="border-t border-stone-100 dark:border-stone-800"
                  >
                    <td className="zahlen w-16 py-1">
                      <Link
                        href={`/konten/${p.konto_nr}`}
                        className="underline underline-offset-4"
                      >
                        {p.konto_nr}
                      </Link>
                    </td>
                    <td className="py-1 text-stone-600 dark:text-stone-400">
                      {p.konto_bezeichnung?.slice(0, 40)}
                    </td>
                    <td className="zahlen w-24 py-1 text-right">
                      {p.soll_haben === "S" ? p.betrag : ""}
                    </td>
                    <td className="zahlen w-24 py-1 text-right">
                      {p.soll_haben === "H" ? p.betrag : ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </li>
        ))}
      </ul>
    </div>
  );
}

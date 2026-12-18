"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiFehler, api, type KIVorschlag } from "@/lib/api";
import { Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

/**
 * KI-Vorschläge zur Freigabe.
 *
 * Die Vorschläge entstehen nicht hier, sondern über die KI des Nutzers
 * (MCP, docs/KI_MCP.md) oder über einen Beleg-Bot mit Agent-Zugang
 * (docs/AGENT_API.md). Hier entscheidet der Mensch — und nur hier wird
 * gebucht. Zwei Grundsätze:
 *
 * 1. **Erst lesen, dann freigeben.** Der Satz steht vollständig da:
 *    Positionen, Erklärung, Vorbehalte, Warnungen und der ursprüngliche
 *    Satz des Nutzers. Ein Vorschlag, der nicht aufgeht, hat keinen
 *    Freigabe-Knopf — die Differenz wird gezeigt, nicht weggerundet.
 *
 * 2. **Verwerfen braucht einen Grund.** Nicht als Hürde, sondern weil der
 *    Grund später erklärt, warum ein Vorschlag nicht zur Buchung wurde.
 */

function betrag(wert: string): string {
  return wert.replace(".", ",") + " €";
}

function datum(iso: string): string {
  const [j, m, t] = iso.split("-");
  return `${t}.${m}.${j}`;
}

/**
 * Was der Beleg-Bot zu seinem Vorschlag mitbringt (quelle "AGENT",
 * Migration 0042): den Beleg, auf dem er beruht, Beleg- und Leistungsdatum,
 * seine Konfidenz, seine Begründung und die Stellen auf dem Beleg, an denen
 * er seine Werte gefunden hat. Das ist der Freigabeweg Stufe 1: Wer
 * freigibt, soll den Beleg daneben sehen können, nicht nur den Satz.
 *
 * Die Konfidenz ist die Selbsteinschätzung des Bots — fibuklar prüft sie
 * nicht, und so steht es auch da.
 */
function AgentAngaben({ v }: { v: KIVorschlag }) {
  return (
    <div className="mt-3 rounded-md border border-stone-200 bg-stone-50 p-3 text-sm dark:border-stone-800 dark:bg-stone-950">
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded bg-teal-100 px-2 py-0.5 text-xs font-medium text-teal-900 dark:bg-teal-950 dark:text-teal-200">
          {v.agent_bezeichnung ?? "Beleg-Bot"}
        </span>
        {v.beleg_id && (
          <a
            href={`/api/beleg/${v.beleg_id}`}
            target="_blank"
            rel="noopener"
            className="text-xs underline underline-offset-4 hover:text-teal-700"
          >
            Beleg ansehen
          </a>
        )}
        {v.belegdatum && (
          <span className="zahlen text-xs text-stone-500">Belegdatum {datum(v.belegdatum)}</span>
        )}
        {v.leistungsdatum && (
          <span className="zahlen text-xs text-stone-500">
            Leistungsdatum {datum(v.leistungsdatum)}
          </span>
        )}
      </div>

      {v.konfidenz !== null && (
        <p className="mt-2 text-xs text-stone-600 dark:text-stone-400">
          Konfidenz <span className="zahlen font-medium">{v.konfidenz} %</span> — die
          Einschätzung des Bots, von fibuklar nicht geprüft.
        </p>
      )}

      {v.begruendung && (
        <p className="mt-2 text-stone-700 dark:text-stone-300">
          <span className="text-xs text-stone-500">Begründung: </span>
          {v.begruendung}
        </p>
      )}

      {v.fundstellen.length > 0 && (
        <div className="mt-2">
          <p className="text-xs text-stone-500">Fundstellen auf dem Beleg</p>
          <ul className="mt-1 text-xs text-stone-700 dark:text-stone-300">
            {v.fundstellen.map((f, i) => (
              <li key={`${f.feld}-${i}`}>
                <span className="text-stone-500">{f.feld}:</span> „{f.fundstelle}“
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Vorschlagskarte({
  v,
  aktiv,
  freigeben,
  verwerfen,
}: {
  v: KIVorschlag;
  aktiv: boolean;
  freigeben: (id: string) => void;
  verwerfen: (id: string, grund: string) => void;
}) {
  const [grund, setGrund] = useState("");
  const [verwerfenOffen, setVerwerfenOffen] = useState(false);

  return (
    <li className="rounded-lg border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-900">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-medium">{v.buchungstext}</span>
        <span className="zahlen text-xs text-stone-500">
          {v.datum} · vorgeschlagen {v.erstellt_am.slice(0, 10)}
        </span>
      </div>

      {v.eingabe_text && (
        <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
          „{v.eingabe_text}“
        </p>
      )}

      {v.quelle === "AGENT" && <AgentAngaben v={v} />}

      <table className="zahlen mt-3 w-full text-sm">
        <tbody>
          {v.vorschau.positionen.map((p) => (
            <tr key={p.position_nr} className="border-t border-stone-100 dark:border-stone-800">
              <td className="py-1 pr-2 text-stone-500">{p.soll_haben === "S" ? "Soll" : "Haben"}</td>
              <td className="py-1 pr-2">{p.konto_nr}</td>
              <td className="py-1 pr-2 text-stone-600 dark:text-stone-400">{p.konto_bezeichnung}</td>
              <td className="py-1 text-right">{betrag(p.betrag)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {!v.ausgeglichen && (
        <p className="mt-2 text-sm text-red-800 dark:text-red-300">
          Der Satz geht nicht auf: Differenz {betrag(v.vorschau.differenz)}. Er kann so
          nicht freigegeben werden — in der Erfassungsmaske richtig erfassen und diesen
          Vorschlag verwerfen.
        </p>
      )}

      {v.vorbehalte.length > 0 && (
        <ul className="mt-2 text-xs text-amber-700 dark:text-amber-500">
          {v.vorbehalte.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ul>
      )}
      {v.warnungen.length > 0 && (
        <ul className="mt-2 text-xs text-amber-700 dark:text-amber-500">
          {v.warnungen.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ul>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
        {v.ausgeglichen && (
          <button
            type="button"
            disabled={aktiv}
            onClick={() => freigeben(v.id)}
            className="rounded-md bg-teal-700 px-3 py-1.5 font-medium text-white hover:bg-teal-800 disabled:opacity-50"
          >
            Freigeben und buchen
          </button>
        )}
        {!verwerfenOffen ? (
          <button
            type="button"
            disabled={aktiv}
            onClick={() => setVerwerfenOffen(true)}
            className="underline underline-offset-4 hover:text-teal-700"
          >
            Verwerfen
          </button>
        ) : (
          <span className="flex flex-wrap items-center gap-2">
            <input
              value={grund}
              onChange={(e) => setGrund(e.target.value)}
              placeholder="Grund, z. B. „war privat“"
              className="rounded-md border border-stone-300 bg-white px-2 py-1 text-sm dark:border-stone-700 dark:bg-stone-900"
            />
            <button
              type="button"
              disabled={aktiv || !grund.trim()}
              onClick={() => verwerfen(v.id, grund)}
              className="underline underline-offset-4 hover:text-teal-700 disabled:opacity-50"
            >
              Wirklich verwerfen
            </button>
          </span>
        )}
      </div>
    </li>
  );
}

export default function KISeite() {
  const [offen, setOffen] = useState<KIVorschlag[]>([]);
  const [laedt, setLaedt] = useState(true);
  const [aktiv, setAktiv] = useState(false);
  const [fehler, setFehler] = useState("");
  const [erfolg, setErfolg] = useState("");
  const [nachtraeglich, setNachtraeglich] = useState<string[]>([]);

  const laden = useCallback(() => {
    api
      .kiVorschlaege("OFFEN")
      .then(setOffen)
      .catch((f) =>
        setFehler(
          f instanceof ApiFehler ? f.message : "Die Vorschläge konnten nicht geladen werden.",
        ),
      )
      .finally(() => setLaedt(false));
  }, []);

  useEffect(() => {
    laden();
  }, [laden]);

  async function freigeben(id: string) {
    setFehler("");
    setErfolg("");
    setNachtraeglich([]);
    setAktiv(true);
    try {
      const e = await api.kiFreigeben(id);
      setErfolg("Gebucht. Die Buchung steht im Journal.");
      setNachtraeglich(e.warnungen);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Die Freigabe ist fehlgeschlagen.");
    } finally {
      setAktiv(false);
    }
  }

  async function verwerfen(id: string, grund: string) {
    setFehler("");
    setErfolg("");
    setAktiv(true);
    try {
      await api.kiVerwerfen(id, grund);
      setErfolg("Verworfen.");
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Das Verwerfen ist fehlgeschlagen.");
    } finally {
      setAktiv(false);
    }
  }

  return (
    <div className="mx-auto max-w-3xl px-4 py-8">
      <header className="mb-6">
        <Logo />
        <h1 className="text-2xl font-semibold">KI-Vorschläge zur Freigabe</h1>
        <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
          Hier landen Buchungsvorschläge, die deine KI geschrieben hat, zum Beispiel
          wenn du Claude sagst: „Buch mir diese Rechnung.“ Du prüfst den Vorschlag und
          gibst ihn frei oder verwirfst ihn. Gebucht wird erst mit deiner Freigabe, und
          die Buchung ist danach unveränderbar. Ohne angebundene KI bleibt diese Seite
          leer. Zum normalen Buchen brauchst du sie nicht.
        </p>
        <nav className="mt-3 flex gap-4 text-sm text-teal-700 dark:text-teal-400">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/buchen" className="underline underline-offset-4">Buchen</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {erfolg && <div className="mb-4"><Meldung art="erfolg">{erfolg}</Meldung></div>}
      {nachtraeglich.map((w) => (
        <div key={w} className="mb-4"><Meldung art="hinweis">{w}</Meldung></div>
      ))}

      {laedt ? (
        <p className="text-sm text-stone-500">Wird geladen …</p>
      ) : offen.length === 0 ? (
        <p className="text-sm text-stone-500">
          Keine offenen Vorschläge. Das ist normal, solange du Claude nicht mit FibuKlar
          verbunden hast. Zum Buchen nimmst du die Schnellbuchung oder die Buchungsmaske.
        </p>
      ) : (
        <ul className="flex flex-col gap-3">
          {offen.map((v) => (
            <Vorschlagskarte
              key={v.id}
              v={v}
              aktiv={aktiv}
              freigeben={freigeben}
              verwerfen={verwerfen}
            />
          ))}
        </ul>
      )}
    </div>
  );
}

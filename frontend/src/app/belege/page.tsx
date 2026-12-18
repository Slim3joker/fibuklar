"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiFehler,
  api,
  type BelegEintrag,
  type BelegFund,
  type EstZiel,
} from "@/lib/api";
import { Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";
import { buchenZiel, zeigeBetrag } from "@/lib/beleg";
import { ZuordnenFeld, estZuordnen, type Zuordnung } from "@/components/est-zuordnen";

/**
 * Belegeingang — hochladen, lesen lassen, zuordnen.
 *
 * Der Ort, an dem die Belege sichtbar werden: Bis hierher lagen sie in einem
 * Ordner, und die Erkennung lief im Verborgenen. Diese Seite zeigt sie
 * nebeneinander und führt von jedem Beleg zur Buchung.
 *
 * Drei Entscheidungen, die die Seite tragen:
 *
 * 1. **Gebucht und ungebucht sind getrennt.** Ein Beleg ohne Buchung ist
 *    Arbeit, die aussteht; einer mit Buchung ist erledigt. Beides in einer
 *    Liste zu mischen ließe die offene Arbeit in der erledigten untergehen.
 *
 * 2. **Der Belegeingang bucht nicht, er führt zur Buchung.** „Buchen" öffnet
 *    die Erfassungsmaske mit dem Beleg und den SICHER gelesenen Werten. Was
 *    nur ein Kandidat unter mehreren war, wird nicht mitgegeben — der
 *    Belegeingang reicht nichts Geratenes weiter. Gebucht wird dort, mit den
 *    vorhandenen Kategorien, Steuerschlüsseln und Warnungen; ein zweiter
 *    Buchungsweg wäre die zweite Wahrheit neben der ersten.
 *
 * 4. **Privates, das in der Steuererklärung zählt, hat einen eigenen Weg.**
 *    Das Fachbuch für die Ausbildung ist keine Betriebsausgabe und darf nicht
 *    gebucht werden — „Aussortieren" wäre aber das falsche Ende, dann fehlt
 *    es im Januar. „Zur Einkommensteuer" legt es mit Jahr und Art in die
 *    private Sammlung (Migration 0038) und nimmt es damit aus dem Eingang.
 *
 * 3. **Der Doppelvorgang steht an der Karte, nicht im Kleingedruckten.**
 *    Anthropic, ElevenLabs und Lovable schicken je Zahlung eine Rechnung UND
 *    eine Quittung — zwei Dateien, ein Vorgang. Wer beide bucht, bucht
 *    doppelt, und die Buchung ist unveränderbar. Die Warnung sagt, ob der
 *    ähnliche Beleg schon gebucht ist: dann ist die Gefahr konkret.
 */

/** Ein gelesener Wert für die Anzeige: sicher, mehrdeutig oder leer. */
function Wert({ fund, einheit }: { fund: BelegFund; einheit?: string }) {
  if (fund.zustand === "GELESEN" && fund.wert) {
    const text =
      einheit === "€" ? `${zeigeBetrag(fund.wert)} €` : fund.wert;
    return (
      <span title={fund.fundstelle ?? undefined}>
        {text}
      </span>
    );
  }
  if (fund.zustand === "MEHRDEUTIG") {
    return (
      <span className="text-amber-700 dark:text-amber-500">
        mehrere möglich – bitte prüfen
      </span>
    );
  }
  return <span className="text-stone-400">nicht gefunden</span>;
}

/** Wie die Liste geordnet ist. Die Ablage zuerst, weil sie immer da ist —
 *  Belegdatum und Betrag fehlen, wo nichts gelesen wurde. */
type Ordnung = "neu" | "alt" | "datum" | "betrag" | "name";

const ORDNUNGEN: { wert: Ordnung; text: string }[] = [
  { wert: "neu", text: "Zuletzt abgelegt zuerst" },
  { wert: "alt", text: "Zuerst abgelegt zuerst" },
  { wert: "datum", text: "Belegdatum, neueste zuerst" },
  { wert: "betrag", text: "Betrag, höchster zuerst" },
  { wert: "name", text: "Dateiname A–Z" },
];

/** Nur sicher gelesene Werte zählen; der Rest rückt ans Ende. */
function sicher(f: BelegFund | undefined): string | null {
  return f?.zustand === "GELESEN" && f.wert ? f.wert : null;
}

function ordnen(liste: BelegEintrag[], ordnung: Ordnung): BelegEintrag[] {
  const kopie = [...liste];
  // Fehlende Werte stehen hinten, gleich in welche Richtung sortiert wird.
  const hinten = (a: string | null, b: string | null, vergleich: number) =>
    a === null ? (b === null ? 0 : 1) : b === null ? -1 : vergleich;
  switch (ordnung) {
    case "neu":
      return kopie.sort((a, b) => b.erfasst_am.localeCompare(a.erfasst_am));
    case "alt":
      return kopie.sort((a, b) => a.erfasst_am.localeCompare(b.erfasst_am));
    case "datum":
      return kopie.sort((a, b) => {
        const x = sicher(a.lesart?.belegdatum);
        const y = sicher(b.lesart?.belegdatum);
        return hinten(x, y, x && y ? y.localeCompare(x) : 0);
      });
    case "betrag":
      return kopie.sort((a, b) => {
        const x = sicher(a.lesart?.betrag_brutto);
        const y = sicher(b.lesart?.betrag_brutto);
        // Nur zum Ordnen, nie zum Rechnen: Number genügt hier.
        return hinten(x, y, x && y ? Number(y) - Number(x) : 0);
      });
    case "name":
      return kopie.sort((a, b) =>
        (a.dateiname ?? "").localeCompare(b.dateiname ?? "", "de"),
      );
  }
}

type Wegraeumen = "verwerfen" | "loeschen";

/**
 * Einen Beleg wegräumen — mit Grund, weil beide Wege ihn verlangen.
 *
 * Löschen entfernt die Datei. Ob das geht, entscheidet die Datenbank
 * (Migration 0029): Zeigt eine Buchung auf den Beleg, lehnt sie ab, und
 * die Ablehnung erscheint hier im Wortlaut. Aussortieren lässt die Datei
 * liegen und nimmt sie nur aus dem Eingang.
 */
/**
 * Die häufigen Gründe zum Anklicken. Beim Löschen steht der erste schon im
 * Feld und ist markiert: Enter löscht, Tippen überschreibt. Beim Aussortieren
 * bleibt das Feld leer — dort ist der Grund zu verschieden, um ihn zu raten.
 */
const GRUENDE: Record<Wegraeumen, string[]> = {
  loeschen: ["AGB, kein Beleg", "Angebot, keine Rechnung", "Falsche Datei hochgeladen"],
  verwerfen: ["Privat, nicht betrieblich", "Doppelt: Rechnung und Quittung desselben Vorgangs"],
};

function WegraeumenFeld({
  art,
  ausfuehren,
  abbrechen,
  zurEinkommensteuer,
}: {
  art: Wegraeumen;
  ausfuehren: (grund: string) => Promise<void>;
  abbrechen: () => void;
  /** Nur beim Aussortieren: Privates, das in der Erklärung zählt (ESTZU-01). */
  zurEinkommensteuer?: () => void;
}) {
  const loeschen = art === "loeschen";
  const [grund, setGrund] = useState(loeschen ? GRUENDE.loeschen[0] : "");
  const [laeuft, setLaeuft] = useState(false);
  const feld = useRef<HTMLInputElement>(null);
  return (
    <form
      className="mt-3 rounded border border-stone-300 bg-stone-50 p-3 text-sm dark:border-stone-700 dark:bg-stone-950"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!grund.trim()) return;
        setLaeuft(true);
        try {
          await ausfuehren(grund.trim());
        } finally {
          setLaeuft(false);
        }
      }}
    >
      <p className="mb-2 text-xs text-stone-600 dark:text-stone-400">
        {loeschen
          ? "Endgültig löschen — nur für Fehluploads, die nichts belegen (z. B. AGB, Angebote). Der Vorgang wird mit Grund im Protokoll festgehalten."
          : "Aus dem Eingang nehmen. Die Datei bleibt erhalten und lässt sich unten unter „Aussortiert“ zurückholen."}
      </p>
      {!loeschen && zurEinkommensteuer && (
        <p className="mb-2 text-xs text-stone-700 dark:text-stone-300">
          Privat, aber steuerlich wichtig — Werbungskosten, Sonderausgaben,
          außergewöhnliche Belastungen?{" "}
          <button
            type="button"
            onClick={zurEinkommensteuer}
            className="font-medium text-teal-800 underline underline-offset-4 dark:text-teal-300"
          >
            Stattdessen der Einkommensteuer zuordnen
          </button>
        </p>
      )}
      <label className="mb-1 block text-xs font-medium">
        Grund
        <input
          ref={feld}
          autoFocus
          value={grund}
          maxLength={500}
          onFocus={(e) => e.target.select()}
          onChange={(e) => setGrund(e.target.value)}
          placeholder={loeschen ? "z. B. AGB, kein Beleg" : "z. B. privat, nicht betrieblich"}
          className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1 font-normal dark:border-stone-700 dark:bg-stone-900"
        />
      </label>
      <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label="Häufige Gründe">
        {GRUENDE[art].map((g) => (
          <button
            key={g}
            type="button"
            onClick={() => {
              setGrund(g);
              feld.current?.focus();
            }}
            aria-pressed={grund === g}
            className={`rounded-full border px-2.5 py-0.5 text-xs ${
              grund === g
                ? "border-stone-700 bg-stone-700 text-white dark:border-stone-400 dark:bg-stone-600"
                : "border-stone-300 text-stone-700 hover:bg-stone-100 dark:border-stone-600 dark:text-stone-300 dark:hover:bg-stone-800"
            }`}
          >
            {g}
          </button>
        ))}
      </div>
      <div className="mt-3 flex gap-3">
        <button
          type="submit"
          disabled={!grund.trim() || laeuft}
          className={`rounded-md px-3 py-1 font-medium text-white disabled:opacity-50 ${
            loeschen ? "bg-red-700 hover:bg-red-800" : "bg-stone-700 hover:bg-stone-800"
          }`}
        >
          {loeschen ? "Endgültig löschen" : "Aussortieren"}
        </button>
        <button type="button" onClick={abbrechen} className="underline underline-offset-4">
          Abbrechen
        </button>
      </div>
    </form>
  );
}

function Belegkarte({
  b,
  nachlesen,
  wegraeumen,
  zurueckholen,
  ziele,
  zuordnen,
  zuordnungZuruecknehmen,
}: {
  b: BelegEintrag;
  nachlesen: (id: string) => void;
  wegraeumen?: (id: string, art: Wegraeumen, grund: string) => Promise<void>;
  zurueckholen?: (id: string) => void;
  /** Wohin ein privater Beleg gehören kann; leer, solange nicht geladen. */
  ziele?: EstZiel[];
  zuordnen?: (id: string, z: Zuordnung) => Promise<void>;
  zuordnungZuruecknehmen?: (eintrag: { id: string; art: "POSTEN" | "NACHWEIS" }) => void;
}) {
  const [offenesFeld, setOffenesFeld] = useState<Wegraeumen | "zuordnen" | null>(null);
  const l = b.lesart;
  const fremdwaehrung =
    l?.waehrung?.zustand === "GELESEN" && l.waehrung.wert !== "EUR";
  const aehnlichGebucht = b.aehnliche.some((a) => a.gebucht);

  return (
    <li className="rounded-lg border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-900">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="min-w-0 break-all font-medium">
          {b.dateiname ?? `Beleg ${b.hash_kurz}`}
        </span>
        <span className="zahlen text-xs text-stone-500">
          abgelegt {b.erfasst_am.slice(0, 10)}
        </span>
      </div>

      {/* Abzeichen: nur was vom Normalfall abweicht. */}
      <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
        {fremdwaehrung && (
          <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            Fremdwährung {l?.waehrung?.wert}
          </span>
        )}
        {l?.reverse_charge && (
          <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            Reverse Charge (§ 13b)
          </span>
        )}
        {l?.status === "GELESEN" && l.quelle === "OCR" && (
          <span
            className="rounded bg-sky-100 px-1.5 py-0.5 text-sky-900 dark:bg-sky-950 dark:text-sky-200"
            title="Foto oder Scan: Der Text wurde erkannt, nicht abgelesen. Einzelne Ziffern können falsch sein."
          >
            per Texterkennung gelesen
            {l.konfidenz ? ` (${Math.round(Number(l.konfidenz))} %)` : ""} – bitte prüfen
          </span>
        )}
        {l?.status === "NICHTS_GEFUNDEN" && (
          <span className="rounded bg-stone-100 px-1.5 py-0.5 text-stone-600 dark:bg-stone-800 dark:text-stone-300">
            kein Text lesbar
          </span>
        )}
      </div>

      {/* Die gelesenen Werte. */}
      {l && l.status === "GELESEN" ? (
        <dl className="zahlen mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-stone-500">Datum</dt>
          <dd>
            <Wert fund={l.belegdatum} />
          </dd>
          <dt className="text-stone-500">Betrag</dt>
          <dd>
            <Wert fund={l.betrag_brutto} einheit="€" />
          </dd>
        </dl>
      ) : l && l.status !== "GELESEN" ? (
        <p className="mt-3 text-sm text-stone-500">
          {l.begruendung}
        </p>
      ) : (
        <p className="mt-3 text-sm text-stone-500">
          Dieser Beleg wurde noch nicht ausgelesen.
        </p>
      )}

      {/* Fehlende Pflichtangaben — der Server benennt sie, hier stehen sie. */}
      {l && (l.fehlende_felder?.length ?? 0) > 0 && (
        <p className="mt-2 text-xs text-amber-700 dark:text-amber-500">
          Nicht sicher gelesen: {l.fehlende_felder.join(", ")}. Beim Buchen
          selbst eintragen.
        </p>
      )}

      {/* Der Doppelvorgang. */}
      {b.aehnliche.length > 0 && (
        <div className="mt-3 rounded border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-200">
          Gleiches Datum und gleicher Betrag wie{" "}
          {b.aehnliche.map((a) => a.dateiname ?? "ein anderer Beleg").join(", ")}
          . Oft sind das Rechnung und Quittung desselben Vorgangs — dann nur
          einen davon buchen.
          {aehnlichGebucht && (
            <strong className="block">
              Achtung: einer davon ist bereits gebucht.
            </strong>
          )}
        </div>
      )}

      {/* Was man mit dem Beleg tun kann. */}
      <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
        {/* Entweder betrieblich oder privat: Ein zugeordneter Beleg wird
            nicht mehr zum Buchen angeboten, bis die Zuordnung zurück ist. */}
        {!b.gebucht && b.einkommensteuer.length === 0 && (
          <Link
            href={buchenZiel(b)}
            className="rounded-md bg-teal-700 px-3 py-1.5 font-medium text-white hover:bg-teal-800"
          >
            Buchen
          </Link>
        )}
        {!b.gebucht && zuordnen && (ziele?.length ?? 0) > 0 && (
          <button
            type="button"
            onClick={() => setOffenesFeld("zuordnen")}
            className="rounded-md border border-teal-700 px-3 py-1.5 font-medium text-teal-800 hover:bg-teal-50 dark:border-teal-500 dark:text-teal-300 dark:hover:bg-teal-950"
            title="Privater Beleg, der in der Einkommensteuererklärung zählt"
          >
            Zur Einkommensteuer
          </button>
        )}
        {b.gebucht && (
          <span className="rounded bg-teal-100 px-2 py-0.5 text-xs font-medium text-teal-900 dark:bg-teal-950 dark:text-teal-200">
            gebucht
          </span>
        )}
        {!l && (
          <button
            type="button"
            onClick={() => nachlesen(b.id)}
            className="underline underline-offset-4 hover:text-teal-700"
          >
            Auslesen
          </button>
        )}
        <a
          href={`/api/beleg/${b.id}`}
          target="_blank"
          rel="noopener"
          className="text-xs underline underline-offset-4"
        >
          Original ansehen
        </a>
        {wegraeumen && !b.gebucht && (
          <span className="ml-auto flex gap-3 text-xs">
            <button
              type="button"
              onClick={() => setOffenesFeld("verwerfen")}
              className="underline underline-offset-4 hover:text-teal-700"
            >
              Aussortieren
            </button>
            <button
              type="button"
              onClick={() => setOffenesFeld("loeschen")}
              className="text-red-700 underline underline-offset-4 hover:text-red-800 dark:text-red-400"
            >
              Löschen
            </button>
          </span>
        )}
        {zurueckholen && (
          <button
            type="button"
            onClick={() => zurueckholen(b.id)}
            className="ml-auto text-xs underline underline-offset-4 hover:text-teal-700"
          >
            Zurück in den Eingang
          </button>
        )}
      </div>
      {b.verworfen_grund && (
        <p className="mt-2 text-xs text-stone-500">Aussortiert: {b.verworfen_grund}</p>
      )}
      {b.einkommensteuer.map((p) => (
        <p
          key={p.id}
          className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-stone-700 dark:text-stone-300"
        >
          <span>
            Einkommensteuer {p.jahr}: {p.art === "NACHWEIS" ? "Nachweis zu " : ""}
            {ziele?.find((z) => z.schluessel === p.ziel)?.bezeichnung ?? p.ziel} ·{" "}
            {p.betrag !== null && (
              <>
                <span className="zahlen">{zeigeBetrag(p.betrag)} €</span> ·{" "}
              </>
            )}
            {p.bezeichnung}
          </span>
          {zuordnungZuruecknehmen && (
            <button
              type="button"
              onClick={() => zuordnungZuruecknehmen(p)}
              className="underline underline-offset-4 hover:text-teal-700"
            >
              Zuordnung zurücknehmen
            </button>
          )}
        </p>
      ))}
      {offenesFeld === "zuordnen" && zuordnen && ziele && (
        <ZuordnenFeld
          b={b}
          ziele={ziele}
          abbrechen={() => setOffenesFeld(null)}
          ausfuehren={(z) => zuordnen(b.id, z)}
        />
      )}
      {offenesFeld && offenesFeld !== "zuordnen" && wegraeumen && (
        <WegraeumenFeld
          key={offenesFeld}
          art={offenesFeld}
          abbrechen={() => setOffenesFeld(null)}
          ausfuehren={(grund) => wegraeumen(b.id, offenesFeld, grund)}
          zurEinkommensteuer={
            offenesFeld === "verwerfen" && zuordnen && (ziele?.length ?? 0) > 0
              ? () => setOffenesFeld("zuordnen")
              : undefined
          }
        />
      )}
    </li>
  );
}

export default function BelegeSeite() {
  const [belege, setBelege] = useState<BelegEintrag[]>([]);
  const [laedt, setLaedt] = useState(true);
  const [hochladen, setHochladen] = useState(false);
  const [fehler, setFehler] = useState("");
  const [erfolg, setErfolg] = useState("");
  // Der Massen-Upload: Stand und die Belege, die nicht durchkamen. Beides
  // wird gesammelt, nicht überschrieben — bei 65 Dateien wäre sonst nur der
  // letzte Fehler sichtbar und die 64 davor verschwunden.
  const [fortschritt, setFortschritt] = useState<{ erledigt: number; gesamt: number } | null>(null);
  const [fehlgeschlagen, setFehlgeschlagen] = useState<{ name: string; grund: string }[]>([]);
  const abbrechen = useRef(false);
  const [ordnung, setOrdnung] = useState<Ordnung>("neu");
  const dateiFeld = useRef<HTMLInputElement>(null);
  const [ziele, setZiele] = useState<EstZiel[]>([]);

  // Synchron und ohne führendes setState — sonst beanstandet der React
  // Compiler den Effekt (set-state-in-effect). `laedt` startet true und wird
  // nach dem ersten Laden false; ein Neuladen nach Upload zeigt keinen
  // Spinner, es hat seinen eigenen unten. Dasselbe Muster wie /bank.
  const laden = useCallback(() => {
    api
      .belege(true)
      .then(setBelege)
      .catch((f) =>
        setFehler(
          f instanceof ApiFehler ? f.message : "Die Belege konnten nicht geladen werden.",
        ),
      )
      .finally(() => setLaedt(false));
  }, []);

  useEffect(() => {
    laden();
  }, [laden]);

  // Ohne die Ziele fehlt nur der Knopf „Zur Einkommensteuer" — der
  // Belegeingang selbst hängt nicht daran.
  useEffect(() => {
    api.estZiele().then(setZiele).catch(() => setZiele([]));
  }, []);

  async function dateienWaehlen(e: React.ChangeEvent<HTMLInputElement>) {
    const dateien = Array.from(e.target.files ?? []);
    if (!dateien.length) return;
    setFehler("");
    setErfolg("");
    setFehlgeschlagen([]);
    setFortschritt({ erledigt: 0, gesamt: dateien.length });
    abbrechen.current = false;
    setHochladen(true);
    let neu = 0;
    let schon = 0;
    let doppelt = 0;
    let abgebrochen = 0;
    const nichtDurch: { name: string; grund: string }[] = [];
    try {
      // Nacheinander, nicht gleichzeitig: Jeder Beleg schreibt eine
      // Extraktionszeile, und der Server soll nicht mehrere Uploads
      // desselben Mandanten verschränken müssen. Ein Fehler bei einer Datei
      // hält die anderen nicht auf — er wird notiert und am Ende gezeigt.
      for (const [i, datei] of dateien.entries()) {
        if (abbrechen.current) {
          abgebrochen = dateien.length - i;
          break;
        }
        try {
          const eintrag = await api.belegErkennen(datei);
          if (eintrag.bereits_vorhanden) schon += 1;
          else if (eintrag.verworfen_grund?.includes("(automatisch)")) doppelt += 1;
          else neu += 1;
        } catch (f) {
          nichtDurch.push({
            name: datei.name,
            grund:
              f instanceof ApiFehler
                ? f.message
                : "Keine Verbindung zum Server. Bitte später noch einmal versuchen.",
          });
          setFehlgeschlagen([...nichtDurch]);
        }
        setFortschritt({ erledigt: i + 1, gesamt: dateien.length });
        // Alle zehn Belege erscheint die Liste — wer 65 Dateien hochlädt,
        // soll nicht minutenlang auf eine leere Seite schauen.
        if ((i + 1) % 10 === 0) laden();
      }
      const teile = [];
      if (neu) teile.push(`${neu} neu eingelesen`);
      if (schon) teile.push(`${schon} war${schon === 1 ? "" : "en"} schon im Archiv`);
      // DOPPEL-02: dieselbe Rechnung in anderer Datei, oder der Zahlungsbeleg
      // zu einer Rechnung, die schon da ist. Unten unter „Aussortiert“.
      if (doppelt)
        teile.push(
          `${doppelt} als Doppel erkannt und automatisch aussortiert (unten unter „Aussortiert“, zurückholbar)`,
        );
      if (abgebrochen) teile.push(`${abgebrochen} nach dem Abbruch nicht mehr hochgeladen`);
      if (teile.length) setErfolg(teile.join(", ") + ".");
      if (nichtDurch.length) {
        setFehler(
          `${nichtDurch.length} von ${dateien.length} Belegen konnte${
            nichtDurch.length === 1 ? "" : "n"
          } nicht abgelegt werden. Die Liste steht unten — diese Dateien einfach noch einmal auswählen.`,
        );
      }
      laden();
    } finally {
      setHochladen(false);
      setFortschritt(null);
      if (dateiFeld.current) dateiFeld.current.value = "";
    }
  }

  async function nachlesen(id: string) {
    setFehler("");
    try {
      await api.belegNachlesen(id);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Der Beleg konnte nicht ausgelesen werden.");
    }
  }

  async function wegraeumen(id: string, art: Wegraeumen, grund: string) {
    setFehler("");
    setErfolg("");
    try {
      if (art === "loeschen") await api.belegLoeschen(id, grund);
      else await api.belegVerwerfen(id, grund);
      setErfolg(art === "loeschen" ? "Beleg gelöscht." : "Beleg aussortiert.");
      laden();
    } catch (f) {
      // Ein 409 trägt den Satz der Datenbank samt Ausweg — so, wie er ist.
      setFehler(f instanceof ApiFehler ? f.message : "Der Beleg konnte nicht entfernt werden.");
    }
  }

  async function zuordnen(id: string, z: Zuordnung) {
    setFehler("");
    setErfolg("");
    try {
      await estZuordnen(id, z);
      setErfolg(
        z.art === "NACHWEIS"
          ? `Beleg als Nachweis zur Einkommensteuer ${z.jahr} zugeordnet.`
          : `Beleg der Einkommensteuer ${z.jahr} zugeordnet.`,
      );
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Der Beleg konnte nicht zugeordnet werden.");
    }
  }

  async function zuordnungZuruecknehmen(eintrag: { id: string; art: "POSTEN" | "NACHWEIS" }) {
    setFehler("");
    setErfolg("");
    try {
      if (eintrag.art === "NACHWEIS") await api.estNachweisZuruecknehmen(eintrag.id);
      else await api.estPostenZuruecknehmen(eintrag.id);
      setErfolg("Zuordnung zurückgenommen. Der Beleg steht wieder im Eingang.");
      laden();
    } catch (f) {
      setFehler(
        f instanceof ApiFehler ? f.message : "Die Zuordnung konnte nicht zurückgenommen werden.",
      );
    }
  }

  async function zurueckholen(id: string) {
    setFehler("");
    try {
      await api.belegZurueckholen(id);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Der Beleg konnte nicht zurückgeholt werden.");
    }
  }

  const sichtbar = ordnen(belege, ordnung);
  const aussortiert = sichtbar.filter((b) => b.verworfen_grund);
  const imEingang = sichtbar.filter((b) => !b.verworfen_grund);
  // Der Einkommensteuer zugeordnet heißt erledigt — wie gebucht, nur privat.
  const zugeordnet = imEingang.filter((b) => !b.gebucht && b.einkommensteuer.length > 0);
  const offen = imEingang.filter((b) => !b.gebucht && b.einkommensteuer.length === 0);
  const gebucht = imEingang.filter((b) => b.gebucht);

  return (
    <div className="mx-auto max-w-3xl px-4 py-8">
      <header className="mb-6">
        <Logo />
        <h1 className="text-2xl font-semibold">Belegeingang</h1>
        <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
          Rechnungen hochladen. FibuKlar liest Datum und Betrag aus dem Beleg —
          du prüfst nur, ob es passt, und buchst.
        </p>
        <nav className="mt-3 flex gap-4 text-sm text-teal-700 dark:text-teal-400">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/buchen" className="underline underline-offset-4">Buchen</Link>
          <Link href="/schnellbuchung" className="underline underline-offset-4">Schnellbuchung</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
          <Link href="/ki" className="underline underline-offset-4">KI-Vorschläge</Link>
          <Link href="/einkommensteuer" className="underline underline-offset-4">Einkommensteuer</Link>
        </nav>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {erfolg && <div className="mb-4"><Meldung art="erfolg">{erfolg}</Meldung></div>}

      <section className="mb-6 rounded-lg border-2 border-dashed border-stone-300 bg-white p-5 dark:border-stone-700 dark:bg-stone-900">
        <label htmlFor="beleg" className="mb-1 block font-medium">
          Belege hochladen (PDF)
        </label>
        <p className="mb-3 text-xs text-stone-500">
          Mehrere auf einmal möglich. Dieselbe Datei zweimal legt keinen zweiten
          Beleg an — der Prüfsummen-Vergleich erkennt sie wieder.
        </p>
        <input
          id="beleg"
          ref={dateiFeld}
          type="file"
          accept="application/pdf,image/jpeg,image/png"
          multiple
          onChange={dateienWaehlen}
          disabled={hochladen}
          className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm file:mr-3 file:rounded file:border-0 file:bg-stone-100 file:px-3 file:py-1 file:text-sm dark:border-stone-700 dark:bg-stone-900 dark:file:bg-stone-800"
        />
        {hochladen && fortschritt && (
          <div className="mt-3">
            <div className="flex items-center justify-between gap-3 text-xs text-stone-600 dark:text-stone-400">
              <p role="status" className="zahlen">
                Wird eingelesen … {fortschritt.erledigt} von {fortschritt.gesamt}
              </p>
              <button
                type="button"
                onClick={() => {
                  abbrechen.current = true;
                }}
                className="underline underline-offset-4 hover:text-teal-700"
              >
                Abbrechen
              </button>
            </div>
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={fortschritt.gesamt}
              aria-valuenow={fortschritt.erledigt}
              className="mt-1 h-1.5 w-full overflow-hidden rounded bg-stone-200 dark:bg-stone-800"
            >
              <div
                className="h-full bg-teal-700 transition-[width]"
                style={{ width: `${(100 * fortschritt.erledigt) / fortschritt.gesamt}%` }}
              />
            </div>
          </div>
        )}
        {fehlgeschlagen.length > 0 && (
          <ul className="mt-3 flex flex-col gap-1 text-xs text-red-800 dark:text-red-300">
            {fehlgeschlagen.map((f) => (
              <li key={f.name} className="break-all">
                <span className="font-medium">{f.name}</span>: {f.grund}
              </li>
            ))}
          </ul>
        )}
      </section>

      {laedt ? (
        <p className="text-sm text-stone-500">Wird geladen …</p>
      ) : belege.length === 0 ? (
        <p className="text-sm text-stone-500">
          Noch keine Belege. Lade oben deine erste Rechnung hoch.
        </p>
      ) : (
        <>
          <div className="mb-4 flex items-center justify-end gap-2 text-sm">
            <label htmlFor="ordnung" className="text-stone-500">
              Sortieren
            </label>
            <select
              id="ordnung"
              value={ordnung}
              onChange={(e) => setOrdnung(e.target.value as Ordnung)}
              className="rounded-md border border-stone-300 bg-white px-2 py-1 dark:border-stone-700 dark:bg-stone-900"
            >
              {ORDNUNGEN.map((o) => (
                <option key={o.wert} value={o.wert}>
                  {o.text}
                </option>
              ))}
            </select>
          </div>
          <section className="mb-8">
            <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
              Noch nicht erledigt{offen.length ? ` · ${offen.length}` : ""}
            </h2>
            {offen.length === 0 ? (
              <p className="text-sm text-stone-500">
                Alle Belege sind gebucht oder zugeordnet.
              </p>
            ) : (
              <ul className="flex flex-col gap-3">
                {offen.map((b) => (
                  <Belegkarte
                    key={b.id}
                    b={b}
                    nachlesen={nachlesen}
                    wegraeumen={wegraeumen}
                    ziele={ziele}
                    zuordnen={zuordnen}
                  />
                ))}
              </ul>
            )}
          </section>

          {zugeordnet.length > 0 && (
            <section className="mb-8">
              <h2 className="mb-1 text-sm font-semibold uppercase tracking-wider text-stone-500">
                Der Einkommensteuer zugeordnet · {zugeordnet.length}
              </h2>
              <p className="mb-2 text-xs text-stone-500">
                Private Belege, die nicht gebucht werden, aber in der Erklärung
                zählen. Die Summen stehen unter{" "}
                <Link href="/einkommensteuer" className="underline underline-offset-2">
                  Einkommensteuer
                </Link>
                .
              </p>
              <ul className="flex flex-col gap-3 opacity-90">
                {zugeordnet.map((b) => (
                  <Belegkarte
                    key={b.id}
                    b={b}
                    nachlesen={nachlesen}
                    ziele={ziele}
                    zuordnungZuruecknehmen={zuordnungZuruecknehmen}
                  />
                ))}
              </ul>
            </section>
          )}

          {gebucht.length > 0 && (
            <section>
              <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
                Bereits gebucht · {gebucht.length}
              </h2>
              <ul className="flex flex-col gap-3 opacity-75">
                {gebucht.map((b) => (
                  <Belegkarte key={b.id} b={b} nachlesen={nachlesen} />
                ))}
              </ul>
            </section>
          )}

          {aussortiert.length > 0 && (
            <details className="mt-8">
              <summary className="mb-2 cursor-pointer text-sm font-semibold uppercase tracking-wider text-stone-500">
                Aussortiert · {aussortiert.length}
              </summary>
              <p className="mb-2 text-xs text-stone-500">
                Die Dateien bleiben erhalten. Ein aussortiertes Rezept lässt sich hier
                direkt über „Zur Einkommensteuer“ als Nachweis an die Quittung hängen;
                es verlässt damit „Aussortiert“.
              </p>
              <ul className="flex flex-col gap-3 opacity-75">
                {aussortiert.map((b) => (
                  <Belegkarte
                    key={b.id}
                    b={b}
                    nachlesen={nachlesen}
                    zurueckholen={zurueckholen}
                    ziele={ziele}
                    zuordnen={zuordnen}
                  />
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </div>
  );
}

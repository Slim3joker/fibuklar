"use client";

import { useEffect, useRef, useState } from "react";

import { api, type BelegEintrag, type BelegFund, type EstPosten, type EstZiel } from "@/lib/api";
import { zeigeBetrag } from "@/lib/beleg";

/**
 * Einen privaten Beleg der Einkommensteuer zuordnen — im Belegeingang und
 * beim Aussortieren in der Schnellbuchung (ESTZU-01). Eine Kopie je Seite
 * würde auseinanderlaufen.
 */
function sicher(f: BelegFund | undefined): string | null {
  return f?.zustand === "GELESEN" && f.wert ? f.wert : null;
}

/** Legt die Zuordnung an. Zurück kommt, was sich zurücknehmen lässt. */
export async function estZuordnen(
  belegId: string,
  z: Zuordnung,
): Promise<{ art: "POSTEN" | "NACHWEIS"; id: string }> {
  if (z.art === "NACHWEIS") {
    const r = await api.estNachweisAnlegen({
      jahr: z.jahr,
      ziel: z.ziel,
      bezeichnung: z.bezeichnung,
      beleg_id: belegId,
      posten_id: z.posten_id,
    });
    return { art: "NACHWEIS", id: r.id };
  }
  const r = await api.estPostenZuordnen({
    jahr: z.jahr,
    ziel: z.ziel,
    bezeichnung: z.bezeichnung,
    betrag: z.betrag,
    beleg_id: belegId,
  });
  return { art: "POSTEN", id: r.id };
}

/** Nimmt eine Zuordnung zurück; der Beleg steht danach wieder im Eingang. */
export async function estZuruecknehmen(z: { art: "POSTEN" | "NACHWEIS"; id: string }) {
  if (z.art === "NACHWEIS") await api.estNachweisZuruecknehmen(z.id);
  else await api.estPostenZuruecknehmen(z.id);
}

export type Zuordnung = {
  /** Ausgabe mit Betrag oder Nachweis ohne (Rezept, Bescheinigung). */
  art: "POSTEN" | "NACHWEIS";
  jahr: number;
  ziel: string;
  bezeichnung: string;
  betrag: string;
  /** Nur beim Nachweis: die Ausgabe, an der er hängt. */
  posten_id: string | null;
};

/**
 * Einen privaten Beleg der Einkommensteuer zuordnen.
 *
 * Vorbelegt wird nur, was sicher gelesen ist: Betrag und das Jahr des
 * Belegdatums. Maßgeblich ist das Jahr der Zahlung (§ 11 Abs. 2 EStG) — bei
 * einer Rechnung vom Dezember, die im Januar bezahlt wurde, ist es das
 * Folgejahr, deshalb bleibt das Feld änderbar.
 *
 * Ein Beleg kann auch ein NACHWEIS ohne Betrag sein — das Rezept zur
 * Apothekenquittung (§ 64 Abs. 1 EStDV). Dann fällt der Betrag weg, und
 * gefragt wird, an welcher Ausgabe desselben Jahres und derselben Art er hängt.
 */
export function ZuordnenFeld({
  b,
  ziele,
  ausfuehren,
  abbrechen,
  gross = false,
}: {
  b: BelegEintrag;
  ziele: EstZiel[];
  ausfuehren: (z: Zuordnung) => Promise<void>;
  abbrechen: () => void;
  /** Schnellbuchung: Schrift mindestens 14 px (SCHNELL-01). */
  gross?: boolean;
}) {
  const klein = gross ? "text-sm" : "text-xs";
  const l = b.lesart;
  const datum = sicher(l?.belegdatum);
  // Aussortiert mit einem Grund wie „Rezept“: Das ist ein Nachweis, meist zu
  // Krankheitskosten. Vorgewählt, nicht festgelegt — alles bleibt änderbar.
  const alsNachweis = /rezept|verordnung|bescheinigung|attest|nachweis/i.test(
    b.verworfen_grund ?? "",
  );
  const [ziel, setZiel] = useState(
    (alsNachweis && ziele.find((z) => z.schluessel === "AUSSERGEWOEHNLICHE_BELASTUNGEN")?.schluessel) ||
      (ziele[0]?.schluessel ?? ""),
  );
  const [jahr, setJahr] = useState(
    datum ? Number(datum.slice(0, 4)) : new Date().getFullYear(),
  );
  const [betrag, setBetrag] = useState(() => {
    const gelesen = sicher(l?.betrag_brutto);
    return gelesen ? zeigeBetrag(gelesen) : "";
  });
  const [bezeichnung, setBezeichnung] = useState(alsNachweis ? (b.verworfen_grund ?? "") : "");
  const [laeuft, setLaeuft] = useState(false);
  const gewaehlt = ziele.find((z) => z.schluessel === ziel);
  const [art, setArt] = useState<"POSTEN" | "NACHWEIS">(alsNachweis ? "NACHWEIS" : "POSTEN");
  const nachweis = art === "NACHWEIS";
  // Die Ausgaben, an die ein Nachweis gehängt werden kann: dasselbe Jahr.
  const [ausgaben, setAusgaben] = useState<EstPosten[]>([]);
  const [postenId, setPostenId] = useState("");
  useEffect(() => {
    if (!nachweis) return;
    let abgebrochen = false;
    api
      .estSammlung(jahr)
      .then((d) => {
        if (!abgebrochen) setAusgaben(d.posten);
      })
      .catch(() => undefined);
    return () => {
      abgebrochen = true;
    };
  }, [nachweis, jahr]);
  const passend = ausgaben.filter((p) => p.ziel === ziel);

  // Ist der Beleg noch nicht gelesen, liest ihn das Feld selbst — über
  // denselben Weg wie die Buchungsmaske (`/beleg/{id}/vorschlag`, mit
  // Texterkennung für Fotos und Scans). Eingetragen wird nur sicher
  // Gelesenes und nur, solange niemand das Feld selbst angefasst hat.
  const betragBeruehrt = useRef(false);
  const jahrBeruehrt = useRef(false);
  const schonGelesen = Boolean(sicher(l?.betrag_brutto) && datum);
  const [liest, setLiest] = useState(!schonGelesen);
  useEffect(() => {
    if (schonGelesen) return;
    let abgebrochen = false;
    api
      .belegVorschlag(b.id)
      .then((v) => {
        if (abgebrochen) return;
        const gelesen = v.beleg.lesart;
        const betragNeu = sicher(gelesen?.betrag_brutto);
        if (betragNeu && !betragBeruehrt.current) {
          setBetrag((alt) => alt || zeigeBetrag(betragNeu));
        }
        const datumNeu = sicher(gelesen?.belegdatum);
        if (datumNeu && !jahrBeruehrt.current) {
          setJahr(Number(datumNeu.slice(0, 4)));
        }
      })
      // Nicht lesbar ist kein Fehler: Dann wird eben getippt.
      .catch(() => undefined)
      .finally(() => {
        if (!abgebrochen) setLiest(false);
      });
    return () => {
      abgebrochen = true;
    };
  }, [b.id, schonGelesen]);
  const vollstaendig = ziel && (nachweis || betrag.trim()) && bezeichnung.trim();

  return (
    <form
      className={`mt-3 rounded border border-teal-200 bg-teal-50 p-3 ${gross ? "text-base" : "text-sm"} dark:border-teal-900 dark:bg-teal-950`}
      onSubmit={async (e) => {
        e.preventDefault();
        if (!vollstaendig) return;
        setLaeuft(true);
        try {
          await ausfuehren({
            art,
            jahr,
            ziel,
            bezeichnung: bezeichnung.trim(),
            betrag: betrag.trim(),
            posten_id:
              nachweis && passend.some((p) => p.id === postenId) ? postenId : null,
          });
        } finally {
          setLaeuft(false);
        }
      }}
    >
      <p className={`mb-3 ${klein} text-stone-700 dark:text-stone-300`}>
        Für Privates, das in der Einkommensteuererklärung zählt. Der Beleg wird
        nicht gebucht und berührt den Gewinn nicht — er kommt in die Sammlung
        des Jahres und steht auf der Seite „Einkommensteuer“.
      </p>
      <fieldset className={`mb-3 flex flex-wrap gap-x-5 gap-y-1 ${klein}`}>
        <legend className="sr-only">Art des Belegs</legend>
        <label className="flex items-center gap-1.5">
          <input
            type="radio"
            name={`art-${b.id}`}
            checked={!nachweis}
            onChange={() => setArt("POSTEN")}
          />
          Eine Ausgabe mit Betrag
        </label>
        <label className="flex items-center gap-1.5">
          <input
            type="radio"
            name={`art-${b.id}`}
            checked={nachweis}
            onChange={() => setArt("NACHWEIS")}
          />
          Ein Nachweis ohne Betrag (z. B. Rezept, ärztliche Bescheinigung)
        </label>
      </fieldset>
      <div
        className={`grid gap-3 ${nachweis ? "sm:grid-cols-[1fr_6rem]" : "sm:grid-cols-[1fr_6rem_8rem]"}`}
      >
        <label className={`block ${klein} font-medium`}>
          Wohin gehört er?
          <select
            value={ziel}
            onChange={(e) => setZiel(e.target.value)}
            className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1 font-normal dark:border-stone-700 dark:bg-stone-900"
          >
            {ziele.map((z) => (
              <option key={z.schluessel} value={z.schluessel}>
                {z.bezeichnung}
              </option>
            ))}
          </select>
        </label>
        <label className={`block ${klein} font-medium`}>
          Jahr
          <input
            type="number"
            value={jahr}
            min={2000}
            max={2100}
            onChange={(e) => {
              jahrBeruehrt.current = true;
              setJahr(Number(e.target.value));
            }}
            className="zahlen mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1 font-normal dark:border-stone-700 dark:bg-stone-900"
          />
        </label>
        {!nachweis && (
        <label className={`block ${klein} font-medium`}>
          Betrag in €
          <input
            inputMode="decimal"
            value={betrag}
            onChange={(e) => {
              betragBeruehrt.current = true;
              setBetrag(e.target.value);
            }}
            placeholder={liest ? "wird gelesen …" : "0,00"}
            className="zahlen mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1 text-right font-normal dark:border-stone-700 dark:bg-stone-900"
          />
        </label>
        )}
      </div>
      {nachweis && (
        <label className={`mt-3 block ${klein} font-medium`}>
          Gehört zu welcher Ausgabe?
          <select
            value={passend.some((p) => p.id === postenId) ? postenId : ""}
            onChange={(e) => setPostenId(e.target.value)}
            className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1 font-normal dark:border-stone-700 dark:bg-stone-900"
          >
            <option value="">— noch keiner (die Ausgabe kommt später) —</option>
            {passend.map((p) => (
              <option key={p.id} value={p.id}>
                {p.bezeichnung} · {zeigeBetrag(p.betrag)} €
              </option>
            ))}
          </select>
          <span className="mt-1 block font-normal text-stone-600 dark:text-stone-400">
            Zur Auswahl stehen die Ausgaben aus {jahr}, die schon als „
            {gewaehlt?.bezeichnung ?? "diese Art"}“ zugeordnet sind.
          </span>
        </label>
      )}
      {gewaehlt && (
        <p className={`mt-2 ${klein} text-stone-600 dark:text-stone-400`}>
          <span className="font-medium">{gewaehlt.fundstelle}.</span>{" "}
          {gewaehlt.erlaeuterung}
        </p>
      )}
      <label className={`mt-3 block ${klein} font-medium`}>
        Was ist das?
        <input
          autoFocus
          value={bezeichnung}
          maxLength={300}
          onChange={(e) => setBezeichnung(e.target.value)}
          placeholder={nachweis ? "z. B. Rezept Dr. Muster" : "z. B. Fachbuch für die Ausbildung"}
          className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1 font-normal dark:border-stone-700 dark:bg-stone-900"
        />
      </label>
      <p className={`mt-2 ${klein} text-stone-600 dark:text-stone-400`}>
        {nachweis
          ? "Für Krankheitskosten verlangt § 64 Abs. 1 EStDV einen Nachweis — bei Arznei-, Heil- und Hilfsmitteln die Verordnung eines Arztes oder Heilpraktikers. Der Nachweis zählt nicht in die Summe; er belegt die Ausgabe, an der er hängt."
          : "Das Jahr ist das der Zahlung (§ 11 Abs. 2 EStG). Gesammelt wird der gezahlte Betrag; ob und wie weit er abziehbar ist, prüft FibuKlar nicht."}
      </p>
      <div className="mt-2 flex gap-3">
        <button
          type="submit"
          disabled={!vollstaendig || laeuft}
          className="rounded-md bg-teal-700 px-3 py-1 font-medium text-white hover:bg-teal-800 disabled:opacity-50"
        >
          {nachweis ? "Als Nachweis zuordnen" : "Der Einkommensteuer zuordnen"}
        </button>
        <button type="button" onClick={abbrechen} className="underline underline-offset-4">
          Abbrechen
        </button>
      </div>
    </form>
  );
}

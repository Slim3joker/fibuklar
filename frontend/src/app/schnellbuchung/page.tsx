"use client";

import Link from "next/link";
import { memo, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import {
  ApiFehler,
  api,
  type BelegBuchungsvorschlag,
  type BelegEintrag,
  type BelegFund,
  type BuchungsZeile,
  type Doppelgruppe,
  type EstZiel,
  type Kategorie,
  type KontoVorschlag,
  type SteuerschluesselEintrag,
  type Vorschau,
} from "@/lib/api";
import { alsCent, ausCent } from "@/lib/betrag";
import { buchenZiel, fremdVom, zeigeBetrag } from "@/lib/beleg";
import {
  FremdwaehrungFeld,
  FremdwaehrungKnopf,
  notizAnhaengen,
  type FremdVorgabe,
} from "@/components/waehrungsrechner";
import { KontoFeld } from "@/components/kontofeld";
import {
  ZuordnenFeld,
  estZuordnen,
  estZuruecknehmen,
  type Zuordnung,
} from "@/components/est-zuordnen";
import { Knopf, Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

/**
 * Schnellbuchung — viele Belege untereinander prüfen und buchen.
 *
 * Der Belegeingang führt von jedem Beleg einzeln in die Buchungsmaske. Wer
 * dreißig Belege hat, will sie nebeneinander sehen: Konto an Gegenkonto,
 * Betrag, Umsatzsteuer, Datum und Text, und mit einem Klick buchen, aussortieren
 * oder ins Einzelfenster gehen.
 *
 * Vier Entscheidungen, die diese Seite tragen:
 *
 * 1. **Es gibt keinen zweiten Buchungsweg.** Jede Zeile bucht über dieselbe
 *    Schnittstelle wie die Buchungsmaske, mit denselben Prüfungen. Vor dem
 *    Buchen holt jede Zeile die Vorschau des Servers: Der Buchungssatz, den
 *    sie zeigt, ist der, der gebucht wird, samt den Warnungen des Servers
 *    (zum Beispiel Aktivierungspflicht). Eine Buchung ist unveränderbar —
 *    eine Warnung erst danach zu lesen, hieße stornieren.
 *
 * 2. **„Bereit" ist eng gefasst.** Bereit ist eine Zeile nur, wenn Betrag und
 *    Datum sicher gelesen sind, das Konto aus früheren Buchungen desselben
 *    Ausstellers stammt (und alle früheren auf dasselbe Konto liefen), der
 *    Satz zum Beleg passt, der Server nichts anmerkt und kein Doppel droht.
 *    Alles andere ist „prüfen" und sagt in Klartext, warum. Wer eine Zeile
 *    selbst ausfüllt oder ändert, bestätigt damit das Unsichere (Vermutung,
 *    abweichender Satz) — Fehlendes und Warnungen des Servers bleiben sichtbar.
 *
 * 3. **Der Sammelknopf bucht nur Bereites, und erst nach einer Zusammenfassung.**
 *    Wer eine Liste im Takt bestätigt, übersieht den einen falschen Eintrag.
 *    Deshalb stehen vor dem Buchen Anzahl und Summe da.
 *
 * 4. **Aussortiert wird, nichts gelöscht.** Der Beleg verlässt den Eingang, die
 *    Datei bleibt im Archiv (§ 147 AO). Der Grund ist Pflicht.
 */

// ---------------------------------------------------------------------------
// Typen
// ---------------------------------------------------------------------------
type Entwurf = {
  konto: string;
  kontoName: string;
  seite: "S" | "H";
  gegenkonto: string;
  gegenName: string;
  /** So, wie es im Feld steht (deutsche Schreibweise). */
  betrag: string;
  /** ISO. Gilt als Belegdatum und als Datum der Buchung (wie in der Maske). */
  datum: string;
  /** "" = keine Steuer, "19.00" = Satz, "key:94" = von Hand gewählter Schlüssel. */
  satz: string;
  text: string;
};

type Quelle = "HISTORIE" | "VERMUTUNG" | "KEINE";

type Zeile = {
  beleg: BelegEintrag;
  geladen: boolean;
  quelle: Quelle;
  /** Wie viele frühere Buchungen desselben Ausstellers auf dieses Konto liefen. */
  historie: { treffer: number; von: number; merkmal: string; text: string; am: string } | null;
  vermutungHinweis: string | null;
  /** Nennt der Beleg genau einen Steuersatz, steht er hier. */
  belegSatz: string | null;
  reverseCharge: boolean;
  /** Der Beleg nennt sicher eine fremde Währung: Betrag und Währung von dort.
   *  Der Euro-Betrag bleibt dann leer, bis umgerechnet ist (WAEHRUNG-02). */
  fremd: FremdVorgabe | null;
  entwurf: Entwurf;
  /** Der Nutzer hat selbst etwas eingetragen oder geändert. */
  bestaetigt: boolean;
  /** „Trotzdem buchen" bei einem möglichen Doppel. */
  doppelOk: boolean;
  vorschau: Vorschau | null;
  vorschauFehler: string;
  /** false, solange nach einer Änderung noch gerechnet wird. */
  vorschauAktuell: boolean;
  bucht: boolean;
  markiert: boolean;
  fehler: string;
  fertig: null | {
    art: "GEBUCHT" | "AUSSORTIERT" | "EINKOMMENSTEUER";
    text: string;
    warnungen: string[];
    /** Nur bei EINKOMMENSTEUER: was sich zurücknehmen lässt (ESTZU-01). */
    zuordnung?: { art: "POSTEN" | "NACHWEIS"; id: string };
  };
};

type Status = "laedt" | "bereit" | "pruefen" | "doppelt" | "erledigt";
type Bewertung = { status: Status; gruende: string[] };

type Kontext = {
  saetze: string[];
  kleinunternehmer: boolean;
  bank: { konto: string; name: string };
  zahlungswege: Kategorie[];
  schluessel: SteuerschluesselEintrag[];
  /** Wohin Privates in der Einkommensteuer gehören kann; leer, wenn nicht geladen. */
  ziele: EstZiel[];
};

type Filter = "alle" | "bereit" | "pruefen" | "doppelt" | "erledigt";
type Ordnung = "bereit" | "alt" | "neu" | "betrag" | "name";

const SONDERFALL = "key:";
/** Der Regelsatz, § 12 Abs. 1 UStG — nur als Vorbelegung, wo nichts bekannt ist. */
const REGELSATZ = 19;

const GRUENDE = [
  "Privat, nicht betrieblich",
  "Doppelt: Rechnung und Quittung desselben Vorgangs",
  "Doppelt: gleicher Beleg zweimal abgelegt",
];
const GRUND_ANDERER = "Anderer Grund …";
/** So lange zeigt die Seite, was die Doppel-Erkennung von selbst weggelegt hat. */
const AUTOMATISCH_ZEIGEN_TAGE = 14;

// ---------------------------------------------------------------------------
// Kleine Helfer
// ---------------------------------------------------------------------------
function sicher(f: BelegFund | undefined): string | null {
  return f?.zustand === "GELESEN" && f.wert ? f.wert : null;
}

function deDatum(iso: string): string {
  const [j, m, t] = iso.split("-");
  return t && m && j ? `${t}.${m}.${j}` : iso;
}

/** „1.234" ohne Komma ist tausendzweihundertvierunddreißig, nicht 1,234. */
function betragNormal(text: string): string {
  const roh = text.trim().replace(/[\s€]/g, "");
  return !roh.includes(",") && /^\d{1,3}(\.\d{3})+$/.test(roh) ? roh.replace(/\./g, "") : roh;
}

function centVon(text: string): number {
  return alsCent(betragNormal(text));
}

function euro(cent: number): string {
  return ausCent(cent).replace(/\B(?=(\d{3})+(?!\d))/g, ".") + " €";
}

/** Die Steuerwahl zu dem, was beim letzten Mal an diesem Konto stand. */
function steuerwahlAus(steuer: KontoVorschlag["steuer"]): string {
  if (steuer.art === "SATZ") return steuer.satz;
  if (steuer.art === "SCHLUESSEL") return SONDERFALL + steuer.schluessel;
  return "";
}

function satzText(satz: string, schluessel: SteuerschluesselEintrag[]): string {
  if (!satz) return "keine Steuer";
  if (satz.startsWith(SONDERFALL)) {
    const nr = satz.slice(SONDERFALL.length);
    const eintrag = schluessel.find((s) => s.schluessel === nr);
    return `Schlüssel ${nr}${eintrag ? ` · ${eintrag.bezeichnung}` : ""}`;
  }
  return `${Number(satz)} %`;
}

/** Kurz genug für das Auswahlfeld; die lange Fassung steht darunter und im Tooltip. */
function satzKurz(satz: string): string {
  if (!satz) return "keine";
  if (satz.startsWith(SONDERFALL)) return `Schlüssel ${satz.slice(SONDERFALL.length)}`;
  return `${Number(satz)} %`;
}

/** Der Satz, wie ihn die Auswahl kennt — sonst zeigte sie „keine" an. */
function auswahlSatz(satz: string, saetze: string[]): string {
  if (!satz || satz.startsWith(SONDERFALL)) return satz;
  return saetze.find((x) => Number(x) === Number(satz)) ?? satz;
}

function titelVon(b: BelegEintrag): string {
  return b.dateiname?.trim() || `Beleg ${b.hash_kurz}`;
}

function textAusDateiname(b: BelegEintrag): string {
  return (b.dateiname ?? "").replace(/\.[A-Za-z0-9]{2,4}$/, "").trim();
}

/** Was an Vorschau und Buchung geht — an EINER Stelle, damit nie etwas
 *  gebucht wird, das die Vorschau nicht gezeigt hat. */
function nutzlast(e: Entwurf): BuchungsZeile[] | null {
  const cent = centVon(e.betrag);
  if (!e.konto.trim() || !e.gegenkonto.trim() || cent <= 0) return null;
  const betrag = ausCent(cent);
  const erste: BuchungsZeile = { konto: e.konto.trim(), soll_haben: e.seite, betrag };
  if (e.satz.startsWith(SONDERFALL)) erste.steuerschluessel = e.satz.slice(SONDERFALL.length) || null;
  else if (e.satz) erste.steuersatz = e.satz;
  return [
    erste,
    { konto: e.gegenkonto.trim(), soll_haben: e.seite === "S" ? "H" : "S", betrag },
  ];
}

function leereZeile(b: BelegEintrag): Zeile {
  return {
    beleg: b,
    geladen: false,
    quelle: "KEINE",
    historie: null,
    vermutungHinweis: null,
    belegSatz: null,
    reverseCharge: false,
    fremd: null,
    entwurf: {
      konto: "", kontoName: "", seite: "S", gegenkonto: "", gegenName: "",
      betrag: "", datum: "", satz: "", text: "",
    },
    bestaetigt: false,
    doppelOk: false,
    vorschau: null,
    vorschauFehler: "",
    vorschauAktuell: false,
    bucht: false,
    markiert: false,
    fehler: "",
    fertig: null,
  };
}

/** Trägt Lesart und Kontovorschlag in die Zeile ein. Nur sicher Gelesenes. */
function fuelleAus(z: Zeile, v: BelegBuchungsvorschlag | null, k: Kontext): Zeile {
  const beleg = v?.beleg ?? z.beleg;
  const l = beleg.lesart;
  const betrag = sicher(l?.betrag_brutto);
  const datum = sicher(l?.belegdatum);
  const reverseCharge = Boolean(l?.reverse_charge);
  const fremd = fremdVom(l);

  // Nennt der gelesene Beleg genau EINEN Steuersatz, ist das der bessere
  // Anhaltspunkt als „üblich". Zwei Sätze heißen: aufteilen — dann nichts ableiten.
  let belegSatz: string | null = null;
  if (l?.status === "GELESEN" && !reverseCharge) {
    const genannt = l.steuersaetze.filter((x) => Number(x) > 0);
    if (genannt.length === 1) {
      belegSatz = k.saetze.find((x) => Number(x) === Number(genannt[0])) ?? null;
    }
  }
  const vorbelegterSatz = k.kleinunternehmer
    ? ""
    : reverseCharge
      ? ""
      : (belegSatz ?? k.saetze.find((x) => Number(x) === REGELSATZ) ?? "");

  const entwurf: Entwurf = {
    konto: "",
    kontoName: "",
    seite: "S",
    gegenkonto: k.bank.konto,
    gegenName: k.bank.name,
    // Ein Betrag in Dollar ist kein Euro-Betrag: Er wartet in der Umrechnung.
    betrag: betrag && !fremd ? zeigeBetrag(betrag) : "",
    datum: datum ?? "",
    satz: vorbelegterSatz,
    text: textAusDateiname(beleg),
  };
  let quelle: Quelle = "KEINE";
  let historie: Zeile["historie"] = null;
  let vermutungHinweis: string | null = null;

  if (v?.konto) {
    quelle = "HISTORIE";
    entwurf.konto = v.konto.konto;
    entwurf.kontoName = v.konto.konto_bezeichnung;
    entwurf.seite = v.konto.seite;
    entwurf.gegenkonto = v.konto.gegenkonto;
    entwurf.gegenName = v.konto.gegenkonto_bezeichnung;
    entwurf.satz = k.kleinunternehmer ? "" : auswahlSatz(steuerwahlAus(v.konto.steuer), k.saetze);
    entwurf.text = v.konto.zuletzt_text || entwurf.text;
    historie = {
      treffer: v.konto.treffer,
      von: v.konto.von,
      merkmal: v.konto.merkmal,
      text: v.konto.zuletzt_text,
      am: v.konto.zuletzt_am,
    };
  } else if (v?.vermutung) {
    quelle = "VERMUTUNG";
    entwurf.konto = v.vermutung.konto;
    entwurf.kontoName = v.vermutung.konto_bezeichnung;
    vermutungHinweis = `Konto nur vermutet (${v.vermutung.kategorie}) — auf dem Beleg steht „${v.vermutung.stichworte.join("“, „")}“`;
  }

  return {
    ...z,
    beleg,
    geladen: true,
    quelle,
    historie,
    vermutungHinweis,
    belegSatz,
    reverseCharge,
    fremd,
    entwurf,
  };
}

type DoppelInfo = { text: string };

/** Die Gründe, aus denen eine Zeile (noch) nicht bereit ist. */
function bewerte(z: Zeile, doppel: DoppelInfo | null, kleinunternehmer: boolean): Bewertung {
  if (z.fertig) return { status: "erledigt", gruende: [] };
  if (!z.geladen) return { status: "laedt", gruende: [] };

  const e = z.entwurf;
  const g: string[] = [];

  // Pflichtangaben: Fehlendes lässt sich nur durch Eintragen beheben.
  const betragFehlt = centVon(e.betrag) <= 0;
  if (betragFehlt && z.fremd) {
    g.push(
      `Der Beleg ist in ${z.fremd.waehrung} — den Betrag mit „$ £ Fr.“ in Euro umrechnen`,
    );
  } else if (betragFehlt) {
    g.push("Der Betrag fehlt — auf dem Beleg nicht sicher gelesen");
  }
  if (!e.datum) g.push("Das Belegdatum fehlt — auf dem Beleg nicht sicher gelesen");
  if (!e.konto.trim()) g.push("Es ist noch kein Konto gewählt");
  if (!e.gegenkonto.trim()) g.push("Es ist noch kein Gegenkonto gewählt");
  if (!e.text.trim()) g.push("Der Buchungstext fehlt");

  // Unsicheres, das der Nutzer mit einer eigenen Eingabe bestätigt.
  if (!z.bestaetigt) {
    if (z.quelle === "VERMUTUNG" && z.vermutungHinweis) g.push(z.vermutungHinweis);
    if (z.quelle === "HISTORIE" && z.historie && z.historie.treffer < z.historie.von) {
      g.push(
        `Frühere Buchungen dieses Ausstellers liefen nicht alle auf dieses Konto (${z.historie.treffer} von ${z.historie.von})`,
      );
    }
    const gewaehlt = e.satz && !e.satz.startsWith(SONDERFALL) ? Number(e.satz) : null;
    if (z.belegSatz && gewaehlt !== null && gewaehlt !== Number(z.belegSatz)) {
      g.push(`Der Beleg nennt ${Number(z.belegSatz)} % Umsatzsteuer, gewählt sind ${gewaehlt} %`);
    }
    if (z.belegSatz && !e.satz && !kleinunternehmer) {
      g.push(`Der Beleg nennt ${Number(z.belegSatz)} % Umsatzsteuer, gewählt ist keine`);
    }
    if (z.reverseCharge && z.quelle !== "HISTORIE") {
      g.push("Der Beleg nennt Reverse Charge (§ 13b UStG) — Steuer bitte prüfen");
    }
  }

  // Die Vorschau des Servers: derselbe Weg wie die Buchung.
  const kannRechnen = nutzlast(e) !== null && Boolean(e.datum);
  if (kannRechnen) {
    if (z.vorschauFehler) {
      g.push(z.vorschauFehler);
    } else if (!z.vorschau || !z.vorschauAktuell) {
      return { status: "laedt", gruende: [] };
    } else {
      if (!z.vorschau.ausgeglichen) g.push("Der Buchungssatz geht nicht auf");
      for (const w of z.vorschau.warnungen) g.push(w);
    }
  }

  if (doppel && !z.doppelOk) return { status: "doppelt", gruende: [doppel.text, ...g] };
  return { status: g.length ? "pruefen" : "bereit", gruende: g };
}

/** Eine Aufgabe nach der anderen, aber mehrere gleichzeitig. */
async function mitWenigenGleichzeitig<T>(
  eintraege: T[],
  anzahl: number,
  arbeit: (x: T) => Promise<void>,
  abbruch: () => boolean,
): Promise<void> {
  let i = 0;
  const arbeiter = Array.from({ length: Math.min(anzahl, eintraege.length) }, async () => {
    while (i < eintraege.length && !abbruch()) {
      const x = eintraege[i++];
      await arbeit(x);
    }
  });
  await Promise.all(arbeiter);
}

// ---------------------------------------------------------------------------
// Darstellung
// ---------------------------------------------------------------------------
const feldKlasse =
  "w-full min-w-0 rounded-md border border-stone-400 bg-white px-3 py-2 text-base text-stone-900 shadow-sm " +
  "placeholder:text-stone-600 dark:border-stone-500 dark:bg-stone-950 dark:text-stone-100 dark:placeholder:text-stone-400";
const beschriftung = "text-sm font-medium text-stone-800 dark:text-stone-200";
const knopfZweit =
  "rounded-md border border-stone-400 bg-white px-3 py-2 text-sm font-medium text-stone-900 " +
  "hover:bg-stone-100 disabled:cursor-not-allowed disabled:opacity-60 " +
  "dark:border-stone-500 dark:bg-stone-900 dark:text-stone-100 dark:hover:bg-stone-800";

const MARKEN: Record<Status, { text: string; klasse: string }> = {
  laedt: {
    text: "wird geprüft …",
    klasse: "bg-stone-200 text-stone-900 dark:bg-stone-700 dark:text-stone-100",
  },
  bereit: {
    text: "bereit",
    klasse: "bg-teal-100 text-teal-950 dark:bg-teal-900 dark:text-teal-50",
  },
  pruefen: {
    text: "bitte prüfen",
    klasse: "bg-amber-100 text-amber-950 dark:bg-amber-900 dark:text-amber-50",
  },
  doppelt: {
    text: "doppelt?",
    klasse: "bg-amber-100 text-amber-950 dark:bg-amber-900 dark:text-amber-50",
  },
  erledigt: {
    text: "erledigt",
    klasse: "bg-stone-200 text-stone-900 dark:bg-stone-700 dark:text-stone-100",
  },
};

function Marke({ status }: { status: Status }) {
  const m = MARKEN[status];
  return (
    <span className={`shrink-0 rounded-md px-2.5 py-1 text-sm font-medium ${m.klasse}`}>
      {m.text}
    </span>
  );
}

const RAND: Record<Status, string> = {
  laedt: "border-stone-300 dark:border-stone-700",
  bereit: "border-teal-700 dark:border-teal-500",
  pruefen: "border-amber-600 dark:border-amber-500",
  doppelt: "border-amber-600 dark:border-amber-500",
  erledigt: "border-stone-300 dark:border-stone-700",
};

/** Der Buchungssatz, den der Server vorrechnet — so steht fest, wo was hingeht. */
function Buchungssatz({ z }: { z: Zeile }) {
  if (!z.vorschau || !z.vorschauAktuell) {
    const fehlt = nutzlast(z.entwurf) === null || !z.entwurf.datum;
    return (
      <p className="text-sm text-stone-700 dark:text-stone-300">
        {z.vorschauFehler
          ? "Kein Buchungssatz möglich."
          : fehlt
            ? "Der Buchungssatz erscheint, sobald Konto, Betrag und Datum eingetragen sind."
            : "Der Buchungssatz wird berechnet …"}
      </p>
    );
  }
  return (
    <ul className="grid gap-x-4 gap-y-1 text-sm text-stone-900 dark:text-stone-100 sm:grid-cols-[auto_1fr_auto]">
      {z.vorschau.positionen.map((p) => (
        <li key={p.position_nr} className="contents">
          <span className="font-medium">{p.soll_haben === "S" ? "Soll" : "Haben"}</span>
          <span className="min-w-0 break-words">
            <span className="zahlen">{p.konto_nr}</span> {p.konto_bezeichnung}
            {p.steuersatz && !p.konto_bezeichnung.includes("%") ? ` (${Number(p.steuersatz)} %)` : ""}
          </span>
          <span className="zahlen text-right">{zeigeBetrag(p.betrag)} €</span>
        </li>
      ))}
    </ul>
  );
}

type KarteProps = {
  z: Zeile;
  bewertung: Bewertung;
  doppelText: string | null;
  kontext: Kontext;
  onAendern: (id: string, patch: Partial<Entwurf>) => void;
  onKontoBenennen: (id: string, feld: "konto" | "gegenkonto", nummer: string) => void;
  onBuchen: (id: string) => void;
  onAussortieren: (id: string, grund: string) => void;
  onEinkommensteuer: (id: string, z: Zuordnung) => Promise<boolean>;
  onMarkieren: (id: string, wert: boolean) => void;
  onTrotzdem: (id: string) => void;
  onZurueckholen: (id: string) => void;
};

const Karte = memo(function Karte({
  z,
  bewertung,
  doppelText,
  kontext,
  onAendern,
  onKontoBenennen,
  onBuchen,
  onAussortieren,
  onEinkommensteuer,
  onMarkieren,
  onTrotzdem,
  onZurueckholen,
}: KarteProps) {
  const id = z.beleg.id;
  const feldId = useId();
  const [wegOffen, setWegOffen] = useState(false);
  // Beim Aussortieren: weg aus der Steuer, oder privat in die Einkommensteuer.
  const [wegArt, setWegArt] = useState<"aussortieren" | "einkommensteuer">("aussortieren");
  // null = nie angefasst: Dann ist die Umrechnung offen, wenn der Beleg eine
  // fremde Währung nennt — die Lesart kommt oft erst nach dem ersten Zeichnen.
  const [fremdWahl, setFremdWahl] = useState<boolean | null>(null);
  const fremdOffen = fremdWahl ?? (Boolean(z.fremd) && centVon(z.entwurf.betrag) <= 0);
  const setFremdOffen = setFremdWahl;
  const [grund, setGrund] = useState(GRUENDE[0]);
  const [eigenerGrund, setEigenerGrund] = useState("");
  const e = z.entwurf;
  const status = bewertung.status;
  const endgueltigerGrund = grund === GRUND_ANDERER ? eigenerGrund.trim() : grund;

  // --- Erledigt: eine ruhige Zeile statt der ganzen Karte ---------------------
  if (z.fertig) {
    const gebucht = z.fertig.art === "GEBUCHT";
    const privat = z.fertig.art === "EINKOMMENSTEUER";
    return (
      <li className="rounded-lg border border-stone-300 bg-stone-100 p-3 dark:border-stone-700 dark:bg-stone-900">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className="min-w-0 break-words text-base text-stone-900 dark:text-stone-100">
            <span className="font-medium">
              {gebucht ? "Gebucht:" : privat ? "Der Einkommensteuer zugeordnet:" : "Aussortiert:"}
            </span>{" "}
            {z.fertig.text}
          </p>
          <span className="flex items-center gap-3 text-sm">
            {gebucht ? (
              <Link href="/journal" className="underline underline-offset-4">
                Im Journal ansehen
              </Link>
            ) : (
              <button type="button" onClick={() => onZurueckholen(id)} className="underline underline-offset-4">
                {privat ? "Zurücknehmen" : "Zurückholen"}
              </button>
            )}
          </span>
        </div>
        {z.fertig.warnungen.length > 0 && (
          <ul className="mt-2 list-disc pl-5 text-sm text-amber-950 dark:text-amber-100">
            {z.fertig.warnungen.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        )}
      </li>
    );
  }

  const seitenwort = (s: "S" | "H") => (s === "S" ? "Soll" : "Haben");
  const gegenSeite = e.seite === "S" ? "H" : "S";
  const wege = kontext.zahlungswege;
  const gegenImSatz = wege.some((w) => w.konto_nr === e.gegenkonto);
  const satzImSatz =
    e.satz === "" || kontext.saetze.includes(e.satz) || e.satz.startsWith(SONDERFALL);
  const kannBuchen =
    nutzlast(e) !== null && Boolean(e.datum) && Boolean(e.text.trim()) && !z.bucht;

  return (
    <li
      className={`rounded-lg border-2 bg-white p-4 dark:bg-stone-900 ${RAND[status]}`}
      aria-label={`Beleg ${titelVon(z.beleg)}, ${MARKEN[status].text}`}
    >
      {/* Kopf: Auswahl, Name, Status */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <label className="flex min-w-0 flex-1 items-start gap-3">
          <input
            type="checkbox"
            checked={z.markiert}
            onChange={(ev) => onMarkieren(id, ev.target.checked)}
            className="mt-1.5 h-5 w-5 shrink-0"
            aria-label={`${titelVon(z.beleg)} markieren`}
          />
          <span className="min-w-0">
            <span className="block break-words text-lg font-medium text-stone-900 dark:text-stone-100">
              {titelVon(z.beleg)}
            </span>
            {z.historie && (
              <span className="block break-words text-sm text-stone-700 dark:text-stone-300">
                Wie zuletzt: „{z.historie.text}“ ({deDatum(z.historie.am)}) · erkannt an{" "}
                {z.historie.merkmal}
              </span>
            )}
          </span>
        </label>
        <span className="flex items-center gap-3">
          <a
            href={`/api/beleg/${id}`}
            target="_blank"
            rel="noopener"
            className="text-sm font-medium text-teal-900 underline underline-offset-4 dark:text-teal-300"
          >
            Beleg ansehen
          </a>
          <Marke status={status} />
        </span>
      </div>

      {/* Gründe */}
      {bewertung.gruende.length > 0 && (
        <ul
          className={
            "mt-3 list-disc rounded-md px-3 py-2 pl-8 text-sm " +
            "bg-amber-50 text-amber-950 dark:bg-amber-950 dark:text-amber-50"
          }
        >
          {bewertung.gruende.map((g) => (
            <li key={g} className="break-words">
              {g}
            </li>
          ))}
        </ul>
      )}
      {z.fehler && (
        <div className="mt-3">
          <Meldung>{z.fehler}</Meldung>
        </div>
      )}

      {/* Eingabezeile: Konto an Gegenkonto, Betrag, Steuer, Datum */}
      <div className="mt-4 grid gap-4 md:grid-cols-6 xl:grid-cols-12">
        <div className="md:col-span-3">
          <KontoFeld
            label={`${seitenwort(e.seite)}-Konto`}
            wert={e.konto}
            bezeichnung={e.kontoName}
            bezeichnungVoll
            onChange={(nummer) => {
              onAendern(id, { konto: nummer, kontoName: "" });
              onKontoBenennen(id, "konto", nummer);
            }}
          />
        </div>
        <div className="flex flex-col gap-1.5 md:col-span-3">
          <label htmlFor={`${feldId}-gegen`} className={beschriftung}>
            {seitenwort(gegenSeite)}-Konto (Gegenkonto)
          </label>
          <select
            id={`${feldId}-gegen`}
            value={e.gegenkonto}
            onChange={(ev) => {
              const w = wege.find((x) => x.konto_nr === ev.target.value);
              onAendern(id, {
                gegenkonto: ev.target.value,
                gegenName: w ? w.bezeichnung : "",
              });
            }}
            className={feldKlasse}
          >
            {!gegenImSatz && (
              <option value={e.gegenkonto}>
                {e.gegenkonto ? `${e.gegenkonto} ${e.gegenName}` : "Bitte wählen"}
              </option>
            )}
            {wege.map((w) => (
              <option key={w.schluessel} value={w.konto_nr}>
                {w.bezeichnung} ({w.konto_nr})
              </option>
            ))}
          </select>
        </div>
        <div className="flex flex-col gap-1.5 md:col-span-2">
          <span className="flex items-center justify-between gap-2">
            <label htmlFor={`${feldId}-betrag`} className={beschriftung}>
              Betrag brutto (€)
            </label>
            <FremdwaehrungKnopf
              offen={fremdOffen}
              onClick={() => setFremdOffen((o) => !o)}
              hervorheben={Boolean(z.fremd)}
              steuert={`${feldId}-fremd`}
            />
          </span>
          <input
            id={`${feldId}-betrag`}
            value={e.betrag}
            inputMode="decimal"
            onChange={(ev) => onAendern(id, { betrag: ev.target.value })}
            className={`${feldKlasse} zahlen text-right`}
            placeholder="0,00"
          />
        </div>
        <div className="flex flex-col gap-1.5 md:col-span-2">
          <label htmlFor={`${feldId}-ust`} className={beschriftung}>
            USt
          </label>
          <select
            id={`${feldId}-ust`}
            value={e.satz}
            disabled={kontext.kleinunternehmer}
            onChange={(ev) => onAendern(id, { satz: ev.target.value })}
            className={feldKlasse}
            title={satzText(e.satz, kontext.schluessel)}
          >
            <option value="">keine</option>
            {!satzImSatz && <option value={e.satz}>{satzKurz(e.satz)}</option>}
            {e.satz.startsWith(SONDERFALL) && <option value={e.satz}>{satzKurz(e.satz)}</option>}
            {kontext.saetze.map((s) => (
              <option key={s} value={s}>
                {Number(s)} %
              </option>
            ))}
          </select>
        </div>
        <div className="flex flex-col gap-1.5 md:col-span-2">
          <label htmlFor={`${feldId}-datum`} className={beschriftung}>
            Belegdatum
          </label>
          <input
            id={`${feldId}-datum`}
            type="date"
            value={e.datum}
            onChange={(ev) => onAendern(id, { datum: ev.target.value })}
            className={feldKlasse}
          />
        </div>
      </div>
      {fremdOffen && (
        <div className="mt-3">
          <FremdwaehrungFeld
            id={`${feldId}-fremd`}
            datum={e.datum}
            vorgabe={z.fremd}
            onSchliessen={() => setFremdOffen(false)}
            onUebernehmen={(euro, notiz) => {
              onAendern(id, { betrag: euro, text: notizAnhaengen(e.text, notiz, 200) });
              setFremdOffen(false);
            }}
          />
        </div>
      )}
      {e.satz.startsWith(SONDERFALL) && (
        <p className="mt-2 text-sm text-stone-800 dark:text-stone-200">
          Steuer: {satzText(e.satz, kontext.schluessel)} (wie bei früheren Buchungen dieses Ausstellers).
        </p>
      )}

      {/* Buchungssatz */}
      <div className="mt-4 rounded-md bg-stone-100 px-3 py-2 dark:bg-stone-800">
        <p className="mb-1 text-sm font-medium text-stone-800 dark:text-stone-200">Buchungssatz</p>
        <Buchungssatz z={z} />
      </div>

      {/* Text und Knöpfe */}
      {/* Der Text bekommt die ganze Breite: ein langer Name soll lesbar bleiben,
          nicht rechts im Feld verschwinden. Die Knöpfe stehen darunter. */}
      <div className="mt-4 flex flex-col gap-3">
        <div className="flex flex-col gap-1.5">
          <label htmlFor={`${feldId}-text`} className={beschriftung}>
            Buchungstext
          </label>
          <input
            id={`${feldId}-text`}
            value={e.text}
            maxLength={200}
            onChange={(ev) => onAendern(id, { text: ev.target.value })}
            className={feldKlasse}
          />
        </div>
        <div className="flex flex-wrap items-center gap-2 md:justify-end">
          {status === "doppelt" ? (
            <button type="button" onClick={() => onTrotzdem(id)} className={knopfZweit}>
              Trotzdem buchen …
            </button>
          ) : (
            <Knopf type="button" onClick={() => onBuchen(id)} disabled={!kannBuchen} laedt={z.bucht}>
              Buchen
            </Knopf>
          )}
          <button type="button" onClick={() => setWegOffen((o) => !o)} className={knopfZweit}>
            Aussortieren
          </button>
          <Link href={buchenZiel(z.beleg)} className={knopfZweit}>
            Im Einzelfenster
          </Link>
        </div>
      </div>

      {wegOffen && (
        <div className="mt-3 rounded-md border border-stone-400 p-3 dark:border-stone-500">
          {kontext.ziele.length > 0 && (
            <fieldset className="mb-3 flex flex-col gap-2 text-base text-stone-900 dark:text-stone-100">
              <legend className="sr-only">Wohin mit dem Beleg?</legend>
              <label className="flex items-start gap-2">
                <input
                  type="radio"
                  name={`${feldId}-wegart`}
                  checked={wegArt === "aussortieren"}
                  onChange={() => setWegArt("aussortieren")}
                  className="mt-1.5 h-4 w-4"
                />
                <span>
                  <span className="font-medium">Aussortieren</span> — gehört in keine Steuer (Doppel, privat ohne
                  Steuerbezug, kein Beleg)
                </span>
              </label>
              <label className="flex items-start gap-2">
                <input
                  type="radio"
                  name={`${feldId}-wegart`}
                  checked={wegArt === "einkommensteuer"}
                  onChange={() => setWegArt("einkommensteuer")}
                  className="mt-1.5 h-4 w-4"
                />
                <span>
                  <span className="font-medium">In die Einkommensteuer</span> — privat, zählt aber in der Erklärung:
                  Werbungskosten, Sonderausgaben, außergewöhnliche Belastungen
                </span>
              </label>
            </fieldset>
          )}

          {wegArt === "einkommensteuer" && kontext.ziele.length > 0 ? (
            <ZuordnenFeld
              b={z.beleg}
              ziele={kontext.ziele}
              gross
              abbrechen={() => setWegOffen(false)}
              ausfuehren={async (zu) => {
                if (await onEinkommensteuer(id, zu)) setWegOffen(false);
              }}
            />
          ) : (
            <div className="grid gap-3 md:grid-cols-[1fr_auto] md:items-end">
              <div className="flex flex-col gap-1.5">
                <label htmlFor={`${feldId}-grund`} className={beschriftung}>
                  Grund (bleibt gespeichert, die Datei bleibt im Archiv)
                </label>
                <select
                  id={`${feldId}-grund`}
                  value={grund}
                  onChange={(ev) => setGrund(ev.target.value)}
                  className={feldKlasse}
                >
                  {GRUENDE.map((g) => (
                    <option key={g} value={g}>
                      {g}
                    </option>
                  ))}
                  <option value={GRUND_ANDERER}>{GRUND_ANDERER}</option>
                </select>
                {grund === GRUND_ANDERER && (
                  <input
                    value={eigenerGrund}
                    onChange={(ev) => setEigenerGrund(ev.target.value)}
                    maxLength={500}
                    placeholder="Warum nicht buchen?"
                    aria-label="Eigener Grund"
                    className={feldKlasse}
                  />
                )}
              </div>
              <button
                type="button"
                disabled={endgueltigerGrund.length < 3}
                onClick={() => {
                  onAussortieren(id, endgueltigerGrund);
                  setWegOffen(false);
                }}
                className={knopfZweit}
              >
                Jetzt aussortieren
              </button>
            </div>
          )}
        </div>
      )}
      {doppelText && status !== "doppelt" && z.doppelOk && (
        <p className="mt-2 text-sm text-stone-800 dark:text-stone-200">
          Mögliches Doppel, von dir freigegeben: {doppelText}
        </p>
      )}
    </li>
  );
});

// ---------------------------------------------------------------------------
// Seite
// ---------------------------------------------------------------------------
export default function SchnellbuchungSeite() {
  const [zeilen, setZeilen] = useState<Zeile[]>([]);
  const [kontext, setKontext] = useState<Kontext | null>(null);
  const [gruppen, setGruppen] = useState<Doppelgruppe[]>([]);
  const [phase, setPhase] = useState<"laedt" | "liest" | "fertig" | "fehler">("laedt");
  const [gelesen, setGelesen] = useState({ fertig: 0, gesamt: 0 });
  const [fehler, setFehler] = useState("");
  const [meldung, setMeldung] = useState("");
  // Von der Doppel-Erkennung selbst aussortiert (DOPPEL-02), die letzten Tage.
  const [automatisch, setAutomatisch] = useState<BelegEintrag[]>([]);
  const [filter, setFilter] = useState<Filter>("alle");
  const [ordnung, setOrdnung] = useState<Ordnung>("bereit");
  const [reihenfolge, setReihenfolge] = useState<string[]>([]);
  const [bestaetigung, setBestaetigung] = useState<null | "buchen" | "aussortieren">(null);
  const [sammelGrund, setSammelGrund] = useState(GRUENDE[0]);
  const [sammelEigener, setSammelEigener] = useState("");
  const [arbeitet, setArbeitet] = useState(false);

  const zeilenRef = useRef<Zeile[]>([]);
  const kontextRef = useRef<Kontext | null>(null);
  const doppelRef = useRef<Map<string, DoppelInfo>>(new Map());
  const timer = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());

  useEffect(() => {
    zeilenRef.current = zeilen;
    kontextRef.current = kontext;
  });

  useEffect(() => {
    const zeiten = timer.current;
    return () => {
      zeiten.forEach((t) => clearTimeout(t));
    };
  }, []);

  const aendereZeile = useCallback((id: string, f: (z: Zeile) => Zeile) => {
    setZeilen((alt) => alt.map((z) => (z.beleg.id === id ? f(z) : z)));
  }, []);

  // --- Vorschau holen ---------------------------------------------------------
  const vorschauHolen = useCallback(
    async (id: string) => {
      const z = zeilenRef.current.find((x) => x.beleg.id === id);
      if (!z || z.fertig) return;
      const zeilenNutzlast = nutzlast(z.entwurf);
      if (!zeilenNutzlast || !z.entwurf.datum) {
        aendereZeile(id, (x) => ({ ...x, vorschau: null, vorschauFehler: "", vorschauAktuell: true }));
        return;
      }
      const stand = JSON.stringify([z.entwurf.konto, z.entwurf.gegenkonto, z.entwurf.betrag, z.entwurf.satz, z.entwurf.datum, z.entwurf.seite]);
      try {
        const v = await api.vorschau({
          zeilen: zeilenNutzlast,
          datum: z.entwurf.datum,
          belegdatum: z.entwurf.datum,
          beleg_id: id,
        });
        aendereZeile(id, (x) => {
          const jetzt = JSON.stringify([x.entwurf.konto, x.entwurf.gegenkonto, x.entwurf.betrag, x.entwurf.satz, x.entwurf.datum, x.entwurf.seite]);
          // Hat sich die Zeile inzwischen geändert, gilt diese Antwort nicht mehr.
          return jetzt === stand ? { ...x, vorschau: v, vorschauFehler: "", vorschauAktuell: true } : x;
        });
      } catch (f) {
        aendereZeile(id, (x) => {
          const jetzt = JSON.stringify([x.entwurf.konto, x.entwurf.gegenkonto, x.entwurf.betrag, x.entwurf.satz, x.entwurf.datum, x.entwurf.seite]);
          return jetzt === stand
            ? {
                ...x,
                vorschau: null,
                vorschauFehler: f instanceof ApiFehler ? f.message : "Die Vorschau ließ sich nicht berechnen.",
                vorschauAktuell: true,
              }
            : x;
        });
      }
    },
    [aendereZeile],
  );

  const vorschauPlanen = useCallback(
    (id: string) => {
      const alt = timer.current.get(id);
      if (alt) clearTimeout(alt);
      timer.current.set(
        id,
        setTimeout(() => {
          timer.current.delete(id);
          void vorschauHolen(id);
        }, 500),
      );
    },
    [vorschauHolen],
  );

  // --- Doppel-Auskunft --------------------------------------------------------
  const doppelVon = useMemo(() => {
    const karte = new Map<string, DoppelInfo>();
    const name = (id: string): string => {
      for (const g of gruppen) {
        const b = g.belege.find((x) => x.id === id);
        if (b) return b.dateiname || `Beleg ${id.slice(0, 6)}`;
      }
      const z = zeilen.find((x) => x.beleg.id === id);
      return z ? titelVon(z.beleg) : "ein anderer Beleg";
    };
    const weg = new Set(
      zeilen.filter((z) => z.fertig?.art === "AUSSORTIERT").map((z) => z.beleg.id),
    );
    const behalten = new Set<string>();
    for (const g of gruppen) {
      if (g.belege.every((b) => weg.has(b.id) || b.id === g.behalten)) continue;
      behalten.add(g.behalten);
      for (const b of g.belege) {
        if (b.id === g.behalten || weg.has(b.id)) continue;
        const bleibt = g.belege.find((x) => x.id === g.behalten);
        // „Schon gebucht" gilt auch, wenn es erst in dieser Sitzung geschah.
        const bleibtGebucht =
          Boolean(bleibt?.gebucht) ||
          zeilen.find((x) => x.beleg.id === g.behalten)?.fertig?.art === "GEBUCHT";
        karte.set(b.id, {
          text:
            g.art === "PAAR"
              ? `Gehört mit „${name(g.behalten)}“ zu einer Zahlung (Rechnung und Zahlungsbeleg): nur einen buchen.`
              : `Sieht aus wie ein Doppel von „${name(g.behalten)}“${bleibtGebucht ? ", der schon gebucht ist" : ""}.`,
        });
      }
    }
    for (const z of zeilen) {
      if (karte.has(z.beleg.id) || behalten.has(z.beleg.id)) continue;
      const aehnlich = z.beleg.aehnliche.filter((a) => !weg.has(a.id));
      if (aehnlich.length > 0) {
        const a = aehnlich[0];
        karte.set(z.beleg.id, {
          text: `Gleicher Betrag am selben Tag wie „${a.dateiname ?? "ein anderer Beleg"}“ (${a.gebucht ? "schon gebucht" : "noch nicht gebucht"}).`,
        });
      }
    }
    return karte;
  }, [gruppen, zeilen]);

  useEffect(() => {
    doppelRef.current = doppelVon;
  });

  const kleinunternehmer = kontext?.kleinunternehmer ?? false;
  const bewertungen = useMemo(() => {
    const karte = new Map<string, Bewertung>();
    for (const z of zeilen) {
      karte.set(z.beleg.id, bewerte(z, doppelVon.get(z.beleg.id) ?? null, kleinunternehmer));
    }
    return karte;
  }, [zeilen, doppelVon, kleinunternehmer]);

  // --- Reihenfolge ------------------------------------------------------------
  // Bewusst nur auf Anforderung neu geordnet: Wer eine Zeile ausfüllt, soll sie
  // nicht unter der Hand wegrutschen sehen, weil sie dabei „bereit" wird.
  const neuOrdnen = useCallback((art: Ordnung, aus?: Zeile[]) => {
    const liste = aus ?? zeilenRef.current;
    const k = kontextRef.current;
    const rang: Record<Status, number> = { bereit: 0, pruefen: 1, doppelt: 2, laedt: 3, erledigt: 4 };
    const datum = (z: Zeile) => z.entwurf.datum || "9999-12-31";
    const mitBewertung = liste.map((z) => ({
      z,
      b: bewerte(z, doppelRef.current.get(z.beleg.id) ?? null, k?.kleinunternehmer ?? false).status,
    }));
    const sortiert = [...mitBewertung].sort((a, b) => {
      if (art === "bereit") {
        return rang[a.b] - rang[b.b] || datum(a.z).localeCompare(datum(b.z));
      }
      if (art === "neu") return datum(b.z).localeCompare(datum(a.z));
      if (art === "betrag") return centVon(b.z.entwurf.betrag) - centVon(a.z.entwurf.betrag);
      if (art === "name") return titelVon(a.z.beleg).localeCompare(titelVon(b.z.beleg), "de");
      return datum(a.z).localeCompare(datum(b.z));
    });
    setReihenfolge(sortiert.map((x) => x.z.beleg.id));
  }, []);

  // --- Laden ------------------------------------------------------------------
  useEffect(() => {
    // Je Durchlauf ein eigener Abbruch: React startet Effekte in der
    // Entwicklung doppelt, und ein gemeinsamer Schalter ließe beide laufen.
    let abbruch = false;
    void (async () => {
      try {
        const jahr = new Date().getFullYear();
        const [belege, kategorien, schluessel, ust, doppelte, ziele] = await Promise.all([
          // Mit den aussortierten: Sie zählen nicht als offen, aber die
          // Seite sagt, was die Doppel-Erkennung von selbst weggelegt hat.
          api.belege(true),
          api.kategorien(jahr),
          api.steuerschluessel().catch(() => [] as SteuerschluesselEintrag[]),
          api.ustStatus().catch(() => null),
          api.belegDoppelte().catch(() => ({ gruppen: [] as Doppelgruppe[], aussortierbar: 0 })),
          // Ohne die Ziele fehlt nur die Wahl „In die Einkommensteuer“.
          api.estZiele().catch(() => [] as EstZiel[]),
        ]);
        if (abbruch) return;

        const saetze = [
          ...new Set(
            schluessel
              .filter(
                (s) =>
                  (s.art === "VST" || s.art === "UST") &&
                  s.verifiziert &&
                  Number(s.steuersatz) > 0,
              )
              .map((s) => s.steuersatz as string),
          ),
        ].sort((a, b) => Number(b) - Number(a));
        const bank = kategorien.zahlungswege.find((w) => w.schluessel === "bank") ?? kategorien.zahlungswege[0];
        const k: Kontext = {
          saetze,
          kleinunternehmer: Boolean(ust?.aktuell?.kleinunternehmer),
          bank: { konto: bank?.konto_nr ?? "", name: bank?.bezeichnung ?? "" },
          zahlungswege: kategorien.zahlungswege,
          schluessel,
          ziele,
        };
        const offene = belege.filter(
          (b) => !b.gebucht && !b.verworfen_grund && b.einkommensteuer.length === 0,
        );
        const start = offene.map(leereZeile);
        setKontext(k);
        kontextRef.current = k;
        setAutomatisch(
          belege
            .filter(
              (b) =>
                (b.verworfen_grund ?? "").includes("(automatisch)") &&
                b.verworfen_am &&
                Date.now() - Date.parse(b.verworfen_am) < AUTOMATISCH_ZEIGEN_TAGE * 86_400_000,
            )
            .sort((a, b) => (b.verworfen_am ?? "").localeCompare(a.verworfen_am ?? "")),
        );
        setGruppen(doppelte.gruppen);
        setZeilen(start);
        zeilenRef.current = start;
        setGelesen({ fertig: 0, gesamt: offene.length });
        setReihenfolge(
          [...start]
            .sort((a, b) => (a.beleg.erfasst_am).localeCompare(b.beleg.erfasst_am))
            .map((z) => z.beleg.id),
        );
        setPhase(offene.length ? "liest" : "fertig");

        let fertig = 0;
        await mitWenigenGleichzeitig(
          offene,
          4,
          async (b) => {
            let v: BelegBuchungsvorschlag | null = null;
            try {
              v = await api.belegVorschlag(b.id);
            } catch {
              // Kein Vorschlag ist kein Fehler der Buchung: Die Zeile bleibt
              // benutzbar, nur vorgetragen wird nichts.
            }
            if (abbruch) return;
            const gefuellt = fuelleAus(leereZeile(b), v, k);
            setZeilen((alt) => alt.map((z) => (z.beleg.id === b.id ? { ...gefuellt, markiert: z.markiert } : z)));
            await vorschauHolenNach(b.id, gefuellt);
            fertig += 1;
            setGelesen({ fertig, gesamt: offene.length });
          },
          () => abbruch,
        );
        if (abbruch) return;
        setPhase("fertig");
        // Erst jetzt geordnet: Während des Lesens ändert sich jede Zeile.
        setTimeout(() => neuOrdnen("bereit"), 0);
      } catch (f) {
        if (abbruch) return;
        setFehler(f instanceof ApiFehler ? f.message : "Die Belege ließen sich nicht laden.");
        setPhase("fehler");
      }
    })();

    // Die Vorschau direkt nach dem Füllen: gerechnet wird mit dem frischen
    // Entwurf, nicht mit dem Stand von vorhin.
    async function vorschauHolenNach(id: string, z: Zeile) {
      const nl = nutzlast(z.entwurf);
      if (!nl || !z.entwurf.datum) {
        setZeilen((alt) =>
          alt.map((x) => (x.beleg.id === id ? { ...x, vorschauAktuell: true } : x)),
        );
        return;
      }
      try {
        const v = await api.vorschau({
          zeilen: nl,
          datum: z.entwurf.datum,
          belegdatum: z.entwurf.datum,
          beleg_id: id,
        });
        if (abbruch) return;
        setZeilen((alt) =>
          alt.map((x) =>
            x.beleg.id === id && x.entwurf === z.entwurf
              ? { ...x, vorschau: v, vorschauFehler: "", vorschauAktuell: true }
              : x,
          ),
        );
      } catch (f) {
        if (abbruch) return;
        setZeilen((alt) =>
          alt.map((x) =>
            x.beleg.id === id && x.entwurf === z.entwurf
              ? {
                  ...x,
                  vorschau: null,
                  vorschauFehler: f instanceof ApiFehler ? f.message : "Die Vorschau ließ sich nicht berechnen.",
                  vorschauAktuell: true,
                }
              : x,
          ),
        );
      }
    }

    return () => {
      abbruch = true;
    };
  }, [neuOrdnen]);

  // --- Aktionen ---------------------------------------------------------------
  const aendern = useCallback(
    (id: string, patch: Partial<Entwurf>) => {
      aendereZeile(id, (z) => ({
        ...z,
        entwurf: { ...z.entwurf, ...patch },
        bestaetigt: true,
        vorschauAktuell: false,
        vorschauFehler: "",
        fehler: "",
      }));
      vorschauPlanen(id);
    },
    [aendereZeile, vorschauPlanen],
  );

  const kontoBenennen = useCallback(
    (id: string, feld: "konto" | "gegenkonto", nummer: string) => {
      if (!/^\d{4,10}$/.test(nummer)) return;
      api
        .konten(nummer)
        .then((treffer) => {
          const k = treffer.find((t) => t.nummer === nummer);
          if (!k) return;
          aendereZeile(id, (z) =>
            z.entwurf[feld] === nummer
              ? {
                  ...z,
                  entwurf: {
                    ...z.entwurf,
                    ...(feld === "konto" ? { kontoName: k.bezeichnung } : { gegenName: k.bezeichnung }),
                  },
                }
              : z,
          );
        })
        .catch(() => undefined);
    },
    [aendereZeile],
  );

  const buchen = useCallback(
    async (id: string): Promise<boolean> => {
      const z = zeilenRef.current.find((x) => x.beleg.id === id);
      if (!z || z.fertig || z.bucht) return false;
      const nl = nutzlast(z.entwurf);
      if (!nl || !z.entwurf.datum || !z.entwurf.text.trim()) return false;
      aendereZeile(id, (x) => ({ ...x, bucht: true, fehler: "" }));
      try {
        const ergebnis = await api.buchen({
          zeilen: nl,
          datum: z.entwurf.datum,
          belegdatum: z.entwurf.datum,
          buchungstext: z.entwurf.text.trim(),
          beleg_id: id,
        });
        aendereZeile(id, (x) => ({
          ...x,
          bucht: false,
          markiert: false,
          fertig: {
            art: "GEBUCHT",
            text: `${x.entwurf.text.trim()} · ${euro(centVon(x.entwurf.betrag))}`,
            warnungen: ergebnis.warnungen ?? [],
          },
        }));
        return true;
      } catch (f) {
        aendereZeile(id, (x) => ({
          ...x,
          bucht: false,
          fehler: f instanceof ApiFehler ? f.message : "Unerwarteter Fehler beim Buchen.",
        }));
        return false;
      }
    },
    [aendereZeile],
  );

  const aussortieren = useCallback(
    async (id: string, grund: string): Promise<boolean> => {
      const z = zeilenRef.current.find((x) => x.beleg.id === id);
      if (!z || z.fertig) return false;
      try {
        await api.belegVerwerfen(id, grund);
        aendereZeile(id, (x) => ({
          ...x,
          markiert: false,
          fertig: { art: "AUSSORTIERT", text: `${titelVon(x.beleg)} · ${grund}`, warnungen: [] },
        }));
        return true;
      } catch (f) {
        aendereZeile(id, (x) => ({
          ...x,
          fehler: f instanceof ApiFehler ? f.message : "Der Beleg ließ sich nicht aussortieren.",
        }));
        return false;
      }
    },
    [aendereZeile],
  );

  const einkommensteuer = useCallback(
    async (id: string, zu: Zuordnung): Promise<boolean> => {
      const z = zeilenRef.current.find((x) => x.beleg.id === id);
      if (!z || z.fertig) return false;
      try {
        const zuordnung = await estZuordnen(id, zu);
        const ziel = kontextRef.current?.ziele.find((x) => x.schluessel === zu.ziel)?.bezeichnung ?? zu.ziel;
        const betrag = zu.art === "POSTEN" && zu.betrag.trim() ? ` · ${zu.betrag.trim()} €` : "";
        aendereZeile(id, (x) => ({
          ...x,
          markiert: false,
          fehler: "",
          fertig: {
            art: "EINKOMMENSTEUER",
            text: `${titelVon(x.beleg)} · ${ziel} ${zu.jahr}${zu.art === "NACHWEIS" ? " (Nachweis)" : ""}${betrag}`,
            warnungen: [],
            zuordnung,
          },
        }));
        return true;
      } catch (f) {
        aendereZeile(id, (x) => ({
          ...x,
          fehler: f instanceof ApiFehler ? f.message : "Der Beleg ließ sich nicht zuordnen.",
        }));
        return false;
      }
    },
    [aendereZeile],
  );

  const zurueckholen = useCallback(
    async (id: string) => {
      try {
        const zuordnung = zeilenRef.current.find((x) => x.beleg.id === id)?.fertig?.zuordnung;
        if (zuordnung) await estZuruecknehmen(zuordnung);
        else await api.belegZurueckholen(id);
        aendereZeile(id, (x) => ({ ...x, fertig: null, fehler: "" }));
      } catch (f) {
        aendereZeile(id, (x) => ({
          ...x,
          fehler: f instanceof ApiFehler ? f.message : "Der Beleg ließ sich nicht zurückholen.",
        }));
      }
    },
    [aendereZeile],
  );

  const markieren = useCallback(
    (id: string, wert: boolean) => aendereZeile(id, (z) => ({ ...z, markiert: wert })),
    [aendereZeile],
  );
  const trotzdem = useCallback(
    (id: string) => aendereZeile(id, (z) => ({ ...z, doppelOk: true })),
    [aendereZeile],
  );

  // --- Doppelte: ganze Gruppen aufräumen ---------------------------------------
  const gruppeAufraeumen = useCallback(
    async (g: Doppelgruppe, ids: string[], grund: string) => {
      setFehler("");
      let ok = 0;
      for (const id of ids) {
        const imEingang = zeilenRef.current.some((z) => z.beleg.id === id);
        try {
          if (imEingang) {
            if (await aussortieren(id, grund)) ok += 1;
          } else {
            await api.belegVerwerfen(id, grund);
            ok += 1;
          }
        } catch (f) {
          setFehler(f instanceof ApiFehler ? f.message : "Ein Beleg ließ sich nicht aussortieren.");
        }
      }
      setMeldung(
        ok === 1 ? "1 Beleg aussortiert, die Datei bleibt im Archiv." : `${ok} Belege aussortiert, die Dateien bleiben im Archiv.`,
      );
      try {
        setGruppen((await api.belegDoppelte()).gruppen);
      } catch {
        setGruppen((alt) => alt.filter((x) => x !== g));
      }
    },
    [aussortieren],
  );

  // --- Sammelaktionen ---------------------------------------------------------
  const markierte = zeilen.filter((z) => z.markiert && !z.fertig);
  const markierteBereit = markierte.filter((z) => bewertungen.get(z.beleg.id)?.status === "bereit");
  const summeBereit = markierteBereit.reduce((s, z) => s + centVon(z.entwurf.betrag), 0);
  const sammelGrundText = sammelGrund === GRUND_ANDERER ? sammelEigener.trim() : sammelGrund;

  async function sammelBuchen() {
    setBestaetigung(null);
    setArbeitet(true);
    setFehler("");
    setMeldung("");
    let ok = 0;
    let nein = 0;
    for (const z of markierteBereit) {
      if (await buchen(z.beleg.id)) ok += 1;
      else nein += 1;
    }
    setArbeitet(false);
    setMeldung(
      `${ok} Beleg${ok === 1 ? "" : "e"} gebucht.` +
        (nein ? ` ${nein} ließ${nein === 1 ? "" : "en"} sich nicht buchen — die Gründe stehen an den Zeilen.` : "") +
        (markierte.length > markierteBereit.length
          ? ` ${markierte.length - markierteBereit.length} markierte waren nicht bereit und wurden übersprungen.`
          : ""),
    );
  }

  async function sammelAussortieren() {
    setBestaetigung(null);
    setArbeitet(true);
    setFehler("");
    setMeldung("");
    let ok = 0;
    for (const z of markierte) {
      if (await aussortieren(z.beleg.id, sammelGrundText)) ok += 1;
    }
    setArbeitet(false);
    setMeldung(`${ok} Beleg${ok === 1 ? "" : "e"} aussortiert, die Dateien bleiben im Archiv.`);
  }

  function alleBereitenMarkieren() {
    setZeilen((alt) =>
      alt.map((z) =>
        bewertungen.get(z.beleg.id)?.status === "bereit" ? { ...z, markiert: true } : z,
      ),
    );
  }

  // --- Anzeige ----------------------------------------------------------------
  const nachId = useMemo(() => new Map(zeilen.map((z) => [z.beleg.id, z])), [zeilen]);
  const sichtbar = reihenfolge
    .map((id) => nachId.get(id))
    .filter((z): z is Zeile => Boolean(z))
    .filter((z) => {
      const s = bewertungen.get(z.beleg.id)?.status ?? "laedt";
      if (filter === "alle") return true;
      if (filter === "erledigt") return s === "erledigt";
      return s === filter;
    });

  const zaehler = { bereit: 0, pruefen: 0, doppelt: 0, erledigt: 0, laedt: 0 };
  for (const b of bewertungen.values()) zaehler[b.status] += 1;
  const offen = zeilen.length - zaehler.erledigt;

  const sichtbareGruppen = gruppen.filter((g) => {
    const weg = new Set(
      zeilen.filter((z) => z.fertig?.art === "AUSSORTIERT").map((z) => z.beleg.id),
    );
    return g.belege.filter((b) => !weg.has(b.id)).length > 1;
  });

  const chip = (aktiv: boolean) =>
    "rounded-full border px-3 py-1.5 text-sm font-medium " +
    (aktiv
      ? "border-teal-800 bg-teal-800 text-white dark:border-teal-500 dark:bg-teal-700"
      : "border-stone-400 bg-white text-stone-900 hover:bg-stone-100 dark:border-stone-500 dark:bg-stone-900 dark:text-stone-100 dark:hover:bg-stone-800");

  return (
    <div className="mx-auto w-full max-w-6xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-300 pb-4 dark:border-stone-700">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Schnellbuchung</h1>
          <p className="mt-1 max-w-3xl text-base text-stone-700 dark:text-stone-300">
            Alle offenen Belege untereinander. Du siehst bei jedem, wohin gebucht wird, und buchst, sortierst aus
            oder gehst ins Einzelfenster. Gebucht wird nur, was du anklickst.
          </p>
        </div>
        <nav className="flex flex-wrap gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/belege" className="underline underline-offset-4">Belegeingang</Link>
          <Link href="/buchen" className="underline underline-offset-4">Buchen</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      {phase === "fehler" && <Meldung>{fehler}</Meldung>}
      {phase === "laedt" && (
        <p className="text-base text-stone-700 dark:text-stone-300">Die Belege werden geladen …</p>
      )}

      {phase !== "laedt" && phase !== "fehler" && (
        <>
          {/* Von selbst aussortiert (DOPPEL-02) */}
          {automatisch.length > 0 && (
            <details className="mb-6 rounded-lg border border-stone-300 bg-stone-50 p-4 text-base dark:border-stone-600 dark:bg-stone-900">
              <summary className="cursor-pointer font-medium text-stone-900 dark:text-stone-100">
                {automatisch.length === 1
                  ? "1 Beleg hat FibuKlar"
                  : `${automatisch.length} Belege hat FibuKlar`}{" "}
                in den letzten {AUTOMATISCH_ZEIGEN_TAGE} Tagen selbst als Doppel aussortiert
              </summary>
              <p className="mt-2 max-w-3xl text-stone-700 dark:text-stone-300">
                Nur bei gleicher Rechnungsnummer: dieselbe Rechnung als zweite Datei, der Zahlungsbeleg zu einer
                Rechnung, die schon da ist, oder ein Beleg, den du schon einmal aussortiert hattest. Die Dateien
                bleiben im Archiv. Zurückholen geht im{" "}
                <Link href="/belege" className="underline underline-offset-4">
                  Belegeingang
                </Link>{" "}
                unter „Aussortiert“ — einen zurückgeholten Beleg sortiert FibuKlar nie wieder von selbst aus.
              </p>
              <ul className="mt-3 flex flex-col gap-2">
                {automatisch.map((b) => (
                  <li key={b.id} className="break-words text-stone-900 dark:text-stone-100">
                    <span className="font-medium">{b.dateiname ?? `Beleg ${b.hash_kurz}`}</span>
                    <span className="block text-sm text-stone-700 dark:text-stone-300">{b.verworfen_grund}</span>
                  </li>
                ))}
              </ul>
            </details>
          )}

          {/* Doppelte */}
          {sichtbareGruppen.length > 0 && (
            <section className="mb-6" aria-labelledby="doppelte-titel">
              <h2 id="doppelte-titel" className="mb-1 text-lg font-semibold">
                Mögliche Doppelte ({sichtbareGruppen.length})
              </h2>
              <p className="mb-3 max-w-3xl text-base text-stone-700 dark:text-stone-300">
                Erkannt an Rechnungsnummer, Datum, Betrag und Text, nicht am Dateinamen. Aussortieren nimmt den
                Beleg aus dem Eingang; die Datei bleibt im Archiv.
              </p>
              <ul className="flex flex-col gap-3">
                {sichtbareGruppen.map((g) => (
                  <li
                    key={g.belege.map((b) => b.id).join("-")}
                    className="rounded-lg border-2 border-amber-600 bg-white p-4 dark:border-amber-500 dark:bg-stone-900"
                  >
                    <p className="text-base font-medium text-stone-900 dark:text-stone-100">
                      {g.art === "PAAR"
                        ? "Rechnung und Zahlungsbeleg zu einer Zahlung"
                        : "Derselbe Beleg mehrfach abgelegt"}{" "}
                      <span className="text-sm font-normal text-stone-700 dark:text-stone-300">
                        ({g.sicherheit === "hoch" ? "sicher erkannt" : "wahrscheinlich"})
                      </span>
                    </p>
                    <p className="mt-1 break-words text-sm text-stone-700 dark:text-stone-300">{g.grund}</p>
                    <ul className="mt-3 grid gap-2 md:grid-cols-2">
                      {g.belege.map((b) => {
                        const bleibt = b.id === g.behalten;
                        const weg = zeilen.find((z) => z.beleg.id === b.id)?.fertig?.art === "AUSSORTIERT";
                        return (
                          <li
                            key={b.id}
                            className={
                              "rounded-md border p-3 text-sm " +
                              (bleibt
                                ? "border-teal-700 bg-teal-50 text-stone-900 dark:border-teal-500 dark:bg-teal-950 dark:text-stone-100"
                                : "border-stone-400 text-stone-900 dark:border-stone-500 dark:text-stone-100")
                            }
                          >
                            <p className="break-words text-base font-medium">
                              {b.dateiname || `Beleg ${b.id.slice(0, 6)}`}
                            </p>
                            <p className="mt-0.5">
                              {b.dokumentart} · {b.datum ? deDatum(b.datum) : "ohne Datum"} ·{" "}
                              <span className="zahlen">{b.betrag ? `${zeigeBetrag(b.betrag)} €` : "ohne Betrag"}</span>
                              {b.nummer ? ` · Nr. ${b.nummer}` : ""}
                            </p>
                            <p className="mt-0.5">
                              {b.gebucht ? "schon gebucht" : "noch nicht gebucht"}
                              {bleibt ? " · Vorschlag: behalten" : ""}
                            </p>
                            <p className="mt-2 flex flex-wrap items-center gap-3">
                              <a
                                href={`/api/beleg/${b.id}`}
                                target="_blank"
                                rel="noopener"
                                className="font-medium text-teal-900 underline underline-offset-4 dark:text-teal-300"
                              >
                                Beleg ansehen
                              </a>
                              {!bleibt && !weg && (
                                <button
                                  type="button"
                                  className={knopfZweit}
                                  onClick={() =>
                                    gruppeAufraeumen(
                                      g,
                                      [b.id],
                                      g.art === "PAAR" ? GRUENDE[1] : GRUENDE[2],
                                    )
                                  }
                                >
                                  Diesen aussortieren
                                </button>
                              )}
                            </p>
                          </li>
                        );
                      })}
                    </ul>
                    {g.aussortieren.length > 1 && (
                      <p className="mt-3">
                        <button
                          type="button"
                          className={knopfZweit}
                          onClick={() => gruppeAufraeumen(g, g.aussortieren, GRUENDE[2])}
                        >
                          Alle {g.aussortieren.length} außer „Behalten“ aussortieren
                        </button>
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {/* Leiste: Stand, Filter, Ordnung, Sammelaktionen */}
          <div className="sticky top-0 z-10 -mx-2 mb-4 border-b border-stone-300 bg-stone-50 px-2 py-3 dark:border-stone-700 dark:bg-stone-950">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-base font-medium text-stone-900 dark:text-stone-100" aria-live="polite">
                {offen} offen · {zaehler.bereit} bereit · {zaehler.pruefen} bitte prüfen · {zaehler.doppelt} doppelt?
                {zaehler.erledigt > 0 ? ` · ${zaehler.erledigt} erledigt` : ""}
                {phase === "liest" && (
                  <span className="ml-2 text-sm font-normal text-stone-700 dark:text-stone-300">
                    Belege werden gelesen: {gelesen.fertig} von {gelesen.gesamt}
                  </span>
                )}
              </p>
              <div className="flex items-center gap-2">
                <label htmlFor="ordnung" className="text-sm font-medium text-stone-800 dark:text-stone-200">
                  Ordnung
                </label>
                <select
                  id="ordnung"
                  value={ordnung}
                  onChange={(ev) => {
                    const neu = ev.target.value as Ordnung;
                    setOrdnung(neu);
                    neuOrdnen(neu);
                  }}
                  className={feldKlasse + " !w-auto"}
                >
                  <option value="bereit">Bereite zuerst</option>
                  <option value="alt">Belegdatum, älteste zuerst</option>
                  <option value="neu">Belegdatum, neueste zuerst</option>
                  <option value="betrag">Betrag, höchster zuerst</option>
                  <option value="name">Name A–Z</option>
                </select>
                <button type="button" className={knopfZweit} onClick={() => neuOrdnen(ordnung)}>
                  Neu ordnen
                </button>
              </div>
            </div>

            <div className="mt-3 flex flex-wrap items-center gap-2" role="group" aria-label="Anzeige filtern">
              {(
                [
                  ["alle", `Alle (${zeilen.length})`],
                  ["bereit", `Bereit (${zaehler.bereit})`],
                  ["pruefen", `Bitte prüfen (${zaehler.pruefen})`],
                  ["doppelt", `Doppelt? (${zaehler.doppelt})`],
                  ["erledigt", `Erledigt (${zaehler.erledigt})`],
                ] as [Filter, string][]
              ).map(([wert, text]) => (
                <button
                  key={wert}
                  type="button"
                  aria-pressed={filter === wert}
                  className={chip(filter === wert)}
                  onClick={() => setFilter(wert)}
                >
                  {text}
                </button>
              ))}
            </div>

            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className={knopfZweit}
                onClick={alleBereitenMarkieren}
                disabled={zaehler.bereit === 0 || arbeitet}
              >
                Alle bereiten markieren
              </button>
              <Knopf
                type="button"
                disabled={markierteBereit.length === 0 || arbeitet}
                onClick={() => setBestaetigung("buchen")}
              >
                Markierte buchen ({markierteBereit.length})
              </Knopf>
              <button
                type="button"
                className={knopfZweit}
                disabled={markierte.length === 0 || arbeitet}
                onClick={() => setBestaetigung("aussortieren")}
              >
                Markierte aussortieren ({markierte.length})
              </button>
              {markierte.length > 0 && (
                <button
                  type="button"
                  className="text-sm underline underline-offset-4"
                  onClick={() => setZeilen((alt) => alt.map((z) => ({ ...z, markiert: false })))}
                >
                  Markierung aufheben
                </button>
              )}
            </div>

            {bestaetigung === "buchen" && (
              <div
                role="alertdialog"
                aria-label="Buchen bestätigen"
                className="mt-3 rounded-md border-2 border-teal-700 bg-white p-4 text-base text-stone-900 dark:border-teal-500 dark:bg-stone-900 dark:text-stone-100"
              >
                <p className="font-medium">
                  {markierteBereit.length} Beleg{markierteBereit.length === 1 ? "" : "e"} buchen, zusammen{" "}
                  <span className="zahlen">{euro(summeBereit)}</span>?
                </p>
                <p className="mt-1 text-sm text-stone-700 dark:text-stone-300">
                  Gebucht wird genau das, was in den Zeilen steht. Eine Buchung ist danach unveränderbar und lässt
                  sich nur per Storno korrigieren.
                  {markierte.length > markierteBereit.length
                    ? ` ${markierte.length - markierteBereit.length} markierte sind nicht bereit und werden übersprungen.`
                    : ""}
                </p>
                <p className="mt-3 flex gap-2">
                  <Knopf type="button" onClick={sammelBuchen}>
                    Ja, jetzt buchen
                  </Knopf>
                  <button type="button" className={knopfZweit} onClick={() => setBestaetigung(null)}>
                    Abbrechen
                  </button>
                </p>
              </div>
            )}

            {bestaetigung === "aussortieren" && (
              <div
                role="alertdialog"
                aria-label="Aussortieren bestätigen"
                className="mt-3 rounded-md border-2 border-stone-500 bg-white p-4 text-base text-stone-900 dark:bg-stone-900 dark:text-stone-100"
              >
                <p className="font-medium">
                  {markierte.length} Beleg{markierte.length === 1 ? "" : "e"} aussortieren?
                </p>
                <div className="mt-2 grid gap-3 md:grid-cols-[1fr_auto] md:items-end">
                  <div className="flex flex-col gap-1.5">
                    <label htmlFor="sammel-grund" className={beschriftung}>
                      Grund (bleibt gespeichert, die Dateien bleiben im Archiv)
                    </label>
                    <select
                      id="sammel-grund"
                      value={sammelGrund}
                      onChange={(ev) => setSammelGrund(ev.target.value)}
                      className={feldKlasse}
                    >
                      {GRUENDE.map((g) => (
                        <option key={g} value={g}>
                          {g}
                        </option>
                      ))}
                      <option value={GRUND_ANDERER}>{GRUND_ANDERER}</option>
                    </select>
                    {sammelGrund === GRUND_ANDERER && (
                      <input
                        value={sammelEigener}
                        onChange={(ev) => setSammelEigener(ev.target.value)}
                        maxLength={500}
                        aria-label="Eigener Grund"
                        placeholder="Warum nicht buchen?"
                        className={feldKlasse}
                      />
                    )}
                  </div>
                  <p className="flex gap-2">
                    <button
                      type="button"
                      className={knopfZweit}
                      disabled={sammelGrundText.length < 3}
                      onClick={sammelAussortieren}
                    >
                      Ja, aussortieren
                    </button>
                    <button type="button" className={knopfZweit} onClick={() => setBestaetigung(null)}>
                      Abbrechen
                    </button>
                  </p>
                </div>
              </div>
            )}
          </div>

          {fehler && (
            <div className="mb-3">
              <Meldung>{fehler}</Meldung>
            </div>
          )}
          {meldung && (
            <div className="mb-3">
              <Meldung art="erfolg">{meldung}</Meldung>
            </div>
          )}

          {kontext && (
            <ul className="flex flex-col gap-4">
              {sichtbar.map((z) => (
                <Karte
                  key={z.beleg.id}
                  z={z}
                  bewertung={bewertungen.get(z.beleg.id) ?? { status: "laedt", gruende: [] }}
                  doppelText={doppelVon.get(z.beleg.id)?.text ?? null}
                  kontext={kontext}
                  onAendern={aendern}
                  onKontoBenennen={kontoBenennen}
                  onBuchen={buchen}
                  onAussortieren={aussortieren}
                  onEinkommensteuer={einkommensteuer}
                  onMarkieren={markieren}
                  onTrotzdem={trotzdem}
                  onZurueckholen={zurueckholen}
                />
              ))}
            </ul>
          )}

          {phase === "fertig" && zeilen.length === 0 && (
            <p className="text-base text-stone-800 dark:text-stone-200">
              Im Belegeingang liegt nichts Offenes. Neue Belege legst du im{" "}
              <Link href="/belege" className="underline underline-offset-4">
                Belegeingang
              </Link>{" "}
              ab.
            </p>
          )}
          {phase !== "liest" && zeilen.length > 0 && sichtbar.length === 0 && (
            <p className="text-base text-stone-800 dark:text-stone-200">
              In dieser Ansicht ist nichts. Wähle oben einen anderen Filter.
            </p>
          )}
        </>
      )}
    </div>
  );
}

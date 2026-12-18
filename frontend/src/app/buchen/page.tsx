"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiFehler,
  api,
  type BelegBuchungsvorschlag,
  type BuchungsZeile,
  type Konto,
  type KontoVermutung,
  type KontoVorschlag,
  type SteuerschluesselEintrag,
  type Vorschau,
} from "@/lib/api";
import { alsCent, ausCent } from "@/lib/betrag";
import { fremdVom } from "@/lib/beleg";
import { BelegFeld, BelegVorschau, useBelegfeld } from "@/components/belegfeld";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { KontoFeld } from "@/components/kontofeld";
import {
  FremdwaehrungFeld,
  FremdwaehrungKnopf,
  notizAnhaengen,
  type FremdVorgabe,
} from "@/components/waehrungsrechner";
import { Hinweistafel } from "@/components/hinweistafel";
import { Logo } from "@/components/logo";

/**
 * Die Buchungsmaske — die einzige. Gebucht wird mit Konten.
 *
 * Was sie von einer gewöhnlichen Eingabemaske unterscheidet:
 *
 * 1. **Eine Buchungszeile wie in DATEV:** Umsatz, S/H, Konto, Gegenkonto,
 *    Datum, Text — nebeneinander, ohne Vorbelegung. Steht das Konto im Soll,
 *    steht das Gegenkonto im Haben; S/H dreht beides um. Den Betrag gibt es
 *    einmal, das Gegenkonto bekommt ihn von selbst.
 * 2. **Aufteilen statt Zeilentabelle.** Eine Rechnung mit 19 % und 7 % oder
 *    der Bewirtungsbeleg aus SPEC § 7 sind mehrere Konten gegen EIN
 *    Gegenkonto (EUR_MVP0.md S1.2). Jedes weitere Konto bringt seinen
 *    Teilbetrag mit, das Gegenkonto trägt die Summe.
 * 3. **Steuersatz statt Steuerschlüssel.** Gefragt wird, was auf dem Beleg
 *    steht: 19 %, 7 % oder nichts. Ob das Vorsteuer oder Umsatzsteuer ist,
 *    erkennt der Server am Konto (`schluessel_fuer_satz`). Die Steuer hängt
 *    am Sachkonto, nie an Bank oder Kasse — steht das Zahlungsmittelkonto im
 *    Feld „Konto", wandert sie von selbst ans Gegenkonto. Schlüssel für
 *    Sonderfälle (§ 13b, innergemeinschaftlicher Erwerb) bleiben von Hand
 *    wählbar.
 * 4. Sie zeigt den fertigen Buchungssatz VOR dem Speichern. Buchungen sind
 *    unveränderbar — wer erst hinterher sieht, was er gebucht hat, muss
 *    stornieren.
 * 5. Sie erklärt, was passiert — je Konto. Der Platz dafür ist fest und schon
 *    vor der ersten Eingabe da (S1.8).
 */

/**
 * Ein Konto mit seinem Betrag.
 *
 * `steuer` ist die Wahl des Nutzers:
 *   null        noch nicht angefasst — es gilt der übliche Satz des Kontos
 *   ""          ausdrücklich ohne Steuer
 *   "19.00"     ein Steuersatz; den Schlüssel bestimmt der Server
 *   "key:94"    ein von Hand gewählter Steuerschlüssel (Sonderfall)
 */
type PosForm = {
  id: number;
  konto: string;
  betrag: string;
  steuer: string | null;
};

const SONDERFALL = "key:";

/** Der Regelsatz, § 12 Abs. 1 UStG. Nur für die Hervorhebung „üblich" —
 *  wählbar ist allein, was die Steuerschlüssel-Stammdaten hergeben. */
const REGELSATZ = 19;

function istVollstaendig(p: PosForm): boolean {
  return p.konto.trim() !== "" && p.betrag.trim() !== "";
}

function startpositionen(betrag = "", ohneSteuer = false): PosForm[] {
  return [{ id: 1, konto: "", betrag, steuer: ohneSteuer ? "" : null }];
}

/**
 * Welcher Steuersatz ist für dieses Konto üblich?
 *
 * Eine Hervorhebung und eine Vorbelegung, keine Feststellung — maßgeblich
 * ist, was auf dem Beleg steht. `null` heißt: keine Aussage.
 */
function ueblicherSatz(
  info: Konto | null | undefined,
  saetze: string[],
  kleinunternehmer: boolean,
): string | null {
  if (!info) return null;
  // § 19 UStG: keine Umsatzsteuer, kein Vorsteuerabzug.
  if (kleinunternehmer || info.geldkonto) return "";
  const finde = (prozent: number) => saetze.find((s) => Number(s) === prozent) ?? null;
  if (info.art === "ERTRAG") {
    // Erlöskonten tragen den Satz im eigenen Namen („Erlöse 7 % USt").
    const imNamen = info.bezeichnung.match(/(\d{1,2}) % USt/);
    return imNamen ? finde(Number(imNamen[1])) : null;
  }
  if (info.art === "AUFWAND") return finde(REGELSATZ);
  return "";
}

/** Die Steuerwahl der Maske zu dem, was beim letzten Mal am Konto stand. */
function steuerwahlAus(steuer: KontoVorschlag["steuer"]): string {
  if (steuer.art === "SATZ") return steuer.satz;
  if (steuer.art === "SCHLUESSEL") return SONDERFALL + steuer.schluessel;
  return "";
}

const feldKlasse =
  "rounded-md border border-stone-300 bg-white px-2 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100";

/**
 * Die Steuerwahl eines Kontos: Ohne, die Sätze, Sonderfall.
 *
 * Knöpfe statt einer Auswahlliste, weil ein <option> keine Farbe trägt —
 * und genau die soll zeigen, was bei diesem Konto üblich ist.
 */
function SteuerWahl({
  id,
  zeile,
  wahl,
  herkunft,
  fuer,
  ueblich,
  saetze,
  schluesselListe,
  erkannt,
  onChange,
}: {
  id: string;
  zeile: number;
  /** Die wirksame Wahl — vom Nutzer oder aus dem üblichen Satz. */
  wahl: string;
  /** Woher die Wahl stammt: vom Nutzer, vom gelesenen Beleg oder aus dem
   *  üblichen Satz des Kontos. */
  herkunft: "NUTZER" | "BELEG" | "UEBLICH";
  /** Zu welchem Konto die Steuer gehört — steht neben den Knöpfen. */
  fuer?: string;
  ueblich: string | null;
  saetze: string[];
  schluesselListe: SteuerschluesselEintrag[];
  /** Was der Server daraus gemacht hat, z. B. „9 — Abziehbare Vorsteuer 19 %". */
  erkannt: string | null;
  onChange: (wahl: string) => void;
}) {
  const sonderfall = wahl.startsWith(SONDERFALL);
  const schluessel = sonderfall ? wahl.slice(SONDERFALL.length) : "";
  const gewaehlt = schluesselListe.find((s) => s.schluessel === schluessel);

  const knopf = (wert: string, text: string) => {
    const aktiv = sonderfall ? wert === SONDERFALL : wahl === wert;
    const istUeblich = ueblich !== null && wert === ueblich;
    return (
      <button
        key={wert || "ohne"}
        type="button"
        aria-pressed={aktiv}
        onClick={() => onChange(wert)}
        title={istUeblich ? "Bei diesem Konto üblich" : undefined}
        className={
          "rounded-md border px-2.5 py-1.5 text-sm " +
          (aktiv
            ? "border-teal-700 bg-teal-700 font-medium text-white dark:border-teal-500 dark:bg-teal-600"
            : istUeblich
              ? "border-teal-600 bg-teal-50 text-teal-900 hover:bg-teal-100 dark:border-teal-600 dark:bg-teal-950 dark:text-teal-200"
              : "border-stone-300 text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800")
        }
      >
        {text}
        {istUeblich && (
          <span className={"ml-1.5 text-[0.65rem] uppercase tracking-wider " + (aktiv ? "text-teal-100" : "text-teal-700 dark:text-teal-400")}>
            üblich
          </span>
        )}
      </button>
    );
  };

  return (
    <div className="flex flex-col gap-1.5">
      <div
        role="group"
        aria-label={`Umsatzsteuer, Konto ${zeile}`}
        className="flex flex-wrap items-center gap-1.5"
      >
        <span className="mr-1 text-xs uppercase tracking-wider text-stone-500">USt</span>
        {knopf("", "ohne")}
        {saetze.map((s) => knopf(s, `${Number(s)} %`))}
        {knopf(SONDERFALL, "Sonderfall")}
        {fuer && (
          <span className="ml-1 text-xs text-stone-600 dark:text-stone-400">
            gehört zu {fuer}
          </span>
        )}
      </div>

      {sonderfall && (
        <>
          <label htmlFor={id} className="sr-only">
            Steuerschlüssel, Konto {zeile}
          </label>
          <select
            id={id}
            value={schluessel}
            onChange={(e) => onChange(SONDERFALL + e.target.value)}
            className={feldKlasse}
          >
            <option value="">— Steuerschlüssel wählen —</option>
            {/* CLAUDE.md: Ein ungeprüfter Schlüssel wird beim Buchen sichtbar
                gekennzeichnet. Ein <option> trägt kein Markup, deshalb steht
                der Vermerk im Text und der ausführliche Satz darunter. */}
            {schluesselListe.map((s) => (
              <option key={s.schluessel} value={s.schluessel}>
                {s.schluessel} — {s.bezeichnung}
                {s.verifiziert ? "" : " (ungeprüft)"}
              </option>
            ))}
          </select>
          {gewaehlt && !gewaehlt.verifiziert && (
            <p className="text-xs text-amber-700 dark:text-amber-500">
              Dieser Steuerschlüssel ist noch nicht gegen die amtliche Vorgabe geprüft.
              Kennziffer und Steuersatz bitte vor der Voranmeldung kontrollieren.
            </p>
          )}
        </>
      )}

      {!sonderfall && wahl !== "" && (
        <p className="text-xs text-stone-600 dark:text-stone-400">
          {erkannt ? <>Erkannt: {erkannt}. </> : null}
          {herkunft === "BELEG"
            ? "Der Satz steht so auf dem gelesenen Beleg — bitte vergleichen."
            : herkunft === "UEBLICH"
              ? "Automatisch vorbelegt — bitte mit dem Beleg vergleichen."
              : null}
        </p>
      )}
    </div>
  );
}

export default function BuchenSeite() {
  // `useSearchParams` verlangt in dieser Next-Fassung eine Suspense-Grenze.
  return (
    <Suspense fallback={<p className="p-6 text-sm text-stone-500">Wird geladen …</p>}>
      <BuchenInhalt />
    </Suspense>
  );
}

function BuchenInhalt() {
  const heute = new Date().toISOString().slice(0, 10);

  // Vom Belegeingang kommend: Der Beleg liegt schon im Archiv und ist schon
  // zugeordnet — er wird hier NICHT ein zweites Mal hochgeladen. Betrag und
  // Datum kommen nur mit, wenn sie sicher gelesen wurden; der Belegeingang
  // reicht nichts Geratenes weiter.
  const suche = useSearchParams();
  const ausEingang = suche.get("beleg");
  // Das Datum vom Beleg ist das Belegdatum. Es wird auch als Datum der
  // Buchungszeile vorgeschlagen (MASKE-02): Meist ist der Tag der Rechnung der
  // Tag, an dem gebucht wird — beim Kassenbon und bei der sofort bezahlten
  // Online-Bestellung ist er zugleich der Tag der Zahlung.
  const datumAusBeleg = suche.get("datum");
  const betragAusBeleg = suche.get("betrag") ?? "";
  // Nennt der Beleg eine fremde Währung, kommt sein Betrag NICHT ins
  // Euro-Feld, sondern vorgetragen in die Umrechnung (WAEHRUNG-02).
  const fremdAusBeleg: FremdVorgabe | null =
    suche.get("fremd_betrag") && suche.get("fremd_waehrung")
      ? { betrag: suche.get("fremd_betrag")!, waehrung: suche.get("fremd_waehrung")! }
      : null;
  // Bei Reverse Charge weist die Rechnung keine Steuer aus. Ein vorbelegter
  // Satz würde aus dem Rechnungsbetrag eine Vorsteuer herausrechnen, die auf
  // dem Beleg gar nicht steht.
  const reverseCharge = suche.get("rc") === "1";

  const [positionen, setPositionen] = useState<PosForm[]>(() =>
    startpositionen(betragAusBeleg, reverseCharge),
  );
  const naechsteId = useRef(2);
  const [gegenkonto, setGegenkonto] = useState("");
  // Auf welcher Seite die Konten stehen. Das Gegenkonto steht auf der anderen.
  const [kontenSeite, setKontenSeite] = useState<"S" | "H">("S");
  const gegenSeite = kontenSeite === "S" ? "H" : "S";
  const seitenwort = (s: "S" | "H") => (s === "S" ? "Soll" : "Haben");

  const [datum, setDatum] = useState(datumAusBeleg ?? heute);
  const [belegdatum, setBelegdatum] = useState(datumAusBeleg ?? "");
  // Das Datum der Buchungszeile folgt dem Belegdatum, bis jemand es selbst
  // ändert. Danach bleibt es, wie es eingetragen wurde — eine im Januar
  // bezahlte Dezemberrechnung soll nicht zurückspringen.
  const datumBeruehrt = useRef(false);
  const belegdatumVorhanden = useRef(Boolean(datumAusBeleg));
  const [leistungsdatum, setLeistungsdatum] = useState("");
  // Beleg- und Leistungsdatum stehen eingeklappt unter der Buchungszeile —
  // aufgeklappt, sobald eines davon belegt ist.
  const [weitere, setWeitere] = useState(Boolean(datumAusBeleg));
  const [text, setText] = useState("");
  // Fremdwährung am Betragsfeld: offen, und was der Beleg dazu vorgibt.
  const [fremdOffen, setFremdOffen] = useState(Boolean(fremdAusBeleg));
  const [fremdVorgabe, setFremdVorgabe] = useState<FremdVorgabe | null>(fremdAusBeleg);
  // Nach dem Speichern steht die Schreibmarke wieder im Betrag: Wer einen
  // Stapel bucht, tippt weiter, ohne zur Maus zu greifen.
  const betragFeld = useRef<HTMLInputElement>(null);
  // -1 steht für das Gegenkonto.
  const [aktiveZeile, setAktiveZeile] = useState(0);

  const [schluesselListe, setSchluesselListe] = useState<SteuerschluesselEintrag[]>([]);
  const [kleinunternehmer, setKleinunternehmer] = useState(false);
  const [kontoInfo, setKontoInfo] = useState<Record<string, Konto | null>>({});
  const [vorschau, setVorschau] = useState<Vorschau | null>(null);
  const [fehler, setFehler] = useState("");
  const [erfolg, setErfolg] = useState("");
  const [nachtraeglich, setNachtraeglich] = useState<string[]>([]);
  const [laedt, setLaedt] = useState(false);

  // Dasselbe Bauteil wie überall, wo ein Beleg an einer Buchung hängt. Der
  // Aufruf steht nach `setFehler` — dorthin meldet es Fehler.
  const beleg = useBelegfeld(ausEingang, suche.get("name"), setFehler);

  // Der Stand der Maske für Rückrufe, die erst nach einer Serverantwort
  // laufen und dann nicht mit veralteten Werten entscheiden dürfen.
  const erstesKonto = useRef("");
  const positionenZahl = useRef(1);
  useEffect(() => {
    erstesKonto.current = positionen[0]?.konto ?? "";
    positionenZahl.current = positionen.length;
  }, [positionen]);

  // Was sich aus dem angehängten Beleg vortragen lässt. Gilt nur für den
  // Beleg, zu dem es geholt wurde — nach dem Buchen oder Wechseln des Belegs
  // zeigt die Maske den alten Vorschlag nicht weiter an.
  const [geholt, setGeholt] = useState<BelegBuchungsvorschlag | null>(null);
  const vorschlag = geholt && geholt.beleg.id === beleg.belegId ? geholt : null;
  const lesart = vorschlag?.beleg.lesart ?? null;

  /**
   * Trägt den Kontovorschlag ein. `nurLeeres`: beim automatischen Vortragen
   * wird nichts überschrieben, was der Nutzer schon eingegeben hat; der Knopf
   * „Vorschlag übernehmen" überschreibt.
   */
  const kontoUebernehmen = useCallback((k: KontoVorschlag, nurLeeres: boolean) => {
    // Steht schon ein Konto da, bleibt beim automatischen Vortragen ALLES
    // stehen — auch Seite und Gegenkonto. Ein halb übernommener Vorschlag
    // wäre ein Buchungssatz, den niemand so gewollt hat.
    if (nurLeeres && (erstesKonto.current.trim() !== "" || positionenZahl.current > 1)) return;
    setPositionen((alt) =>
      alt[0]
        ? [{ ...alt[0], konto: k.konto, steuer: steuerwahlAus(k.steuer) }, ...alt.slice(1)]
        : alt,
    );
    setGegenkonto(k.gegenkonto);
    setKontenSeite(k.seite);
  }, []);

  /** Trägt das vermutete Konto ein. Seite, Gegenkonto und Steuer bleiben,
   *  wie sie sind — die Vermutung weiß darüber nichts. */
  const vermutungUebernehmen = useCallback((v: KontoVermutung, nurLeeres: boolean) => {
    if (nurLeeres && (erstesKonto.current.trim() !== "" || positionenZahl.current > 1)) return;
    setPositionen((alt) => (alt[0] ? [{ ...alt[0], konto: v.konto }, ...alt.slice(1)] : alt));
  }, []);

  const belegIdFuerVorschlag = beleg.belegId;
  useEffect(() => {
    if (!belegIdFuerVorschlag) return;
    let abgebrochen = false;
    api
      .belegVorschlag(belegIdFuerVorschlag)
      .then((v) => {
        if (abgebrochen) return;
        setGeholt(v);
        const l = v.beleg.lesart;
        // Nur sicher Gelesenes wird vorgetragen, und nur in leere Felder.
        const betrag = l?.betrag_brutto;
        const fremd = fremdVom(l);
        if (fremd) {
          setFremdVorgabe(fremd);
          setFremdOffen(true);
        } else if (betrag?.zustand === "GELESEN" && betrag.wert) {
          const wert = betrag.wert.replace(".", ",");
          setPositionen((alt) =>
            alt[0] && alt[0].betrag.trim() === ""
              ? [{ ...alt[0], betrag: wert }, ...alt.slice(1)]
              : alt,
          );
        }
        const datumBeleg = l?.belegdatum;
        if (datumBeleg?.zustand === "GELESEN" && datumBeleg.wert) {
          const wert = datumBeleg.wert;
          if (!belegdatumVorhanden.current) {
            setBelegdatum(wert);
            belegdatumVorhanden.current = true;
            if (!datumBeruehrt.current) setDatum(wert);
          }
          setWeitere(true);
        }
        if (v.konto) {
          kontoUebernehmen(v.konto, true);
        } else if (v.vermutung) {
          vermutungUebernehmen(v.vermutung, true);
        }
        if (!v.konto && l?.reverse_charge) {
          // Die Rechnung weist keine Steuer aus — kein Satz wird vorbelegt.
          setPositionen((alt) =>
            alt[0] && alt[0].steuer === null
              ? [{ ...alt[0], steuer: "" }, ...alt.slice(1)]
              : alt,
          );
        }
      })
      // Kein Vorschlag ist kein Fehler der Buchung: Die Maske bleibt
      // benutzbar, nur vorgetragen wird nichts.
      .catch(() => undefined);
    return () => {
      abgebrochen = true;
    };
  }, [belegIdFuerVorschlag, kontoUebernehmen, vermutungUebernehmen]);

  useEffect(() => {
    api.steuerschluessel().then(setSchluesselListe).catch(() => undefined);
    api
      .ustStatus()
      .then((s) => setKleinunternehmer(Boolean(s.aktuell?.kleinunternehmer)))
      .catch(() => undefined);
  }, []);

  // Die wählbaren Sätze kommen aus den geprüften Steuerschlüsseln — hier
  // steht keine eigene Liste, die von den Stammdaten abweichen könnte.
  const saetze = useMemo(() => {
    const menge = new Set<string>();
    for (const s of schluesselListe) {
      if ((s.art === "VST" || s.art === "UST") && s.verifiziert && Number(s.steuersatz) > 0) {
        menge.add(s.steuersatz as string);
      }
    }
    return [...menge].sort((a, b) => Number(b) - Number(a));
  }, [schluesselListe]);

  // Kontoart und Bezeichnung zu jedem eingetragenen Konto. Daraus ergibt sich,
  // welcher Satz üblich ist — und die Bezeichnung steht da, bevor die
  // Vorschau sie liefert.
  const gesuchteKonten = [...positionen.map((p) => p.konto.trim()), gegenkonto.trim()]
    .filter((n) => /^\d{4,10}$/.test(n) && !(n in kontoInfo))
    .join(",");
  useEffect(() => {
    if (!gesuchteKonten) return;
    let abgebrochen = false;
    for (const nummer of gesuchteKonten.split(",")) {
      api
        .konten(nummer)
        .then((treffer) => {
          if (abgebrochen) return;
          const genau = treffer.find((k) => k.nummer === nummer) ?? null;
          setKontoInfo((alt) => ({ ...alt, [nummer]: genau }));
        })
        .catch(() => undefined);
    }
    return () => {
      abgebrochen = true;
    };
  }, [gesuchteKonten]);

  // Nennt der gelesene Beleg genau EINEN Steuersatz, ist das der bessere
  // Anhaltspunkt als „üblich bei diesem Konto". Zwei Sätze (19 % und 7 %)
  // heißen: aufteilen — dann wird nichts daraus abgeleitet.
  const belegSatz = useMemo(() => {
    if (lesart?.status !== "GELESEN" || lesart.reverse_charge) return null;
    const genannt = lesart.steuersaetze.filter((x) => Number(x) > 0);
    if (genannt.length !== 1) return null;
    return saetze.find((x) => Number(x) === Number(genannt[0])) ?? null;
  }, [lesart, saetze]);

  const aufgeteilt = positionen.length > 1;
  const infoGegen = kontoInfo[gegenkonto.trim()];
  // Die Steuer hängt am Sachkonto, nie an Bank oder Kasse. Wer wie beim
  // Buchen eines Kontoauszugs die Bank ins Feld „Konto" schreibt und den
  // Aufwand ins Gegenkonto, bekommt sie deshalb dort — ohne umzudenken.
  const steuerAmGegenkonto =
    !aufgeteilt &&
    Boolean(kontoInfo[(positionen[0]?.konto ?? "").trim()]?.geldkonto) &&
    Boolean(infoGegen) &&
    !infoGegen?.geldkonto;

  /** Das Konto, an dem die Steuer dieser Position hängt. */
  const traeger = useCallback(
    (p: PosForm): Konto | null | undefined =>
      steuerAmGegenkonto ? infoGegen : kontoInfo[p.konto.trim()],
    [steuerAmGegenkonto, infoGegen, kontoInfo],
  );

  /** Was vorbelegt wird, solange der Nutzer nichts gewählt hat. */
  const vorbelegung = useCallback(
    (info: Konto | null | undefined): { wahl: string; herkunft: "BELEG" | "UEBLICH" } => {
      if (
        belegSatz &&
        !kleinunternehmer &&
        info &&
        !info.geldkonto &&
        (info.art === "AUFWAND" || info.art === "ERTRAG")
      ) {
        return { wahl: belegSatz, herkunft: "BELEG" };
      }
      return { wahl: ueblicherSatz(info, saetze, kleinunternehmer) ?? "", herkunft: "UEBLICH" };
    },
    [belegSatz, saetze, kleinunternehmer],
  );

  /** Die wirksame Steuerwahl einer Position: die des Nutzers, sonst die Vorbelegung. */
  const wirksam = useCallback(
    (p: PosForm): string => p.steuer ?? vorbelegung(traeger(p)).wahl,
    [vorbelegung, traeger],
  );

  const vollstaendig = positionen.filter(istVollstaendig);
  // Halb ausgefüllt: Konto ohne Betrag oder umgekehrt. Wird weggelassen — aber
  // sichtbar, nicht stillschweigend.
  const unvollstaendig = positionen.filter(
    (p) => !istVollstaendig(p) && (p.konto.trim() !== "" || p.betrag.trim() !== ""),
  );
  // Der Betrag des Gegenkontos: die Summe der Konten, in ganzen Cent. Der
  // Server rechnet mit `Decimal` nach und lehnt ab, was nicht aufgeht.
  const summeCent = vollstaendig.reduce((s, p) => s + alsCent(p.betrag), 0);

  /**
   * Was an Vorschau und Buchung geht — an EINER Stelle, damit nie etwas
   * gebucht wird, das die Vorschau nicht gezeigt hat.
   */
  const alsNutzlast = useCallback((): BuchungsZeile[] | null => {
    const gegen = gegenkonto.trim();
    const voll = positionen.filter(istVollstaendig);
    const summe = voll.reduce((s, p) => s + alsCent(p.betrag), 0);
    if (!gegen || voll.length === 0 || summe <= 0) return null;
    const mitSteuer = (zeile: BuchungsZeile, wahl: string): BuchungsZeile => {
      if (wahl.startsWith(SONDERFALL)) {
        return { ...zeile, steuerschluessel: wahl.slice(SONDERFALL.length) || null };
      }
      return wahl ? { ...zeile, steuersatz: wahl } : zeile;
    };
    const zeilen: BuchungsZeile[] = voll.map((p) => {
      const zeile: BuchungsZeile = {
        konto: p.konto.trim(),
        soll_haben: kontenSeite,
        betrag: p.betrag,
      };
      return steuerAmGegenkonto ? zeile : mitSteuer(zeile, wirksam(p));
    });
    const gegenzeile: BuchungsZeile = {
      konto: gegen,
      soll_haben: gegenSeite,
      betrag: ausCent(summe),
    };
    zeilen.push(steuerAmGegenkonto ? mitSteuer(gegenzeile, wirksam(voll[0])) : gegenzeile);
    return zeilen;
  }, [positionen, gegenkonto, kontenSeite, gegenSeite, wirksam, steuerAmGegenkonto]);

  const vorschauHolen = useCallback(async () => {
    const zeilen = alsNutzlast();
    if (!zeilen) {
      setVorschau(null);
      return;
    }
    try {
      setVorschau(
        await api.vorschau({
          zeilen,
          datum,
          belegdatum: belegdatum || null,
          leistungsdatum: leistungsdatum || null,
          // Erst damit kann die Vorschau melden, dass der Beleg einen anderen
          // Steuersatz nennt als der gewählte (S1.3).
          beleg_id: beleg.belegId,
        }),
      );
      setFehler("");
    } catch (f) {
      setVorschau(null);
      // 422 trägt hier eine Auskunft, die der Nutzer braucht — etwa, dass
      // ein Zahlungsmittelkonto keine Steuer trägt.
      if (f instanceof ApiFehler) setFehler(f.message);
    }
  }, [alsNutzlast, datum, belegdatum, leistungsdatum, beleg.belegId]);

  useEffect(() => {
    const zeit = setTimeout(vorschauHolen, 400);
    return () => clearTimeout(zeit);
  }, [vorschauHolen]);

  function positionAendern(id: number, aenderung: Partial<PosForm>) {
    setPositionen((alt) => alt.map((p) => (p.id === id ? { ...p, ...aenderung } : p)));
  }

  function positionHinzufuegen() {
    setPositionen((alt) => [
      ...alt,
      { id: naechsteId.current++, konto: "", betrag: "", steuer: null },
    ]);
  }

  function positionEntfernen(id: number) {
    setPositionen((alt) => (alt.length <= 1 ? alt : alt.filter((p) => p.id !== id)));
  }

  async function absenden(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setErfolg("");
    setNachtraeglich([]);
    const zeilen = alsNutzlast();
    if (!zeilen) {
      setFehler("Bitte Konto, Gegenkonto und Betrag angeben.");
      return;
    }
    setLaedt(true);
    try {
      const ergebnis = await api.buchen({
        zeilen,
        datum,
        belegdatum: belegdatum || null,
        leistungsdatum: leistungsdatum || null,
        buchungstext: text,
        beleg_id: beleg.belegId,
      });
      setErfolg(`Gebucht: ${text}${beleg.belegId ? " (mit Beleg)" : ""}`);
      // Hinweise, die auch die Vorschau schon gezeigt hätte. Sie stehen hier
      // noch einmal, weil eine gebuchte Buchung unveränderbar ist — wer den
      // Hinweis erst später sieht, kann nur noch stornieren.
      setNachtraeglich(ergebnis.warnungen ?? []);
      abraeumen();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  /** Die Maske auf Anfang. Nach dem Buchen und beim Verwerfen dasselbe. */
  function abraeumen() {
    // Gegenkonto und Seite bleiben stehen: Wer zehn Belege hintereinander
    // gegen dieselbe Bank bucht, will sie nicht zehnmal eintragen.
    setPositionen(startpositionen());
    naechsteId.current = 2;
    setText("");
    setFremdOffen(false);
    setFremdVorgabe(null);
    setBelegdatum("");
    belegdatumVorhanden.current = false;
    // Das Datum bleibt stehen (Stapel vom selben Tag), folgt aber dem
    // nächsten Beleg wieder.
    datumBeruehrt.current = false;
    setLeistungsdatum("");
    setVorschau(null);
    setAktiveZeile(0);
    setWeitere(false);
    beleg.zuruecksetzen();
    betragFeld.current?.focus();
  }

  // Ist überhaupt etwas da, das sich verwerfen ließe?
  const angefangen = Boolean(
    // Das Gegenkonto zählt nicht: Es bleibt nach dem Buchen absichtlich stehen.
    text || beleg.belegId || belegdatum || leistungsdatum ||
      positionen.some((p) => p.konto || p.betrag || p.steuer),
  );

  function verwerfen() {
    // Nur die Eingabe, nicht der Beleg: Der liegt im Archiv und bleibt dort
    // (§ 147 AO). Gelöst wird die ZUORDNUNG zu dieser Buchung.
    abraeumen();
    setGegenkonto("");
    setKontenSeite("S");
    setNachtraeglich([]);
    setFehler("");
    setErfolg("");
  }

  // Die Vorschau kennt nur die vollständigen Konten, in derselben Reihenfolge,
  // und danach das Gegenkonto.
  const vorschauIndexVon = (id: number) => vollstaendig.findIndex((p) => p.id === id);
  const aktiveId = positionen[aktiveZeile]?.id;
  const vorschauIndex =
    aktiveZeile < 0
      ? vollstaendig.length
      : aktiveId === undefined
        ? -1
        : vorschauIndexVon(aktiveId);
  const hint = vorschau?.zeilen[vorschauIndex >= 0 ? vorschauIndex : 0] ?? null;
  const angezeigterHint = hint?.hint ?? vorschau?.hint ?? null;

  const beschriftung = "text-sm font-medium text-stone-800 dark:text-stone-200";
  const eingabe =
    "rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100";
  // Die Buchungszeile: Umsatz · S/H · Konto · Gegenkonto · Datum · Text.
  const zeilenraster =
    "grid items-start gap-x-2 gap-y-3 sm:grid-cols-2 lg:grid-cols-[7.5rem_3.25rem_minmax(0,1fr)_minmax(0,1fr)_9.75rem_minmax(0,1.3fr)]";

  /** Die Steuerknöpfe einer Position. */
  const steuerwahl = (p: PosForm, nr: number) => {
    const info = traeger(p);
    const vi = vorschauIndexVon(p.id);
    // Hängt die Steuer am Gegenkonto, steht ihr Ergebnis in dessen Zeile —
    // der letzten der Vorschau.
    const vz =
      vi < 0 ? undefined : vorschau?.zeilen[steuerAmGegenkonto ? vollstaendig.length : vi];
    return (
      <SteuerWahl
        id={`bu-${p.id}`}
        zeile={nr}
        wahl={wirksam(p)}
        herkunft={p.steuer !== null ? "NUTZER" : vorbelegung(info).herkunft}
        fuer={info ? `${info.nummer} ${info.bezeichnung.slice(0, 28)}` : undefined}
        ueblich={ueblicherSatz(info, saetze, kleinunternehmer)}
        saetze={saetze}
        schluesselListe={schluesselListe}
        erkannt={
          vz?.steuerschluessel
            ? `${vz.steuerschluessel} — ${vz.steuerschluessel_bezeichnung ?? ""}`
            : null
        }
        onChange={(wahl) => positionAendern(p.id, { steuer: wahl })}
      />
    );
  };

  return (
    <div className="mx-auto w-full max-w-6xl p-6">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Neue Buchung</h1>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/belege" className="underline underline-offset-4">Belege</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
          <Link href="/konten" className="underline underline-offset-4">Konten</Link>
        </nav>
      </header>

      <form onSubmit={absenden} noValidate>
        {/* ---------------- Eingabe ---------------- */}
        <div className="flex flex-col gap-4">
            {fehler && <Meldung>{fehler}</Meldung>}
            {erfolg && <Meldung art="erfolg">{erfolg}</Meldung>}
            {nachtraeglich.map((w, i) => (
              <Meldung key={i} art="hinweis">
                {w}
              </Meldung>
            ))}
            {(reverseCharge || lesart?.reverse_charge) && (
              <Meldung art="hinweis">
                Der Beleg nennt Reverse Charge (§ 13b UStG). Deshalb ist kein Steuersatz
                vorbelegt — den passenden Steuerschlüssel bitte unter „Sonderfall“
                wählen.
              </Meldung>
            )}

            {vorschlag && (
              <section
                aria-live="polite"
                className="rounded-lg border border-sky-200 bg-sky-50 p-4 text-sm text-sky-950 dark:border-sky-900 dark:bg-sky-950 dark:text-sky-100"
              >
                <h2 className="mb-1 text-xs font-semibold uppercase tracking-wider text-sky-800 dark:text-sky-300">
                  Aus dem Beleg
                </h2>
                {lesart?.status === "GELESEN" ? (
                  <p>
                    {lesart.betrag_brutto.zustand === "GELESEN" && lesart.betrag_brutto.wert
                      ? `Betrag ${lesart.betrag_brutto.wert.replace(".", ",")} €`
                      : "Betrag nicht sicher gelesen"}
                    {lesart.belegdatum.zustand === "GELESEN" && lesart.belegdatum.wert
                      ? ` · Belegdatum ${lesart.belegdatum.wert.split("-").reverse().join(".")}`
                      : " · Belegdatum nicht sicher gelesen"}
                    {lesart.steuersaetze.length > 0
                      ? ` · nennt ${lesart.steuersaetze.map((x) => `${x} %`).join(" und ")}`
                      : ""}
                    .
                  </p>
                ) : (
                  <p>{lesart?.begruendung ?? "Dieser Beleg ließ sich nicht auslesen."}</p>
                )}
                {lesart?.status === "GELESEN" && lesart.quelle === "OCR" && (
                  <p className="mt-1 text-amber-800 dark:text-amber-400">
                    Per Texterkennung gelesen
                    {lesart.konfidenz
                      ? ` (Sicherheit ${Math.round(Number(lesart.konfidenz))} %)`
                      : ""}
                    , nicht abgelesen — einzelne Ziffern können falsch sein. Bitte mit dem
                    Beleg vergleichen.
                  </p>
                )}
                {vorschlag.konto ? (
                  <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
                    <p>
                      <span className="font-medium">
                        Vorschlag: {vorschlag.konto.konto}{" "}
                        {vorschlag.konto.konto_bezeichnung.slice(0, 30)} an{" "}
                        {vorschlag.konto.gegenkonto}{" "}
                        {vorschlag.konto.gegenkonto_bezeichnung.slice(0, 20)}
                      </span>{" "}
                      — {vorschlag.konto_grund} Zuletzt am{" "}
                      {vorschlag.konto.zuletzt_am.split("-").reverse().join(".")}: „
                      {vorschlag.konto.zuletzt_text.slice(0, 60)}“.
                    </p>
                    <button
                      type="button"
                      onClick={() => vorschlag.konto && kontoUebernehmen(vorschlag.konto, false)}
                      className="rounded-md border border-sky-700 px-2.5 py-1 text-sm hover:bg-sky-100 dark:border-sky-500 dark:hover:bg-sky-900"
                    >
                      Vorschlag übernehmen
                    </button>
                  </div>
                ) : vorschlag.vermutung ? (
                  <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
                    <p>
                      <span className="font-medium">
                        Vermutung: {vorschlag.vermutung.konto}{" "}
                        {vorschlag.vermutung.konto_bezeichnung.slice(0, 30)}
                      </span>{" "}
                      ({vorschlag.vermutung.kategorie}) — auf dem Beleg steht „
                      {vorschlag.vermutung.stichworte.join("“, „")}“. Von diesem
                      Aussteller ist noch nichts gebucht; die Zuordnung nach Stichwort
                      ist ungeprüft. Bitte prüfen.
                    </p>
                    <button
                      type="button"
                      onClick={() =>
                        vorschlag.vermutung && vermutungUebernehmen(vorschlag.vermutung, false)
                      }
                      className="rounded-md border border-sky-700 px-2.5 py-1 text-sm hover:bg-sky-100 dark:border-sky-500 dark:hover:bg-sky-900"
                    >
                      Vermutung übernehmen
                    </button>
                  </div>
                ) : (
                  <p className="mt-2 text-sky-900 dark:text-sky-200">
                    Kein Kontovorschlag: {vorschlag.konto_grund}
                  </p>
                )}
              </section>
            )}

            {/* ---- Buchungszeile ---- */}
            <fieldset className="flex flex-col gap-3 rounded-lg border border-stone-300 bg-white p-4 shadow-sm dark:border-stone-700 dark:bg-stone-900">
              <legend className="px-1 text-sm font-medium text-stone-800 dark:text-stone-200">
                Buchungszeile
              </legend>

              <div className={zeilenraster}>
                <div className="flex flex-col gap-1.5" onFocus={() => setAktiveZeile(0)}>
                  <span className="flex items-center justify-between gap-2">
                    <label htmlFor="umsatz" className={beschriftung}>
                      {aufgeteilt ? "Teilbetrag 1" : "Umsatz"}
                    </label>
                    <FremdwaehrungKnopf
                      offen={fremdOffen}
                      onClick={() => setFremdOffen((o) => !o)}
                      hervorheben={Boolean(fremdVorgabe)}
                      steuert="fremdwaehrung"
                    />
                  </span>
                  <input
                    id="umsatz"
                    ref={betragFeld}
                    value={positionen[0]?.betrag ?? ""}
                    onChange={(e) =>
                      positionen[0] && positionAendern(positionen[0].id, { betrag: e.target.value })
                    }
                    inputMode="decimal"
                    placeholder="0,00"
                    title="Bruttobetrag in Euro, wie er auf dem Beleg steht. Rechnung in Dollar, Pfund oder Franken: der Knopf $ £ Fr. rechnet um."
                    autoFocus
                    className={`zahlen text-right ${eingabe}`}
                  />
                </div>

                <div className="flex flex-col gap-1.5">
                  <span className={beschriftung}>S/H</span>
                  <button
                    type="button"
                    onClick={() => setKontenSeite(gegenSeite)}
                    aria-label={`Konto steht im ${seitenwort(kontenSeite)}, Gegenkonto im ${seitenwort(gegenSeite)}. Soll und Haben tauschen`}
                    title={`Konto im ${seitenwort(kontenSeite)}, Gegenkonto im ${seitenwort(gegenSeite)} — klicken dreht beides um`}
                    className="zahlen rounded-md border border-stone-300 bg-stone-50 px-2 py-2 font-semibold text-stone-900 shadow-sm hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-100 dark:hover:bg-stone-700"
                  >
                    {kontenSeite}
                  </button>
                </div>

                <KontoFeld
                  label={`Konto${aufgeteilt ? " 1" : ""} (${seitenwort(kontenSeite)})`}
                  wert={positionen[0]?.konto ?? ""}
                  onChange={(nummer) =>
                    positionen[0] && positionAendern(positionen[0].id, { konto: nummer })
                  }
                  onFocusZeile={() => setAktiveZeile(0)}
                  bezeichnung={kontoInfo[(positionen[0]?.konto ?? "").trim()]?.bezeichnung}
                />

                <KontoFeld
                  label={`Gegenkonto (${seitenwort(gegenSeite)})`}
                  wert={gegenkonto}
                  onChange={setGegenkonto}
                  onFocusZeile={() => setAktiveZeile(-1)}
                  bezeichnung={infoGegen?.bezeichnung}
                />

                <div className="flex flex-col gap-1.5">
                  <label htmlFor="buchungsdatum" className={beschriftung}>
                    Datum
                  </label>
                  <input
                    id="buchungsdatum"
                    type="date"
                    value={datum}
                    onChange={(e) => {
                      datumBeruehrt.current = true;
                      setDatum(e.target.value);
                    }}
                    required
                    title="Buchungsdatum — vorgeschlagen ist das Belegdatum. Bei Bank und Kasse der Tag der Zahlung. Bestimmt Jahr und Voranmeldungszeitraum."
                    className={eingabe}
                  />
                </div>

                <div className="flex flex-col gap-1.5 sm:col-span-2 lg:col-span-1">
                  <label htmlFor="buchungstext" className={beschriftung}>
                    Buchungstext
                  </label>
                  <input
                    id="buchungstext"
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    required
                    maxLength={500}
                    placeholder="z. B. Bürobedarf Rechnung 2026-114"
                    className={eingabe}
                  />
                </div>
              </div>

              {fremdOffen && (
                <FremdwaehrungFeld
                  key={fremdVorgabe ? `${fremdVorgabe.betrag}-${fremdVorgabe.waehrung}` : "leer"}
                  id="fremdwaehrung"
                  datum={datum}
                  vorgabe={fremdVorgabe}
                  onSchliessen={() => {
                    setFremdOffen(false);
                    betragFeld.current?.focus();
                  }}
                  onUebernehmen={(euro, notiz) => {
                    if (positionen[0]) positionAendern(positionen[0].id, { betrag: euro });
                    // Die Umrechnung gehört zur Buchung: Fremdbetrag, Kurs und
                    // Quelle stehen danach im Buchungstext, nachlesbar im Journal.
                    setText((alt) => notizAnhaengen(alt, notiz, 500));
                    setFremdOffen(false);
                    betragFeld.current?.focus();
                  }}
                />
              )}

              {positionen[0] && steuerwahl(positionen[0], 1)}

              {/* ---- Aufteilung: weitere Konten gegen dasselbe Gegenkonto ---- */}
              {positionen.slice(1).map((p, j) => {
                const i = j + 1;
                return (
                  <div
                    key={p.id}
                    className="grid items-start gap-2 border-t border-stone-200 pt-3 sm:grid-cols-2 lg:grid-cols-[7.5rem_3.25rem_minmax(0,1fr)_minmax(0,2fr)_2.25rem] dark:border-stone-800"
                    onFocus={() => setAktiveZeile(i)}
                  >
                    <div className="flex flex-col gap-1.5">
                      <label htmlFor={`betrag-${p.id}`} className={beschriftung}>
                        Teilbetrag {i + 1}
                      </label>
                      <input
                        id={`betrag-${p.id}`}
                        value={p.betrag}
                        onChange={(e) => positionAendern(p.id, { betrag: e.target.value })}
                        inputMode="decimal"
                        placeholder="0,00"
                        className={`zahlen text-right ${eingabe}`}
                      />
                    </div>
                    <span className="zahlen hidden pt-9 text-center text-stone-500 lg:block">
                      {kontenSeite}
                    </span>
                    <KontoFeld
                      label={`Konto ${i + 1} (${seitenwort(kontenSeite)})`}
                      wert={p.konto}
                      onChange={(nummer) => positionAendern(p.id, { konto: nummer })}
                      onFocusZeile={() => setAktiveZeile(i)}
                      bezeichnung={kontoInfo[p.konto.trim()]?.bezeichnung}
                    />
                    <div className="lg:pt-7">{steuerwahl(p, i + 1)}</div>
                    <button
                      type="button"
                      onClick={() => positionEntfernen(p.id)}
                      aria-label={`Konto ${i + 1} entfernen`}
                      title="Konto entfernen"
                      className="h-10 rounded-md border border-stone-300 text-stone-600 hover:bg-stone-100 lg:mt-[1.625rem] dark:border-stone-700 dark:text-stone-400 dark:hover:bg-stone-800"
                    >
                      ×
                    </button>
                  </div>
                );
              })}

              <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-stone-200 pt-3 text-sm dark:border-stone-800">
                <button
                  type="button"
                  onClick={positionHinzufuegen}
                  className="rounded-md border border-stone-300 px-3 py-1.5 hover:bg-stone-100 dark:border-stone-700 dark:hover:bg-stone-800"
                >
                  + Auf weiteres Konto aufteilen
                </button>
                {aufgeteilt && (
                  <span className="text-stone-700 dark:text-stone-300">
                    Summe{" "}
                    <output aria-label="Betrag des Gegenkontos" className="zahlen font-medium">
                      {summeCent > 0 ? ausCent(summeCent) : "–"}
                    </output>{" "}
                    € an Gegenkonto {gegenkonto.trim() || "…"}
                  </span>
                )}
                <span className="text-xs text-stone-600 dark:text-stone-400">
                  Betrag brutto. Die Steuer wird herausgerechnet und hängt am Sachkonto, nie
                  an Bank oder Kasse.
                </span>
              </div>


              <details
                open={weitere}
                onToggle={(e) => setWeitere(e.currentTarget.open)}
                className="text-sm"
              >
                <summary className="cursor-pointer text-stone-700 underline-offset-4 hover:underline dark:text-stone-300">
                  Weitere Angaben: Belegdatum, Leistungsdatum
                </summary>
                <div className="mt-3 grid gap-3 sm:grid-cols-2">
                  <Feld
                    label="Belegdatum"
                    type="date"
                    value={belegdatum}
                    onChange={(e) => {
                      const wert = e.target.value;
                      setBelegdatum(wert);
                      belegdatumVorhanden.current = Boolean(wert);
                      if (wert && !datumBeruehrt.current) setDatum(wert);
                    }}
                    hinweis="Datum der Rechnung. Es wird als Datum der Buchungszeile übernommen, solange dort nichts anderes eingetragen ist."
                  />
                  <Feld
                    label="Leistungsdatum"
                    type="date"
                    value={leistungsdatum}
                    onChange={(e) => setLeistungsdatum(e.target.value)}
                    hinweis="Wann die Leistung erbracht wurde. Bestimmt den Zeitraum der Umsatzsteuer-Voranmeldung (§ 13 Abs. 1 Nr. 1a S. 1 UStG). Ohne Angabe zählt das Buchungsdatum."
                  />
                </div>
              </details>

              {unvollstaendig.length > 0 && (
                <Meldung art="hinweis">
                  {unvollstaendig.length === 1
                    ? "Ein Konto ist"
                    : `${unvollstaendig.length} Konten sind`}{" "}
                  unvollständig und wird beim Buchen weggelassen. Jedes braucht eine
                  Kontonummer und einen Betrag.
                </Meldung>
              )}
            </fieldset>
        </div>

        {/* Ist der Beleg aufgeklappt, bekommt er die breitere Spalte: Ein
            Drittel der Seite reicht für den Buchungssatz, aber nicht, um eine
            Rechnung zu lesen. */}
        <div
          className={`mt-6 grid gap-6 ${
            beleg.vorschauOffen ? "lg:grid-cols-5" : "lg:grid-cols-3"
          }`}
        >
          <div className="flex flex-col gap-4 lg:col-span-2">
            {/* ---- Beleg ---- */}
            <BelegFeld griff={beleg} />

            <div className="flex flex-wrap items-center gap-3">
              <Knopf type="submit" laedt={laedt} disabled={!vorschau?.ausgeglichen}>
                Buchung speichern
              </Knopf>
              {angefangen && (
                <button
                  type="button"
                  onClick={verwerfen}
                  className="text-sm text-stone-600 underline underline-offset-4 hover:text-red-700 dark:text-stone-400"
                >
                  Eingabe verwerfen
                </button>
              )}
              {ausEingang && (
                <Link
                  href="/belege"
                  className="text-sm text-stone-600 underline underline-offset-4 hover:text-teal-700 dark:text-stone-400"
                >
                  Zurück zum Belegeingang
                </Link>
              )}
            </div>
            <p className="text-xs text-stone-600 dark:text-stone-400">
              Nach dem Speichern ist die Buchung unveränderbar — eine Korrektur ist nur
              als Storno mit Gegenbuchung möglich, so verlangt es die GoBD.
            </p>
          </div>

          {/* ---------------- Vorschau und Erklärung ---------------- */}
          <div
            className={`flex flex-col gap-4 ${beleg.vorschauOffen ? "lg:col-span-3" : ""}`}
          >
            <BelegVorschau griff={beleg} />
            <section
              aria-live="polite"
              className="rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900"
            >
              <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-500">
                Buchungssatz
              </h2>
              {!vorschau ? (
                <p className="text-sm text-stone-500">
                  Konto, Gegenkonto und Betrag eingeben — der Buchungssatz erscheint
                  hier, bevor etwas gespeichert wird.
                </p>
              ) : (
                <>
                  <table className="w-full text-sm">
                    <caption className="sr-only">
                      Vorschau des Buchungssatzes mit Soll- und Habenpositionen
                    </caption>
                    <thead>
                      <tr className="border-b border-stone-200 text-left text-xs uppercase text-stone-500 dark:border-stone-700">
                        <th scope="col" className="pb-2">Konto</th>
                        <th scope="col" className="pb-2 text-right">Soll</th>
                        <th scope="col" className="pb-2 text-right">Haben</th>
                      </tr>
                    </thead>
                    <tbody>
                      {vorschau.positionen.map((p) => (
                        <tr
                          key={p.position_nr}
                          className="border-b border-stone-100 dark:border-stone-800"
                        >
                          <td className="py-1.5 pr-2">
                            <span className="zahlen">{p.konto_nr}</span>
                            <span className="block text-xs text-stone-600 dark:text-stone-400">
                              {p.konto_bezeichnung?.slice(0, 30)}
                            </span>
                          </td>
                          <td className="zahlen py-1.5 text-right align-top">
                            {p.soll_haben === "S" ? p.betrag : ""}
                          </td>
                          <td className="zahlen py-1.5 text-right align-top">
                            {p.soll_haben === "H" ? p.betrag : ""}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr className="font-medium">
                        <th scope="row" className="py-2 text-left">Summe</th>
                        <td className="zahlen py-2 text-right">{vorschau.summe_soll}</td>
                        <td className="zahlen py-2 text-right">{vorschau.summe_haben}</td>
                      </tr>
                    </tfoot>
                  </table>

                  <p
                    className={
                      "mt-2 text-sm " +
                      (vorschau.ausgeglichen
                        ? "text-teal-800 dark:text-teal-400"
                        : "text-amber-800 dark:text-amber-500")
                    }
                  >
                    {vorschau.ausgeglichen
                      ? "Soll und Haben stimmen überein."
                      : `Differenz ${vorschau.differenz} € — der Satz geht noch nicht auf.`}
                  </p>
                </>
              )}
            </section>

            {/* Fester Platz für den Erklär-Hint (S1.8) — auch vor der ersten
                Eingabe vorhanden, sonst entsteht er nie. */}
            <Hinweistafel
              hint={angezeigterHint}
              vorspann={
                hint ? (
                  <>
                    {hint.konto_nr} {hint.konto_bezeichnung?.slice(0, 34)}
                  </>
                ) : undefined
              }
            />

            {vorschau && vorschau.warnungen.length > 0 && (
              <Meldung art="hinweis">
                <ul className="list-disc space-y-1 pl-4">
                  {vorschau.warnungen.map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              </Meldung>
            )}
          </div>
        </div>
      </form>
    </div>
  );
}

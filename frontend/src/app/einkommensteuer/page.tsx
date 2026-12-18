"use client";

import Link from "next/link";
import { Fragment, useEffect, useState, useSyncExternalStore } from "react";

import {
  ApiFehler,
  api,
  type Einkommensteuer,
  type EstNachweis,
  type EstPosten,
  type EstSammlung,
  type Gewinneinkunftsart,
  type Veranlagung,
  type ArbeitslohnEingabe,
} from "@/lib/api";
import { Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/** Die Steuer kommt in vollen Euro (§ 32a Abs. 1 Satz 6 EStG). */
function ganzeEuro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", { maximumFractionDigits: 0 });
}

const BLOCKNAME: Record<Einkommensteuer["zeilen"][number]["block"], string> = {
  EINKUENFTE: "1 · Einkünfte aus den sieben Einkunftsarten",
  GESAMTBETRAG: "Von der Summe zum Gesamtbetrag der Einkünfte",
  EINKOMMEN: "Vom Gesamtbetrag zum Einkommen",
  ZVE: "Vom Einkommen zum zu versteuernden Einkommen",
};

const GEWINNARTEN: [Gewinneinkunftsart, string, string][] = [
  ["GEWERBE", "Gewerbebetrieb", "§ 15 EStG"],
  ["SELBSTAENDIG", "Selbständige Arbeit", "§ 18 EStG"],
  ["LAND_FORST", "Land- und Forstwirtschaft", "§ 13 EStG"],
];

const VERANLAGUNGEN: [Veranlagung, string, string][] = [
  ["EINZEL", "Einzelveranlagung", "Grundtarif"],
  ["ZUSAMMEN", "Zusammenveranlagung", "Splitting-Verfahren"],
];

// Nur die beiden Auswahlen werden gemerkt, und nur in diesem Browser.
// Die Beträge nicht: Lohn, Mieten und Kinder sind private Verhältnisse.
const MERKER = "fibuklar.est.gewinn_einkunftsart";
const MERKER_VERANLAGUNG = "fibuklar.est.veranlagung";

function gemerkt<T extends string>(schluessel: string, erlaubt: readonly T[]): T | null {
  try {
    const wert = window.localStorage.getItem(schluessel);
    return erlaubt.includes(wert as T) ? (wert as T) : null;
  } catch {
    // Ohne Speicher wird die Frage eben jedes Mal gestellt.
    return null;
  }
}

function merken(schluessel: string, wert: string) {
  try {
    window.localStorage.setItem(schluessel, wert);
  } catch {
    // Ohne Speicher gilt die Wahl nur für diesen Besuch.
  }
}

const gemerkteArt = () => gemerkt(MERKER, GEWINNARTEN.map(([s]) => s));
const gemerkteVeranlagung = () =>
  gemerkt(MERKER_VERANLAGUNG, VERANLAGUNGEN.map(([s]) => s));

// Der Merker ändert sich nur durch diese Seite selbst — nichts zu abonnieren.
const nichtsAbonnieren = () => () => {};

/**
 * Einkommensteuer: vom Gewinn zum zu versteuernden Einkommen und zur Steuer.
 *
 * Die Seite ist zum Verstehen gebaut. Sie zeigt das Schema des Finanzamts
 * (§ 2 EStG, R 2 Abs. 1 EStR) vollständig, auch die Zeilen, in denen bei den
 * meisten nichts steht — wer eine Zeile nicht sieht, weiß nicht, dass es sie
 * gibt. Aus der Buchhaltung kommt genau eine Zahl, der Gewinn; alles andere
 * wird eingetragen und nach jeder Eingabe vom Server neu gerechnet.
 *
 * Gerechnet wird nicht im Browser: Hier stünde Gleitkomma, dort `Decimal`.
 */
export default function EinkommensteuerSeite() {
  const heute = new Date();
  // Voreinstellung ist das Vorjahr: Die Erklärung macht man rückwirkend.
  const [jahr, setJahr] = useState(heute.getFullYear() - 1);
  // Auf dem Server gibt es keinen Merker; erst der Browser kennt ihn.
  const artGemerkt = useSyncExternalStore(nichtsAbonnieren, gemerkteArt, () => null);
  const [gewaehlt, setGewaehlt] = useState<Gewinneinkunftsart | null>(null);
  const art = gewaehlt ?? artGemerkt;
  // Ohne Wahl gilt die Einzelveranlagung — der Fall ohne Voraussetzungen.
  const veranlagungGemerkt = useSyncExternalStore(
    nichtsAbonnieren,
    gemerkteVeranlagung,
    () => null,
  );
  const [veranlagungGewaehlt, setVeranlagungGewaehlt] = useState<Veranlagung | null>(null);
  const veranlagung: Veranlagung = veranlagungGewaehlt ?? veranlagungGemerkt ?? "EINZEL";
  const [eingaben, setEingaben] = useState<Record<string, string>>({});
  // Arbeitslohn je Person; die zweite gilt nur bei Zusammenveranlagung —
  // jeder Ehegatte hat seinen eigenen Arbeitnehmer-Pauschbetrag (§ 9a EStG).
  const [lohn, setLohn] = useState<ArbeitslohnEingabe[]>([
    { einnahmen: "", werbungskosten: "", gewerkschaft: "" },
    { einnahmen: "", werbungskosten: "", gewerkschaft: "" },
  ]);
  const personen = veranlagung === "ZUSAMMEN" ? 2 : 1;
  function lohnAendern(i: number, feld: keyof ArbeitslohnEingabe, wert: string) {
    setLohn((alt) => alt.map((p, j) => (j === i ? { ...p, [feld]: wert } : p)));
  }
  const [daten, setDaten] = useState<Einkommensteuer | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(false);
  // Zählt hoch, wenn die Belegsammlung geändert wurde — dann neu laden.
  const [stand, setStand] = useState(0);
  // Die Belegsammlung hängt nicht an der Aufstellung: Sie soll auch dastehen,
  // wenn für das Jahr noch nicht gerechnet werden kann (kein EÜR-Formular,
  // keine Einkunftsart gewählt). Gesammelt wird das ganze Jahr über.
  const [sammlung, setSammlung] = useState<{
    jahr: number;
    sammlung: EstSammlung[];
    posten: EstPosten[];
    nachweise_ohne_posten: EstNachweis[];
  } | null>(null);

  useEffect(() => {
    let abgebrochen = false;
    api
      .estSammlung(jahr)
      .then((d) => {
        if (!abgebrochen) setSammlung(d);
      })
      .catch(() => {
        if (!abgebrochen) setSammlung(null);
      });
    return () => {
      abgebrochen = true;
    };
  }, [jahr, stand]);

  function artWaehlen(neu: Gewinneinkunftsart) {
    setGewaehlt(neu);
    // Die gewählte Zeile kommt ab jetzt aus der Buchhaltung; ein dort
    // getippter Betrag würde vom Server abgelehnt.
    setEingaben((alt) => {
      const rest = { ...alt };
      delete rest[neu];
      return rest;
    });
    merken(MERKER, neu);
  }

  function veranlagungWaehlen(neu: Veranlagung) {
    setVeranlagungGewaehlt(neu);
    merken(MERKER_VERANLAGUNG, neu);
  }

  useEffect(() => {
    if (!art) return;
    let abgebrochen = false;
    // Kurz warten, damit nicht jeder Tastendruck eine Anfrage auslöst.
    const warten = window.setTimeout(() => {
      const gefuellt = Object.fromEntries(
        Object.entries(eingaben).filter(
          // Die Zeile wird aus dem Arbeitslohn gerechnet, nicht eingetippt.
          ([schluessel, wert]) => wert.trim() !== "" && schluessel !== "NICHTSELBSTAENDIG",
        ),
      );
      setLaedt(true);
      api
        .einkommensteuerErmitteln(jahr, art, veranlagung, gefuellt, lohn.slice(0, personen))
        .then((d) => {
          if (abgebrochen) return;
          setDaten(d);
          setFehler("");
        })
        .catch((f) => {
          if (abgebrochen) return;
          // Die letzte gültige Aufstellung bleibt stehen. Sonst verschwände
          // bei einem Tippfehler das Feld, in dem man ihn korrigieren will.
          // Aber nur die DESSELBEN Jahres: Unter „2026 lässt sich nicht
          // rechnen" die Zahlen von 2025 stehen zu lassen, wäre eine Falle.
          setDaten((alt) => (alt && alt.veranlagungszeitraum === jahr ? alt : null));
          setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
        })
        .finally(() => {
          if (!abgebrochen) setLaedt(false);
        });
    }, 350);
    return () => {
      abgebrochen = true;
      window.clearTimeout(warten);
    };
  }, [jahr, art, veranlagung, eingaben, lohn, personen]);

  async function postenZuruecknehmen(id: string) {
    try {
      await api.estPostenZuruecknehmen(id);
      setStand((s) => s + 1);
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    }
  }

  async function nachweisZuruecknehmen(id: string) {
    try {
      await api.estNachweisZuruecknehmen(id);
      setStand((s) => s + 1);
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    }
  }

  return (
    <div className="mx-auto w-full max-w-4xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Einkommensteuer</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Vom Gewinn zum zu versteuernden Einkommen und zur Steuer, Zeile für
            Zeile. Gespeichert und übermittelt wird nichts.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/eur" className="underline underline-offset-4">Anlage EÜR</Link>
          <Link href="/abschluss" className="underline underline-offset-4">Jahresabschluss</Link>
        </nav>
      </header>

      <div className="mb-5 flex flex-wrap items-start gap-6">
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium">Veranlagungszeitraum</span>
          <input
            type="number"
            value={jahr}
            min={2000}
            max={2100}
            onChange={(e) => setJahr(Number(e.target.value))}
            className="zahlen w-28 rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
          />
        </label>

        <fieldset className="text-sm">
          <legend className="font-medium">
            Zu welcher Einkunftsart gehört der Gewinn aus dieser Buchhaltung?
          </legend>
          <div className="mt-2 flex flex-wrap gap-2">
            {GEWINNARTEN.map(([schluessel, name, norm]) => (
              <label
                key={schluessel}
                className={`flex cursor-pointer items-center gap-2 rounded-md border px-3 py-2 ${
                  art === schluessel
                    ? "border-teal-700 bg-teal-50 dark:border-teal-500 dark:bg-teal-950"
                    : "border-stone-300 bg-white dark:border-stone-700 dark:bg-stone-900"
                }`}
              >
                <input
                  type="radio"
                  name="gewinn_einkunftsart"
                  checked={art === schluessel}
                  onChange={() => artWaehlen(schluessel)}
                />
                <span>
                  {name} <span className="text-xs text-stone-500">{norm}</span>
                </span>
              </label>
            ))}
          </div>
          <p className="mt-1 text-xs text-stone-500">
            Die Buchhaltung kennt die Einkunftsart nicht und rät sie nicht.
          </p>
        </fieldset>

        <fieldset className="text-sm">
          <legend className="font-medium">Veranlagung</legend>
          <div className="mt-2 flex flex-wrap gap-2">
            {VERANLAGUNGEN.map(([schluessel, name, tarif]) => (
              <label
                key={schluessel}
                className={`flex cursor-pointer items-center gap-2 rounded-md border px-3 py-2 ${
                  veranlagung === schluessel
                    ? "border-teal-700 bg-teal-50 dark:border-teal-500 dark:bg-teal-950"
                    : "border-stone-300 bg-white dark:border-stone-700 dark:bg-stone-900"
                }`}
              >
                <input
                  type="radio"
                  name="veranlagung"
                  checked={veranlagung === schluessel}
                  onChange={() => veranlagungWaehlen(schluessel)}
                />
                <span>
                  {name} <span className="text-xs text-stone-500">{tarif}</span>
                </span>
              </label>
            ))}
          </div>
          <p className="mt-1 text-xs text-stone-500">
            Bei Zusammenveranlagung gehören die Beträge beider Ehegatten in die
            Aufstellung (§ 26b EStG).
          </p>
        </fieldset>
      </div>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {!art && (
        <Meldung art="hinweis">
          Wähle oben die Einkunftsart. Danach steht hier der Weg vom Gewinn bis
          zum zu versteuernden Einkommen und zur Steuer.
        </Meldung>
      )}
      {art && !daten && laedt && (
        <p role="status" className="text-sm text-stone-600 dark:text-stone-400">
          Wird berechnet …
        </p>
      )}

      {art && daten && (
        <>
          <div
            aria-live="polite"
            className="mb-6 grid gap-5 rounded-lg border border-teal-200 bg-teal-50 p-5 sm:grid-cols-3 dark:border-teal-900 dark:bg-teal-950"
          >
            <div>
              <p className="text-sm text-teal-900 dark:text-teal-200">
                Zu versteuerndes Einkommen {daten.veranlagungszeitraum}
              </p>
              <p
                className={`zahlen mt-1 text-3xl font-semibold ${
                  Number(daten.zu_versteuerndes_einkommen) < 0
                    ? "text-red-700 dark:text-red-400"
                    : "text-teal-900 dark:text-teal-100"
                } ${laedt ? "opacity-60" : ""}`}
              >
                {euro(daten.zu_versteuerndes_einkommen)} €
              </p>
              <p className="mt-1 text-xs text-teal-900 dark:text-teal-300">
                Auf diesen Betrag wird der Steuertarif angewendet (§ 2 Abs. 5 EStG).
              </p>
            </div>
            <div>
              <p className="text-sm text-teal-900 dark:text-teal-200">
                Tarifliche Einkommensteuer {daten.veranlagungszeitraum}
              </p>
              {daten.steuer ? (
                <>
                  <p
                    className={`zahlen mt-1 text-3xl font-semibold text-teal-900 dark:text-teal-100 ${
                      laedt ? "opacity-60" : ""
                    }`}
                  >
                    {ganzeEuro(daten.steuer.betrag)} €
                  </p>
                  <p className="mt-1 text-xs text-teal-900 dark:text-teal-300">
                    {daten.steuer.splitting
                      ? "Splitting-Verfahren (§ 32a Abs. 5 EStG)"
                      : "Grundtarif (§ 32a Abs. 1 EStG)"}
                    , Tarifzone {daten.steuer.zone}. Ohne Kirchensteuer.
                  </p>
                </>
              ) : (
                <p className="mt-2 text-sm text-teal-900 dark:text-teal-200">
                  Für {daten.veranlagungszeitraum} ist kein Tarif hinterlegt.
                </p>
              )}
            </div>
            <div>
              <p className="text-sm text-teal-900 dark:text-teal-200">
                Solidaritätszuschlag {daten.veranlagungszeitraum}
              </p>
              {daten.solz ? (
                <>
                  <p
                    className={`zahlen mt-1 text-3xl font-semibold text-teal-900 dark:text-teal-100 ${
                      laedt ? "opacity-60" : ""
                    }`}
                  >
                    {euro(daten.solz.betrag)} €
                  </p>
                  <p className="mt-1 text-xs text-teal-900 dark:text-teal-300">
                    Fällt erst an, wenn die Einkommensteuer{" "}
                    <span className="zahlen">{ganzeEuro(daten.solz.freigrenze)} €</span>{" "}
                    übersteigt (§ 3 Abs. 3 SolzG).
                  </p>
                </>
              ) : (
                <p className="mt-2 text-sm text-teal-900 dark:text-teal-200">
                  Für {daten.veranlagungszeitraum} nicht hinterlegt.
                </p>
              )}
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full min-w-[36rem] border-collapse text-sm">
              <tbody>
                {daten.zeilen.map((z, i) => {
                  const neuerBlock = i === 0 || daten.zeilen[i - 1].block !== z.block;
                  const gesammelt = (
                    sammlung?.jahr === daten.veranlagungszeitraum ? sammlung.sammlung : []
                  ).filter((s) => s.zeile === z.schluessel && s.anzahl > 0);
                  const summe = z.art === "SUMME";
                  return (
                    <Fragment key={z.schluessel}>
                      {neuerBlock && (
                        <tr>
                          <td
                            colSpan={4}
                            className="pt-5 pb-1 text-xs font-semibold uppercase tracking-wider text-stone-500"
                          >
                            {BLOCKNAME[z.block]}
                          </td>
                        </tr>
                      )}
                      <tr
                        className={
                          summe
                            ? "border-t border-stone-300 bg-stone-50 font-semibold dark:border-stone-700 dark:bg-stone-900"
                            : "border-b border-stone-100 dark:border-stone-800"
                        }
                      >
                        <td className="zahlen w-10 py-2 pr-2 align-top text-stone-500">
                          {z.art === "EINKUNFTSART" ? "" : z.nr}
                        </td>
                        <td className="zahlen w-6 py-2 pr-2 align-top text-stone-500">
                          {z.vorzeichen}
                        </td>
                        <td className="py-2 pr-3">
                          {z.bezeichnung}{" "}
                          <span className="text-xs font-normal text-stone-500">
                            {z.fundstelle}
                          </span>
                          <p className="mt-0.5 text-xs font-normal text-stone-500">
                            {z.erlaeuterung}
                          </p>
                          {gesammelt.map((s) => (
                            <p
                              key={s.ziel}
                              className="mt-1 text-xs font-normal text-stone-700 dark:text-stone-300"
                            >
                              Aus {s.anzahl === 1 ? "einem Beleg" : `${s.anzahl} Belegen`}{" "}
                              gesammelt ({s.bezeichnung}):{" "}
                              <span className="zahlen font-medium">{euro(s.summe)} €</span>
                              {s.werbungskosten && z.gerechnet ? (
                                <>
                                  {" "}
                                  <button
                                    type="button"
                                    onClick={() => lohnAendern(0, "werbungskosten", euro(s.summe))}
                                    className="underline underline-offset-2 hover:text-teal-700"
                                  >
                                    als Werbungskosten{personen === 2 ? " von Person 1" : ""} übernehmen
                                  </button>
                                </>
                              ) : s.werbungskosten ? (
                                <> — mindert diese Einkünfte, ist in der Eingabe aber nicht abgezogen.</>
                              ) : (
                                z.eingabe && (
                                  <>
                                    {" "}
                                    <button
                                      type="button"
                                      onClick={() =>
                                        setEingaben((alt) => ({
                                          ...alt,
                                          [z.schluessel]: euro(s.summe),
                                        }))
                                      }
                                      className="underline underline-offset-2 hover:text-teal-700"
                                    >
                                      in die Zeile übernehmen
                                    </button>
                                  </>
                                )
                              )}
                            </p>
                          ))}
                          {z.gerechnet && (
                            <ArbeitslohnFelder
                              lohn={lohn.slice(0, personen)}
                              ergebnis={daten.arbeitslohn}
                              pauschbetrag={daten.an_pauschbetrag}
                              aendern={lohnAendern}
                            />
                          )}
                          {z.aus_buchhaltung && (
                            <p className="mt-0.5 text-xs font-normal text-stone-700 dark:text-stone-300">
                              Aus der Buchhaltung:{" "}
                              <Link href="/eur" className="underline underline-offset-2">
                                Überschuss der Anlage EÜR {daten.veranlagungszeitraum}
                              </Link>
                            </p>
                          )}
                        </td>
                        <td className="w-40 py-2 text-right align-top">
                          {z.eingabe ? (
                            <input
                              type="text"
                              inputMode="decimal"
                              aria-label={`${z.bezeichnung} (${z.fundstelle})`}
                              placeholder="0,00"
                              value={eingaben[z.schluessel] ?? ""}
                              onChange={(e) =>
                                setEingaben((alt) => ({
                                  ...alt,
                                  [z.schluessel]: e.target.value,
                                }))
                              }
                              className="zahlen w-36 rounded-md border border-stone-300 bg-white px-2 py-1 text-right dark:border-stone-700 dark:bg-stone-900"
                            />
                          ) : z.art === "ENTFAELLT" ? (
                            <span className="text-stone-400 dark:text-stone-600">entfällt</span>
                          ) : (
                            <span
                              className={`zahlen ${
                                Number(z.betrag) < 0 ? "text-red-700 dark:text-red-400" : ""
                              }`}
                            >
                              {euro(z.betrag)}
                            </span>
                          )}
                        </td>
                      </tr>
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>

          {daten.steuer && (
            <section className="mt-6 rounded-lg border border-stone-200 bg-white p-4 text-sm dark:border-stone-800 dark:bg-stone-900">
              <h2 className="mb-1 font-medium">
                So wird aus dem zu versteuernden Einkommen die Steuer
              </h2>
              <p className="mb-3 text-stone-600 dark:text-stone-400">
                Der Tarif hat fünf Zonen. Bis zum Grundfreibetrag von{" "}
                <span className="zahlen">{ganzeEuro(daten.steuer.grundfreibetrag)} €</span>{" "}
                bleibt das Einkommen steuerfrei, darüber steigt der Steuersatz mit
                dem Einkommen an.
              </p>
              {!daten.steuer.verifiziert && (
                <div className="mb-3">
                  <Meldung>
                    <strong>Die Tarifwerte sind nicht geprüft.</strong> Sie sind für{" "}
                    {daten.veranlagungszeitraum} nicht gegen den Gesetzestext
                    abgeglichen.
                  </Meldung>
                </div>
              )}
              <ol className="flex flex-col gap-1">
                {daten.steuer.rechenweg.map((schritt, i) => (
                  <li
                    key={i}
                    className={`zahlen ${
                      i === daten.steuer!.rechenweg.length - 1 ? "font-semibold" : ""
                    }`}
                  >
                    {schritt}
                  </li>
                ))}
              </ol>
              {daten.steuer.durchschnittssatz !== null && (
                <p className="mt-3 text-stone-700 dark:text-stone-300">
                  Das sind{" "}
                  <span className="zahlen font-medium">
                    {euro(daten.steuer.durchschnittssatz)} %
                  </span>{" "}
                  des zu versteuernden Einkommens (Durchschnittssteuersatz).
                </p>
              )}
              <p className="mt-3 text-xs text-stone-500">
                {daten.steuer.rechtsgrundlage}. Quelle der Werte:{" "}
                {daten.steuer.fundstelle}.
              </p>
            </section>
          )}

          {daten.solz && (
            <section className="mt-6 rounded-lg border border-stone-200 bg-white p-4 text-sm dark:border-stone-800 dark:bg-stone-900">
              <h2 className="mb-1 font-medium">
                Der Solidaritätszuschlag auf diese Steuer
              </h2>
              <p className="mb-3 text-stone-600 dark:text-stone-400">
                Der Zuschlag wird auf die Einkommensteuer erhoben, nicht auf das
                Einkommen. Bis zur Freigrenze fällt er nicht an, darüber steigt er
                schrittweise bis zum vollen Satz.
              </p>
              {!daten.solz.verifiziert && (
                <div className="mb-3">
                  <Meldung>
                    <strong>Die Werte sind nicht geprüft.</strong> Sie sind für{" "}
                    {daten.veranlagungszeitraum} nicht gegen den Gesetzestext
                    abgeglichen.
                  </Meldung>
                </div>
              )}
              <ol className="flex flex-col gap-1">
                {daten.solz.rechenweg.map((schritt, i) => (
                  <li
                    key={i}
                    className={`zahlen ${
                      i === daten.solz!.rechenweg.length - 1 ? "font-semibold" : ""
                    }`}
                  >
                    {schritt}
                  </li>
                ))}
              </ol>
              <p className="mt-3 text-xs text-stone-500">
                {daten.solz.rechtsgrundlage}. Quelle der Werte: {daten.solz.fundstelle}.
              </p>
            </section>
          )}

          <section className="mt-6 rounded-lg border border-stone-200 bg-white p-4 text-sm dark:border-stone-800 dark:bg-stone-900">
            <h2 className="mb-2 font-medium">Was diese Aufstellung ist und was nicht</h2>
            <ul className="flex list-disc flex-col gap-2 pl-5 text-stone-700 dark:text-stone-300">
              {daten.hinweise.map((h, i) => (
                <li key={i}>{h}</li>
              ))}
            </ul>
            <p className="mt-3 text-xs text-stone-500">Quelle: {daten.quelle}</p>
          </section>
        </>
      )}

      {sammlung && (
        <section className="mt-6 rounded-lg border border-stone-200 bg-white p-4 text-sm dark:border-stone-800 dark:bg-stone-900">
          <h2 className="mb-1 font-medium">
            Belegsammlung {sammlung.jahr}
          </h2>
          <p className="mb-3 text-stone-600 dark:text-stone-400">
            Private Belege, die du im{" "}
            <Link href="/belege" className="underline underline-offset-2">
              Belegeingang
            </Link>{" "}
            der Einkommensteuer zugeordnet hast. Hier stehen die gezahlten
            Beträge, ungekürzt — die Zahlen zum Eintragen in die Erklärung.
          </p>
          {sammlung.posten.length === 0 && sammlung.nachweise_ohne_posten.length === 0 ? (
            <p className="text-stone-500">
              Für {sammlung.jahr} ist noch nichts zugeordnet. Im
              Belegeingang steht an jedem ungebuchten Beleg „Zur
              Einkommensteuer“.
            </p>
          ) : (
            <>
              <dl className="mb-4 grid grid-cols-[1fr_auto] gap-x-6 gap-y-1">
                {sammlung.sammlung
                  .filter((s) => s.anzahl > 0)
                  .map((s) => (
                    <div key={s.ziel} className="contents">
                      <dt>
                        {s.bezeichnung}{" "}
                        <span className="text-xs text-stone-500">
                          {s.fundstelle} · {s.anzahl === 1 ? "1 Beleg" : `${s.anzahl} Belege`}
                        </span>
                      </dt>
                      <dd className="zahlen text-right font-medium">{euro(s.summe)} €</dd>
                    </div>
                  ))}
              </dl>
              <ul className="flex flex-col gap-1 border-t border-stone-100 pt-3 dark:border-stone-800">
                {sammlung.posten.map((p) => (
                  <li key={p.id}>
                    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
                      <span className="min-w-0 flex-1">
                        {p.bezeichnung}{" "}
                        <span className="text-xs text-stone-500">{p.ziel_bezeichnung}</span>
                      </span>
                      <span className="zahlen">{euro(p.betrag)} €</span>
                      {p.beleg_id && (
                        <a
                          href={`/api/beleg/${p.beleg_id}`}
                          target="_blank"
                          rel="noopener"
                          className="text-xs underline underline-offset-2"
                        >
                          Beleg
                        </a>
                      )}
                      <button
                        type="button"
                        onClick={() => postenZuruecknehmen(p.id)}
                        className="text-xs underline underline-offset-2 hover:text-teal-700"
                      >
                        zurücknehmen
                      </button>
                    </div>
                    {p.nachweise.map((n) => (
                      <p
                        key={n.id}
                        className="ml-4 flex flex-wrap items-baseline gap-x-3 text-xs text-stone-600 dark:text-stone-400"
                      >
                        <span className="min-w-0 flex-1">↳ Nachweis: {n.bezeichnung}</span>
                        <a
                          href={`/api/beleg/${n.beleg_id}`}
                          target="_blank"
                          rel="noopener"
                          className="underline underline-offset-2"
                        >
                          Beleg
                        </a>
                        <button
                          type="button"
                          onClick={() => nachweisZuruecknehmen(n.id)}
                          className="underline underline-offset-2 hover:text-teal-700"
                        >
                          zurücknehmen
                        </button>
                      </p>
                    ))}
                    {p.ziel === "AUSSERGEWOEHNLICHE_BELASTUNGEN" && p.nachweise.length === 0 && (
                      <p className="ml-4 text-xs text-amber-700 dark:text-amber-500">
                        Kein Nachweis hinterlegt. Bei Krankheitskosten verlangt § 64 Abs. 1
                        EStDV einen, etwa die ärztliche Verordnung — im Belegeingang als
                        „Nachweis ohne Betrag“ zuordnen.
                      </p>
                    )}
                  </li>
                ))}
              </ul>
              {sammlung.nachweise_ohne_posten.length > 0 && (
                <div className="mt-4 border-t border-stone-100 pt-3 dark:border-stone-800">
                  <h3 className="mb-1 text-xs font-semibold uppercase tracking-wider text-stone-500">
                    Nachweise ohne Ausgabe
                  </h3>
                  <ul className="flex flex-col gap-1">
                    {sammlung.nachweise_ohne_posten.map((n) => (
                      <li key={n.id} className="flex flex-wrap items-baseline gap-x-3 text-sm">
                        <span className="min-w-0 flex-1">
                          {n.bezeichnung}{" "}
                          <span className="text-xs text-stone-500">{n.ziel_bezeichnung}</span>
                        </span>
                        <a
                          href={`/api/beleg/${n.beleg_id}`}
                          target="_blank"
                          rel="noopener"
                          className="text-xs underline underline-offset-2"
                        >
                          Beleg
                        </a>
                        <button
                          type="button"
                          onClick={() => nachweisZuruecknehmen(n.id)}
                          className="text-xs underline underline-offset-2 hover:text-teal-700"
                        >
                          zurücknehmen
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}


/**
 * Arbeitslohn, Werbungskosten und Gewerkschaftsbeiträge je Person — und
 * darunter der Weg zu den Einkünften, wie der Server ihn gerechnet hat.
 */
function ArbeitslohnFelder({
  lohn,
  ergebnis,
  pauschbetrag,
  aendern,
}: {
  lohn: ArbeitslohnEingabe[];
  ergebnis: Einkommensteuer["arbeitslohn"];
  pauschbetrag: Einkommensteuer["an_pauschbetrag"];
  aendern: (i: number, feld: keyof ArbeitslohnEingabe, wert: string) => void;
}) {
  const felder: [keyof ArbeitslohnEingabe, string, string][] = [
    ["einnahmen", "Arbeitslohn", "Bruttoarbeitslohn laut Lohnsteuerbescheinigung"],
    ["werbungskosten", "Werbungskosten", "tatsächlich gezahlt, z. B. Fachbücher, Fahrten"],
    [
      "gewerkschaft",
      "Gewerkschaftsbeiträge",
      pauschbetrag?.gewerkschaft_daneben
        ? "zählen neben dem Pauschbetrag (§ 9a Satz 3 EStG)"
        : "zählen in diesem Jahr zu den Werbungskosten",
    ],
  ];
  return (
    <div className="mt-2 flex flex-col gap-3 font-normal">
      {pauschbetrag && (
        <p className="text-xs text-stone-600 dark:text-stone-400">
          Abgezogen werden die Werbungskosten, wenn sie höher sind als der
          Arbeitnehmer-Pauschbetrag von{" "}
          <span className="zahlen">{pauschbetrag.betrag.toLocaleString("de-DE")} €</span>, sonst
          der Pauschbetrag — höchstens bis zur Höhe des Arbeitslohns (§ 9a EStG). Er wird
          nicht gekürzt, wenn nur einen Teil des Jahres Arbeitslohn floss (R 9a EStR).
        </p>
      )}
      {lohn.map((p, i) => (
        <div
          key={i}
          className="rounded-md border border-stone-200 p-2 dark:border-stone-700"
        >
          {lohn.length > 1 && (
            <p className="mb-1 text-xs font-medium text-stone-700 dark:text-stone-300">
              Person {i + 1}
            </p>
          )}
          <div className="grid gap-2 sm:grid-cols-3">
            {felder.map(([feld, titel, hilfe]) => (
              <label key={feld} className="flex flex-col gap-0.5 text-xs">
                <span className="font-medium text-stone-700 dark:text-stone-300">{titel}</span>
                <input
                  type="text"
                  inputMode="decimal"
                  placeholder="0,00"
                  value={p[feld]}
                  onChange={(e) => aendern(i, feld, e.target.value)}
                  className="zahlen rounded-md border border-stone-300 bg-white px-2 py-1 text-right text-sm dark:border-stone-700 dark:bg-stone-900"
                />
                <span className="text-stone-500">{hilfe}</span>
              </label>
            ))}
          </div>
          {ergebnis?.[i] &&
            (Number(ergebnis[i].einnahmen) !== 0 || Number(ergebnis[i].werbungskosten) !== 0) && (
            <ul className="mt-2 list-disc pl-5 text-xs text-stone-600 dark:text-stone-400">
              {ergebnis[i].rechenweg.map((schritt) => (
                <li key={schritt}>{schritt}</li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </div>
  );
}

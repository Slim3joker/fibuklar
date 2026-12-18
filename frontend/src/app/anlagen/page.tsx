"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  ApiFehler,
  api,
  type AbgangGrund,
  type AfAPlan,
  type Anlagegut,
  type Methodenvorschlag,
  type Nutzungsdauer,
  type OffeneAfA,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { KontoFeld } from "@/components/kontofeld";
import { PdfKnopf } from "@/components/pdfknopf";
import { Logo } from "@/components/logo";

function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

const ABGANG_GRUND: Record<AbgangGrund, string> = {
  VERKAUF: "Verkauf",
  ENTNAHME: "Entnahme ins Privatvermögen",
  VERSCHROTTUNG: "Verschrottung / Zerstörung",
};

const eingabeStil =
  "rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100";

/**
 * Anlagenverzeichnis und Abschreibung.
 *
 * Der Ablauf folgt der Frage, die der Nutzer wirklich hat: „Ich habe etwas
 * gekauft — was mache ich damit?" Er tippt Preis und Datum, die App sagt ihm,
 * welcher der vier Wege gilt und warum. Erst danach kommen die Felder, die
 * für diesen Weg überhaupt gebraucht werden.
 */
export default function AnlagenSeite() {
  const heute = new Date();
  const [verzeichnis, setVerzeichnis] = useState<Anlagegut[]>([]);
  const [offen, setOffen] = useState<OffeneAfA[]>([]);
  const [jahr, setJahr] = useState(heute.getFullYear());
  const [plan, setPlan] = useState<AfAPlan | null>(null);

  // Erfassung
  const [bezeichnung, setBezeichnung] = useState("");
  const [datum, setDatum] = useState(heute.toISOString().slice(0, 10));
  const [netto, setNetto] = useState("");
  const [vorschlag, setVorschlag] = useState<Methodenvorschlag | null>(null);
  const [methode, setMethode] = useState("");
  const [dauer, setDauer] = useState("");
  const [anlagekonto, setAnlagekonto] = useState("");
  const [dauervorschlaege, setDauervorschlaege] = useState<Nutzungsdauer[]>([]);

  const [fehler, setFehler] = useState("");
  const [erfolg, setErfolg] = useState("");
  const [laedt, setLaedt] = useState(false);

  // Abgang des geöffneten Guts
  const [abgangDatum, setAbgangDatum] = useState(heute.toISOString().slice(0, 10));
  const [abgangGrund, setAbgangGrund] = useState<AbgangGrund>("VERKAUF");
  const [ruecknahmeGrund, setRuecknahmeGrund] = useState("");
  const [passwort, setPasswort] = useState("");
  const [passwortNoetig, setPasswortNoetig] = useState(false);

  const laden = useCallback(() => {
    api.anlagen().then(setVerzeichnis).catch(() => undefined);
    api.offeneAfa(jahr).then(setOffen).catch(() => undefined);
  }, [jahr]);

  useEffect(() => {
    laden();
  }, [laden]);

  // Sobald Betrag und Datum stehen, fragt die App die Methode ab. Das ist
  // der Moment, in dem der Nutzer die Antwort braucht — nicht erst beim
  // Speichern.
  useEffect(() => {
    const wert = netto.replace(",", ".").trim();
    if (!wert || Number.isNaN(Number(wert)) || Number(wert) <= 0) {
      setVorschlag(null);
      return;
    }
    let abgebrochen = false;
    api
      .afaMethode(wert, datum)
      .then((v) => {
        if (abgebrochen) return;
        setVorschlag(v);
        setMethode(v.methode);
        setAnlagekonto((alt) => alt || v.anlagekonto || "");
      })
      .catch(() => undefined);
    return () => {
      abgebrochen = true;
    };
  }, [netto, datum]);

  useEffect(() => {
    if (bezeichnung.trim().length < 3) {
      setDauervorschlaege([]);
      return;
    }
    api.nutzungsdauern(bezeichnung.trim()).then(setDauervorschlaege).catch(() => undefined);
  }, [bezeichnung]);

  async function erfassen(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setLaedt(true);
    try {
      await api.anlageAnlegen({
        bezeichnung,
        anschaffungsdatum: datum,
        ak_netto: netto.replace(",", "."),
        methode,
        nutzungsdauer_jahre: dauer ? Number(dauer) : null,
        anlagekonto: anlagekonto || null,
        aufwandskonto: null,
        notiz: null,
      });
      setErfolg(`„${bezeichnung}" ins Verzeichnis aufgenommen.`);
      setBezeichnung("");
      setNetto("");
      setDauer("");
      setVorschlag(null);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  async function afaLauf() {
    setFehler("");
    setLaedt(true);
    try {
      const r = await api.afaLauf(jahr);
      setErfolg([r.hinweis, ...r.hinweise].join(" "));
      laden();
      setPlan(null);
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  async function abgangBuchen(id: string) {
    setFehler("");
    setErfolg("");
    setLaedt(true);
    try {
      const r = await api.anlageAbgang(id, { datum: abgangDatum, grund: abgangGrund });
      setErfolg(
        [
          `Abgang gebucht: AfA im Abgangsjahr ${euro(r.afa_abgangsjahr)} €, ` +
            `Restbuchwert ${euro(r.restbuchwert)} € als Betriebsausgabe (Anlage EÜR Zeile 38).`,
          ...r.hinweise,
        ].join(" "),
      );
      laden();
      setPlan(await api.afaPlan(id));
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  async function abgangZuruecknehmen(id: string) {
    setFehler("");
    setErfolg("");
    setLaedt(true);
    try {
      const r = await api.anlageAbgangZuruecknehmen(
        id,
        ruecknahmeGrund,
        passwort || undefined,
      );
      setErfolg(
        `Abgang zurückgenommen — ${r.stornobuchungen.length} Buchungen storniert. ` +
          "Die Abschreibung des Jahres ist wieder offen.",
      );
      setRuecknahmeGrund("");
      setPasswort("");
      setPasswortNoetig(false);
      laden();
      setPlan(await api.afaPlan(id));
    } catch (f) {
      // Wie beim Storno im Journal: Liegt die Anmeldung zu lange zurück,
      // verlangt der Server eine frische Bestätigung (SECURITY.md §2).
      if (f instanceof ApiFehler && f.status === 403) setPasswortNoetig(true);
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  const summeOffen = offen.reduce((s, o) => s + Number(o.betrag), 0);
  const summeRest = verzeichnis.reduce((s, a) => s + Number(a.restbuchwert), 0);

  return (
    <div className="mx-auto w-full max-w-5xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Anlagen und Abschreibung</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Was länger hält als ein Jahr, wird über die Jahre verteilt — nicht
            sofort abgesetzt.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/bwa" className="underline underline-offset-4">Auswertung</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      <div className="mb-5 flex justify-end">
        <PdfKnopf href="/api/anlagen/pdf" titel="Anlagenverzeichnis als PDF" />
      </div>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {erfolg && <div className="mb-4"><Meldung art="erfolg">{erfolg}</Meldung></div>}

      {/* Erfassen */}
      <section className="mb-6 rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900">
        <h2 className="mb-3 font-medium">Anlagegut erfassen</h2>
        <form onSubmit={erfassen} className="flex flex-col gap-4" noValidate>
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="sm:col-span-3">
              <Feld
                label="Was wurde gekauft?"
                value={bezeichnung}
                onChange={(e) => setBezeichnung(e.target.value)}
                required
                maxLength={300}
                hinweis="z. B. Laptop Dell Latitude, Bürostuhl, Firmenwagen"
              />
              {dauervorschlaege.length > 0 && (
                <div className="mt-1 flex flex-wrap gap-1">
                  {dauervorschlaege.slice(0, 5).map((d) => (
                    <button
                      key={d.stichwort}
                      type="button"
                      onClick={() => {
                        setDauer(String(d.jahre));
                        if (d.anlagekonto) setAnlagekonto(d.anlagekonto);
                      }}
                      className="rounded-full border border-stone-300 px-2 py-0.5 text-xs hover:border-teal-600 dark:border-stone-700"
                      title={d.fundstelle}
                    >
                      {d.stichwort}: {d.jahre} Jahre
                    </button>
                  ))}
                </div>
              )}
            </div>
            <Feld
              label="Preis netto"
              value={netto}
              onChange={(e) => setNetto(e.target.value)}
              inputMode="decimal"
              required
              className="zahlen"
              hinweis="ohne Umsatzsteuer"
            />
            <Feld
              label="Anschaffungsdatum"
              type="date"
              value={datum}
              onChange={(e) => setDatum(e.target.value)}
              required
            />
            {vorschlag?.nutzungsdauer_noetig && (
              <Feld
                label="Nutzungsdauer (Jahre)"
                value={dauer}
                onChange={(e) => setDauer(e.target.value)}
                inputMode="numeric"
                required
                className="zahlen"
              />
            )}
          </div>

          {vorschlag && (
            <div className="rounded-md border border-teal-200 bg-teal-50 p-4 dark:border-teal-900 dark:bg-teal-950">
              <p className="font-medium text-teal-950 dark:text-teal-100">
                {vorschlag.bezeichnung}
                <span className="ml-2 text-xs font-normal text-teal-800 dark:text-teal-400">
                  {vorschlag.rechtsgrundlage}
                </span>
              </p>
              {vorschlag.erlaeuterung && (
                <p className="mt-1 text-sm text-teal-900 dark:text-teal-200">
                  {vorschlag.erlaeuterung}
                </p>
              )}
              <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-teal-900 dark:text-teal-300">
                {vorschlag.hinweise.map((h, i) => (
                  <li key={i}>{h}</li>
                ))}
              </ul>
              {vorschlag.alternativen.length > 0 && (
                <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
                  <span className="text-teal-900 dark:text-teal-300">Stattdessen:</span>
                  {[
                    { methode: vorschlag.methode, grund: "vorgeschlagen" },
                    ...vorschlag.alternativen,
                  ].map((a) => (
                    <button
                      key={a.methode}
                      type="button"
                      onClick={() => setMethode(a.methode)}
                      className={`rounded-full border px-3 py-1 text-xs ${
                        methode === a.methode
                          ? "border-teal-700 bg-teal-700 text-white"
                          : "border-teal-300 dark:border-teal-800"
                      }`}
                      title={a.grund}
                    >
                      {a.methode === vorschlag.methode ? vorschlag.bezeichnung : a.methode}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {vorschlag && !vorschlag.anlagekonto && (
            <KontoFeld
              label="Anlagekonto"
              wert={anlagekonto}
              onChange={setAnlagekonto}
            />
          )}

          <div>
            <Knopf type="submit" laedt={laedt} disabled={!vorschlag || !bezeichnung}>
              Ins Verzeichnis aufnehmen
            </Knopf>
          </div>
        </form>
      </section>

      {/* AfA-Lauf */}
      <section className="mb-6 rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="font-medium">Abschreibung buchen</h2>
            <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
              {offen.length === 0
                ? `Für ${jahr} ist keine Abschreibung mehr offen.`
                : `${offen.length} Anlagegüter, zusammen ${euro(String(summeOffen))} €.`}
            </p>
          </div>
          <div className="flex items-end gap-2">
            <label className="flex flex-col gap-1 text-sm">
              <span className="font-medium">Jahr</span>
              <input
                type="number"
                value={jahr}
                min={2000}
                max={2100}
                onChange={(e) => setJahr(Number(e.target.value))}
                className="zahlen w-24 rounded-md border border-stone-300 bg-white px-3 py-2 dark:border-stone-700 dark:bg-stone-900"
              />
            </label>
            <Knopf type="button" onClick={afaLauf} laedt={laedt} disabled={offen.length === 0}>
              AfA {jahr} buchen
            </Knopf>
          </div>
        </div>

        {offen.length > 0 && (
          <ul className="mt-4 flex flex-col gap-1 text-sm">
            {offen.map((o) => (
              <li key={o.anlagegut_id} className="flex flex-wrap justify-between gap-2">
                <span>
                  <span className="zahlen text-stone-500">#{o.inventarnummer}</span>{" "}
                  {o.bezeichnung}
                  <span className="ml-2 text-xs text-stone-500">
                    {o.monate} Monate · {o.soll_konto} an {o.haben_konto}
                  </span>
                </span>
                <span className="zahlen">{euro(o.betrag)} €</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Verzeichnis */}
      <section>
        <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">
            Anlagenverzeichnis
          </h2>
          <span className="text-sm text-stone-600 dark:text-stone-400">
            Restbuchwert gesamt: <span className="zahlen">{euro(String(summeRest))} €</span>
          </span>
        </div>

        {verzeichnis.length === 0 ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">
            Noch nichts erfasst.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[44rem] border-collapse text-sm">
              <thead>
                <tr className="border-b border-stone-300 text-left dark:border-stone-700">
                  <th className="py-2 pr-3 font-medium">Inv.</th>
                  <th className="py-2 pr-3 font-medium">Bezeichnung</th>
                  <th className="py-2 pr-3 font-medium">Anschaffung</th>
                  <th className="py-2 pr-3 text-right font-medium">AK netto</th>
                  <th className="py-2 pr-3 text-right font-medium">AfA bisher</th>
                  <th className="py-2 text-right font-medium">Restbuchwert</th>
                </tr>
              </thead>
              <tbody>
                {verzeichnis.map((a) => (
                  <tr
                    key={a.id}
                    onClick={() =>
                      api.afaPlan(a.id).then(setPlan).catch(() => undefined)
                    }
                    className="cursor-pointer border-b border-stone-100 hover:bg-stone-50 dark:border-stone-800 dark:hover:bg-stone-900"
                  >
                    <td className="zahlen py-2 pr-3 text-stone-500">{a.inventarnummer}</td>
                    <td className="py-2 pr-3">
                      {a.bezeichnung}
                      <span className="ml-2 text-xs text-stone-500">
                        {a.methode_bezeichnung}
                        {a.nutzungsdauer_jahre ? `, ${a.nutzungsdauer_jahre} Jahre` : ""}
                      </span>
                      {a.abgang_datum && (
                        <span className="ml-2 rounded bg-stone-200 px-1 text-xs text-stone-700 dark:bg-stone-800 dark:text-stone-300">
                          ausgeschieden {a.abgang_datum}
                        </span>
                      )}
                    </td>
                    <td className="zahlen py-2 pr-3">{a.anschaffungsdatum}</td>
                    <td className="zahlen py-2 pr-3 text-right">{euro(a.ak_netto)}</td>
                    <td className="zahlen py-2 pr-3 text-right text-stone-500">
                      {euro(a.kumulierte_afa)}
                    </td>
                    <td className="zahlen py-2 text-right font-medium">
                      {euro(a.restbuchwert)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Abschreibungsplan des angeklickten Guts */}
      {plan && (
        <section className="mt-6 rounded-lg border border-stone-300 bg-stone-50 p-5 dark:border-stone-700 dark:bg-stone-900">
          <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="font-medium">
                Abschreibungsplan — {plan.anlagegut.bezeichnung}
              </h2>
              <p className="text-sm text-stone-600 dark:text-stone-400">
                {plan.anlagegut.methode_bezeichnung} ·{" "}
                <span title={plan.verifiziert ? undefined : "noch nicht geprüft"}>
                  {plan.anlagegut.rechtsgrundlage}
                  {!plan.verifiziert && (
                    <span className="ml-1 rounded bg-amber-100 px-1 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                      ungeprüft
                    </span>
                  )}
                </span>{" "}
                · {plan.anlagegut.aufwandskonto} an {plan.anlagegut.anlagekonto}
              </p>
            </div>
            <button
              type="button"
              onClick={() => setPlan(null)}
              className="text-sm underline underline-offset-4"
            >
              Schließen
            </button>
          </div>

          {!plan.verifiziert && plan.hinweise.length > 0 && (
            <div className="mb-3">
              <Meldung art="hinweis">
                <ul className="list-disc space-y-1 pl-4">
                  {plan.hinweise.map((h, i) => (
                    <li key={i}>{h}</li>
                  ))}
                </ul>
              </Meldung>
            </div>
          )}

          {plan.abweichung.length > 0 && (
            <div className="mb-3">
              <Meldung art="hinweis">
                Für {plan.abweichung.join(", ")} weicht die gebuchte Abschreibung vom
                Plan ab. Gebucht ist gebucht — die Buchung gilt, nicht die Rechnung.
              </Meldung>
            </div>
          )}

          <table className="w-full border-collapse text-sm">
            <thead>
              <tr className="border-b border-stone-300 text-left dark:border-stone-700">
                <th className="py-1 pr-3 font-medium">Jahr</th>
                <th className="py-1 pr-3 font-medium">Monate</th>
                <th className="py-1 pr-3 text-right font-medium">AfA</th>
                <th className="py-1 pr-3 text-right font-medium">Restbuchwert</th>
                <th className="py-1 font-medium">Status</th>
              </tr>
            </thead>
            <tbody>
              {plan.plan.map((j) => (
                <tr key={j.jahr} className="border-b border-stone-200 dark:border-stone-800">
                  <td className="zahlen py-1 pr-3">{j.jahr}</td>
                  <td className="zahlen py-1 pr-3 text-stone-500">{j.monate}</td>
                  <td className="zahlen py-1 pr-3 text-right">{euro(j.betrag)}</td>
                  <td className="zahlen py-1 pr-3 text-right text-stone-500">
                    {euro(j.restbuchwert)}
                  </td>
                  <td className="py-1">
                    {j.gebucht ? (
                      <span className="text-teal-800 dark:text-teal-400">gebucht</span>
                    ) : (
                      <span className="text-stone-400">geplant</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>

          {/* Abgang (Anlage EÜR Zeile 38) */}
          <div className="mt-5 border-t border-stone-300 pt-4 dark:border-stone-700">
            {plan.anlagegut.abgang_datum ? (
              <div className="flex flex-col gap-3">
                <p className="text-sm">
                  Ausgeschieden am <strong>{plan.anlagegut.abgang_datum}</strong>
                  {plan.anlagegut.abgang_grund
                    ? ` (${ABGANG_GRUND[plan.anlagegut.abgang_grund]})`
                    : ""}
                  . Restbuchwert als Betriebsausgabe:{" "}
                  <span className="zahlen">{euro(plan.abgang_restbuchwert)} €</span>{" "}
                  (Anlage EÜR Zeile 38).
                </p>
                <div className="flex flex-wrap items-end gap-3">
                  <Feld
                    label="Grund für die Rücknahme"
                    value={ruecknahmeGrund}
                    onChange={(e) => setRuecknahmeGrund(e.target.value)}
                    placeholder="Falsches Gerät erfasst"
                  />
                  {passwortNoetig && (
                    <Feld
                      label="Passwort zur Bestätigung"
                      type="password"
                      value={passwort}
                      onChange={(e) => setPasswort(e.target.value)}
                      autoComplete="current-password"
                    />
                  )}
                  <Knopf
                    type="button"
                    laedt={laedt}
                    disabled={ruecknahmeGrund.trim().length < 3}
                    onClick={() => abgangZuruecknehmen(plan.anlagegut.id)}
                  >
                    Abgang zurücknehmen
                  </Knopf>
                </div>
              </div>
            ) : (
              <div className="flex flex-col gap-3">
                <h3 className="text-sm font-medium">Anlagegut scheidet aus</h3>
                <p className="text-xs text-stone-600 dark:text-stone-400">
                  Bucht die Abschreibung bis zum Abgangsmonat und den Restbuchwert als
                  Betriebsausgabe, jeweils mit Eigenbeleg. Einen Verkaufserlös oder
                  Entnahmewert buchst du danach gesondert (Zeile 19).
                </p>
                <div className="flex flex-wrap items-end gap-3">
                  <Feld
                    label="Abgangsdatum"
                    type="date"
                    value={abgangDatum}
                    onChange={(e) => setAbgangDatum(e.target.value)}
                  />
                  <div className="flex flex-col gap-1.5">
                    <label
                      htmlFor="abgang-grund"
                      className="text-sm font-medium text-stone-800 dark:text-stone-200"
                    >
                      Grund
                    </label>
                    <select
                      id="abgang-grund"
                      value={abgangGrund}
                      onChange={(e) => setAbgangGrund(e.target.value as AbgangGrund)}
                      className={eingabeStil}
                    >
                      {(Object.keys(ABGANG_GRUND) as AbgangGrund[]).map((g) => (
                        <option key={g} value={g}>
                          {ABGANG_GRUND[g]}
                        </option>
                      ))}
                    </select>
                  </div>
                  <Knopf
                    type="button"
                    laedt={laedt}
                    onClick={() => abgangBuchen(plan.anlagegut.id)}
                  >
                    Abgang buchen
                  </Knopf>
                </div>
              </div>
            )}
          </div>
        </section>
      )}
    </div>
  );
}

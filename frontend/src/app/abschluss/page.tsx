"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  ApiFehler,
  api,
  type AbschlussErgebnis,
  type AbschlussGebucht,
  type AbschlussPauschale,
  type AbschlussUebersicht,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/**
 * Abschlussbuchungen ohne Zahlungsfluss (S6.13).
 *
 * Am Jahresende gibt es Betriebsausgaben, denen kein Geldfluss zugrunde liegt:
 * die Homeoffice-Tagespauschale und die Arbeitszimmer-Jahrespauschale. Diese
 * Seite bucht sie — mit dem Pflicht-Eigenbeleg, den die App selbst erzeugt.
 *
 * Der Vorbehalt steht an JEDER Karte einzeln, nicht pauschal unten: Solange
 * Betrag, Konto und Formularzeile einer Pauschale nicht gegen die amtliche
 * Quelle geprüft sind (`verifiziert = false`), trägt genau diese Karte den
 * amberfarbenen Hinweis. Eine geprüfte Pauschale zeigt nichts Amberfarbenes —
 * die Farbe bedeutet „ungeprüft" und darf nicht zur Deko werden.
 */
export default function AbschlussSeite() {
  const heute = new Date();
  const [jahr, setJahr] = useState(heute.getFullYear());
  const [uebersicht, setUebersicht] = useState<AbschlussUebersicht | null>(null);
  const [tage, setTage] = useState<Record<string, string>>({});
  const [fehler, setFehler] = useState("");
  const [ergebnis, setErgebnis] = useState<AbschlussErgebnis | null>(null);
  const [laedt, setLaedt] = useState<string | null>(null);

  const laden = useCallback(() => {
    api
      .abschlussUebersicht(jahr)
      .then(setUebersicht)
      .catch(() => setUebersicht(null));
  }, [jahr]);

  useEffect(() => {
    laden();
  }, [laden]);

  const gebuchtNach: Record<string, AbschlussGebucht> = {};
  for (const g of uebersicht?.gebucht ?? []) gebuchtNach[g.art] = g;
  const etwasGebucht = (uebersicht?.gebucht.length ?? 0) > 0;

  /** Client-seitige Vorschau des Betrags — nur zur Anzeige. Gebucht wird mit
   *  dem, was der Server rechnet; hier steht Gleitkomma. */
  function vorschau(p: AbschlussPauschale): string | null {
    if (!p.tagesbezogen) return p.hoechstbetrag;
    const t = Number((tage[p.art] ?? "").trim());
    if (!Number.isFinite(t) || t <= 0) return null;
    const satz = Number(p.betrag_pro_tag ?? "0");
    const roh = Math.round(t * satz * 100) / 100;
    const deckel = p.hoechstbetrag ? Number(p.hoechstbetrag) : null;
    return (deckel !== null && roh > deckel ? deckel : roh).toFixed(2);
  }

  async function buchen(p: AbschlussPauschale) {
    setFehler("");
    setErgebnis(null);
    setLaedt(p.art);
    try {
      const t = p.tagesbezogen ? Number((tage[p.art] ?? "").trim()) || 0 : null;
      const r = await api.abschlussBuchen(p.art, jahr, t);
      setErgebnis(r);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(null);
    }
  }

  return (
    <div className="mx-auto w-full max-w-3xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Jahresabschluss-Buchungen</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Betriebsausgaben ohne Zahlung — Homeoffice und Arbeitszimmer. Jede
            Buchung bekommt einen Eigenbeleg, den die App selbst erzeugt.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/eur" className="underline underline-offset-4">Anlage EÜR</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      <div className="mb-5 flex items-center gap-2">
        <label htmlFor="jahr" className="text-sm font-medium">Wirtschaftsjahr</label>
        <input
          id="jahr"
          type="number"
          value={jahr}
          onChange={(e) => setJahr(Number(e.target.value))}
          className="w-28 rounded-md border border-stone-300 bg-white px-3 py-1.5 text-stone-900 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100 zahlen"
        />
      </div>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {ergebnis && (
        <div className="mb-4">
          <Meldung art="erfolg">
            {ergebnis.hinweis}{" "}
            <Link
              href={`/api/beleg/${ergebnis.eigenbeleg_id}`}
              className="underline underline-offset-2"
            >
              Eigenbeleg ansehen
            </Link>
          </Meldung>
          {ergebnis.warnungen.length > 0 && (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-stone-600 dark:text-stone-400">
              {ergebnis.warnungen.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="flex flex-col gap-4">
        {(uebersicht?.pauschalen ?? []).map((p) => {
          const g = gebuchtNach[p.art];
          const anderesGebucht = etwasGebucht && !g;
          const v = vorschau(p);
          return (
            <section
              key={p.art}
              className="rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="font-medium">{p.bezeichnung}</h2>
                  <p className="text-xs text-stone-600 dark:text-stone-400">
                    {p.paragraph} · bucht auf {p.aufwandskonto}{" "}
                    {p.aufwand_bezeichnung} · Anlage EÜR Zeile {p.eur_zeile}
                  </p>
                </div>
                {!p.verifiziert && (
                  <span className="rounded bg-amber-100 px-2 py-0.5 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                    ungeprüft
                  </span>
                )}
              </div>

              {p.erlaeuterung && (
                <p className="mt-2 text-sm text-stone-700 dark:text-stone-300">
                  {p.erlaeuterung}
                </p>
              )}

              {!p.verifiziert && (
                <p className="mt-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-200">
                  Betrag, Konto und Formularzeile dieser Pauschale sind noch nicht
                  gegen DATEV und die amtliche Anleitung zur Anlage EÜR geprüft.
                  Der Eigenbeleg wird entsprechend gekennzeichnet.
                </p>
              )}

              {g ? (
                <div className="mt-3 rounded-md border border-teal-200 bg-teal-50 p-3 text-sm dark:border-teal-900 dark:bg-teal-950">
                  <p className="text-teal-900 dark:text-teal-200">
                    Für {jahr} gebucht: <strong>{euro(g.betrag)} €</strong>
                    {g.tage !== null && <> ({g.tage} Tage)</>}.
                  </p>
                  <div className="mt-1 flex flex-wrap gap-3">
                    <Link
                      href={`/api/beleg/${g.eigenbeleg_id}`}
                      className="underline underline-offset-2"
                    >
                      Eigenbeleg ansehen
                    </Link>
                    <Link href="/journal" className="underline underline-offset-2">
                      Im Journal (Korrektur nur per Storno)
                    </Link>
                  </div>
                </div>
              ) : anderesGebucht ? (
                <p className="mt-3 rounded-md border border-stone-300 bg-stone-100 px-3 py-2 text-sm text-stone-700 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-300">
                  Für {jahr} ist bereits die andere Pauschale gebucht. Homeoffice-
                  Tagespauschale und Arbeitszimmer-Jahrespauschale schließen sich
                  für denselben Zeitraum aus (§ 4 Abs. 5 S. 1 Nr. 6c EStG). Zum
                  Wechseln zuerst die bestehende Buchung stornieren.
                </p>
              ) : (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void buchen(p);
                  }}
                  className="mt-3 flex flex-wrap items-end gap-3"
                  noValidate
                >
                  {p.tagesbezogen ? (
                    <div className="w-44">
                      <Feld
                        label="Tage häuslicher Tätigkeit"
                        value={tage[p.art] ?? ""}
                        onChange={(e) =>
                          setTage((t) => ({ ...t, [p.art]: e.target.value }))
                        }
                        inputMode="numeric"
                        className="zahlen"
                        hinweis={`${euro(p.betrag_pro_tag ?? "0")} € je Tag, höchstens ${euro(
                          p.hoechstbetrag ?? "0",
                        )} € im Jahr`}
                      />
                    </div>
                  ) : (
                    <p className="text-sm text-stone-700 dark:text-stone-300">
                      Fester Jahresbetrag: <strong>{euro(p.hoechstbetrag ?? "0")} €</strong>
                    </p>
                  )}

                  {v !== null && (
                    <p className="text-sm text-stone-700 dark:text-stone-300">
                      Anzusetzen: <strong>{euro(v)} €</strong>
                    </p>
                  )}

                  <Knopf type="submit" laedt={laedt === p.art}>
                    Buchen
                  </Knopf>
                </form>
              )}
            </section>
          );
        })}
      </div>

      {uebersicht && uebersicht.pauschalen.length === 0 && (
        <Meldung art="hinweis">
          Für {jahr} ist keine Abschluss-Pauschale hinterlegt. Bitte
          app/seed/abschluss_pauschale.csv laden.
        </Meldung>
      )}
    </div>
  );
}

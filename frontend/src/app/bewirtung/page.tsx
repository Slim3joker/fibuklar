"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  ApiFehler,
  api,
  type Bewirtung,
  type BewirtungAnlass,
  type BewirtungErgebnis,
  type BewirtungVorschau,
  type Kategorie,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { Hinweistafel } from "@/components/hinweistafel";
import { Logo } from "@/components/logo";

function euro(wert: string): string {
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

const eingabeStil =
  "rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100";

/**
 * Bewirtung (S6.14, § 4 Abs. 5 S. 1 Nr. 2 EStG).
 *
 * Erst die Pflichtfrage „Wen hast du bewirtet?“ — sie entscheidet, ob 70/30
 * geteilt wird oder nicht. Dann der Nachweis: Ort, Tag, Teilnehmer, Anlass.
 * Fehlt er, wird nicht gebucht, weil die Buchung danach unveränderbar wäre
 * und ohne Nachweis nichts (nicht nur 30 %) abziehbar ist.
 *
 * Der Server rechnet. Die Seite zeigt die Zeilen, die er buchen würde, und
 * die Erklärung je Zeile — bei zwei Aufwandszeilen ist der Hint der ersten
 * Zeile nicht mehr „der“ Hint (siehe erfassen/page.tsx).
 */
export default function BewirtungSeite() {
  const heute = new Date().toISOString().slice(0, 10);
  const [datum, setDatum] = useState(heute);
  const [betrag, setBetrag] = useState("");
  const [anlassArt, setAnlassArt] = useState<BewirtungAnlass | "">("");
  const [zahlungswege, setZahlungswege] = useState<Kategorie[]>([]);
  const [zahlungsweg, setZahlungsweg] = useState("1200");
  const [ort, setOrt] = useState("");
  const [teilnehmer, setTeilnehmer] = useState("");
  const [anlass, setAnlass] = useState("");
  const [vorschau, setVorschau] = useState<BewirtungVorschau | null>(null);
  const [fehler, setFehler] = useState("");
  const [ergebnis, setErgebnis] = useState<BewirtungErgebnis | null>(null);
  const [laedt, setLaedt] = useState(false);
  const [liste, setListe] = useState<Bewirtung[]>([]);

  const jahr = Number(datum.slice(0, 4)) || new Date().getFullYear();

  useEffect(() => {
    api
      .kategorien(jahr)
      .then((k) => {
        setZahlungswege(k.zahlungswege);
        if (k.zahlungswege.length && !k.zahlungswege.some((z) => z.konto_nr === zahlungsweg)) {
          setZahlungsweg(k.zahlungswege[0].konto_nr);
        }
      })
      .catch(() => setZahlungswege([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jahr]);

  const listeLaden = useCallback(() => {
    api
      .bewirtungen(jahr)
      .then((r) => setListe(r.bewirtungen))
      .catch(() => setListe([]));
  }, [jahr]);

  useEffect(() => {
    listeLaden();
  }, [listeLaden]);

  // Vorschau mit Verzögerung, wie in der Erfassungsmaske.
  useEffect(() => {
    const unvollstaendig = !anlassArt || !betrag.trim() || !datum;
    // Das Leeren laeuft ebenfalls verzoegert — kein setState direkt im Effekt.
    const t = setTimeout(() => {
      if (unvollstaendig) {
        setVorschau(null);
        return;
      }
      api
        .bewirtungVorschau({ datum, betrag, zahlungsweg, anlass_art: anlassArt })
        .then((v) => {
          setVorschau(v);
          setFehler("");
        })
        .catch((f) => {
          setVorschau(null);
          setFehler(f instanceof ApiFehler ? f.message : "Vorschau nicht möglich.");
        });
    }, unvollstaendig ? 0 : 400);
    return () => clearTimeout(t);
  }, [anlassArt, betrag, datum, zahlungsweg]);

  async function buchen(e: React.FormEvent) {
    e.preventDefault();
    if (!anlassArt) return;
    setFehler("");
    setErgebnis(null);
    setLaedt(true);
    try {
      const r = await api.bewirtungBuchen({
        datum,
        betrag,
        zahlungsweg,
        anlass_art: anlassArt,
        ort: ort || null,
        teilnehmer: teilnehmer || null,
        anlass: anlass || null,
      });
      setErgebnis(r);
      setBetrag("");
      setOrt("");
      setTeilnehmer("");
      setAnlass("");
      setVorschau(null);
      listeLaden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  const geschaeftlich = anlassArt === "GESCHAEFTLICH";
  const nachweisFehlt =
    geschaeftlich && (!ort.trim() || !teilnehmer.trim() || anlass.trim().length < 8);

  return (
    <div className="mx-auto w-full max-w-5xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Bewirtung</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Geschäftsessen sind nur zu 70 % abziehbar — und nur mit Nachweis.
            Die Maske teilt den Betrag und hält die Angaben fest, die das
            Finanzamt verlangt.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/geschenke" className="underline underline-offset-4">Geschenke</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
        </nav>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {ergebnis && (
        <div className="mb-4">
          <Meldung art="erfolg">
            Gebucht: {euro(ergebnis.brutto)} € brutto, davon {euro(ergebnis.abziehbar)} €
            abziehbar und {euro(ergebnis.nicht_abziehbar)} € nicht abziehbar.{" "}
            <Link href="/journal" className="underline underline-offset-2">Im Journal</Link>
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

      <div className="grid gap-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <form onSubmit={buchen} className="flex flex-col gap-4" noValidate>
          {/* Schritt 1: die Pflichtfrage */}
          <fieldset className="rounded-lg border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-900">
            <legend className="px-1 text-sm font-medium">Wen hast du bewirtet?</legend>
            <div className="mt-2 flex flex-col gap-2 text-sm">
              <label className="flex items-start gap-2">
                <input
                  type="radio"
                  name="anlass_art"
                  checked={anlassArt === "GESCHAEFTLICH"}
                  onChange={() => setAnlassArt("GESCHAEFTLICH")}
                  className="mt-1"
                />
                <span>
                  <strong>Geschäftspartner, Kunden, externe Dritte</strong> — auch
                  gemischt mit eigenen Mitarbeitern. Sobald ein Externer dabei ist,
                  gilt die ganze Rechnung als geschäftlich: 70 % abziehbar.
                </span>
              </label>
              <label className="flex items-start gap-2">
                <input
                  type="radio"
                  name="anlass_art"
                  checked={anlassArt === "MITARBEITER"}
                  onChange={() => setAnlassArt("MITARBEITER")}
                  className="mt-1"
                />
                <span>
                  <strong>Ausschließlich eigene Mitarbeiter</strong> — Arbeitsessen,
                  Betriebsveranstaltung ohne Gäste: 100 % abziehbar.
                </span>
              </label>
            </div>
          </fieldset>

          <div className="grid grid-cols-2 gap-3">
            <Feld
              label="Rechnungsbetrag (brutto)"
              value={betrag}
              onChange={(e) => setBetrag(e.target.value)}
              inputMode="decimal"
              placeholder="119,00"
              className="zahlen"
              required
            />
            <Feld
              label="Tag der Bewirtung"
              type="date"
              value={datum}
              onChange={(e) => setDatum(e.target.value)}
              required
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="zahlungsweg" className="text-sm font-medium text-stone-800 dark:text-stone-200">
              Bezahlt über
            </label>
            <select
              id="zahlungsweg"
              value={zahlungsweg}
              onChange={(e) => setZahlungsweg(e.target.value)}
              className={eingabeStil}
            >
              {zahlungswege.length === 0 && <option value="1200">Bank (1200)</option>}
              {zahlungswege.map((z) => (
                <option key={z.schluessel} value={z.konto_nr}>
                  {z.bezeichnung}
                </option>
              ))}
            </select>
          </div>

          {/* Schritt 2: der Nachweis */}
          {anlassArt && (
            <fieldset className="rounded-lg border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-900">
              <legend className="px-1 text-sm font-medium">
                Nachweis {geschaeftlich ? "(Pflicht, § 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG)" : "(freiwillig)"}
              </legend>
              <div className="mt-2 flex flex-col gap-3">
                <Feld
                  label="Ort der Bewirtung"
                  value={ort}
                  onChange={(e) => setOrt(e.target.value)}
                  placeholder="Ratskeller, Musterstadt"
                  required={geschaeftlich}
                />
                <Feld
                  label="Teilnehmer — alle, namentlich, auch du selbst"
                  value={teilnehmer}
                  onChange={(e) => setTeilnehmer(e.target.value)}
                  placeholder="A. Kunde (Kunde GmbH), eigener Name"
                  required={geschaeftlich}
                />
                <Feld
                  label="Anlass — konkret, „Geschäftsessen“ genügt nicht"
                  value={anlass}
                  onChange={(e) => setAnlass(e.target.value)}
                  placeholder="Abstimmung Angebot Webshop 2026"
                  required={geschaeftlich}
                />
                {geschaeftlich && (
                  <p className="text-xs text-stone-600 dark:text-stone-400">
                    Fehlt eine dieser Angaben, sind nicht 30 %, sondern 100 % nicht
                    abziehbar. Die Rechnung des Bewirtungsbetriebs gehört als Beleg
                    dazu — ab 250 € brutto mit deinem Namen darauf.
                  </p>
                )}
              </div>
            </fieldset>
          )}

          <div className="flex items-center gap-3">
            <Knopf
              type="submit"
              laedt={laedt}
              disabled={!vorschau?.vorschau.ausgeglichen || nachweisFehlt}
            >
              Buchen
            </Knopf>
            {nachweisFehlt && (
              <span className="text-sm text-stone-600 dark:text-stone-400">
                Erst den Nachweis vollständig ausfüllen.
              </span>
            )}
          </div>
        </form>

        <div className="flex flex-col gap-4">
          {vorschau && (
            <section className="rounded-lg border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-900">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-600 dark:text-stone-400">
                So wird gebucht
              </h2>
              <p className="mt-1 text-xs text-stone-600 dark:text-stone-400">
                {vorschau.vorsteuerabzug
                  ? "Regelbesteuerung: 70/30 auf das Netto, die Vorsteuer bleibt ganz."
                  : "Kleinunternehmer: 70/30 auf das Brutto, keine Vorsteuer."}
              </p>
              <table className="zahlen mt-3 w-full text-sm">
                <tbody>
                  {vorschau.vorschau.positionen.map((p) => (
                    <tr key={p.position_nr} className="border-t border-stone-100 dark:border-stone-800">
                      <td className="py-1 pr-2 text-stone-500">{p.soll_haben}</td>
                      <td className="py-1 pr-2">{p.konto_nr}</td>
                      <td className="py-1 pr-2">{p.konto_bezeichnung}</td>
                      <td className="py-1 text-right">{euro(p.betrag)} €</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="mt-2 text-sm">
                Abziehbar <strong>{euro(vorschau.abziehbar)} €</strong>, nicht abziehbar{" "}
                <strong>{euro(vorschau.nicht_abziehbar)} €</strong>
                {" "}({vorschau.regel.abziehbar_prozent} %, {vorschau.regel.paragraph}).
              </p>
            </section>
          )}

          {vorschau && vorschau.vorbehalte.length > 0 && (
            <div className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-200">
              <p className="font-medium">Noch ungeprüft:</p>
              <ul className="mt-1 list-disc space-y-1 pl-4">
                {vorschau.vorbehalte.map((v, i) => (
                  <li key={i}>{v}</li>
                ))}
              </ul>
            </div>
          )}

          {vorschau && vorschau.warnungen.length > 0 && (
            <Meldung art="hinweis">
              <ul className="list-disc space-y-1 pl-4">
                {vorschau.warnungen.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </Meldung>
          )}

          {/* Erklärung je Aufwandszeile — nicht nur die erste. */}
          {vorschau
            ? vorschau.vorschau.zeilen
                .filter((z) => z.soll_haben === "S")
                .map((z, i) => (
                  <Hinweistafel
                    key={i}
                    hint={z.hint}
                    vorspann={`${z.konto_nr} ${z.konto_bezeichnung} · ${euro(z.betrag)} €`}
                  />
                ))
            : (
              <Hinweistafel
                hint={null}
                leer="Wähle, wen du bewirtet hast, und trage den Betrag ein — dann steht hier, warum so gebucht wird."
              />
            )}
        </div>
      </div>

      <section className="mt-8">
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-600 dark:text-stone-400">
          Bewirtungen {jahr}
        </h2>
        {liste.length === 0 ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">Noch keine Bewirtung gebucht.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-stone-500">
              <tr>
                <th className="py-1 pr-2">Tag</th>
                <th className="py-1 pr-2">Ort</th>
                <th className="py-1 pr-2">Teilnehmer</th>
                <th className="py-1 pr-2">Anlass</th>
                <th className="py-1 pr-2 text-right">Brutto</th>
                <th className="py-1 text-right">Abziehbar</th>
              </tr>
            </thead>
            <tbody>
              {liste.map((b) => (
                <tr key={b.id} className="border-t border-stone-200 dark:border-stone-800">
                  <td className="zahlen py-1 pr-2">{b.tag}</td>
                  <td className="py-1 pr-2">{b.ort ?? (b.anlass_art === "MITARBEITER" ? "eigene Mitarbeiter" : "")}</td>
                  <td className="py-1 pr-2">{b.teilnehmer ?? ""}</td>
                  <td className="py-1 pr-2">{b.anlass ?? ""}</td>
                  <td className="zahlen py-1 pr-2 text-right">{euro(b.brutto)} €</td>
                  <td className="zahlen py-1 text-right">{euro(b.abziehbar)} €</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}

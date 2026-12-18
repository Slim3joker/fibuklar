"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiFehler,
  api,
  type BuchungsZeile,
  type ERechnungVorschlag,
  type OffeneERechnung,
} from "@/lib/api";
import { alsCent, ausCent } from "@/lib/betrag";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { KontoFeld } from "@/components/kontofeld";
import { Logo } from "@/components/logo";

/**
 * E-Rechnung: hochladen, Vorschlag prüfen, buchen.
 *
 * Der Ablauf ist bewusst zweistufig. Die Maschine liest die Rechnung und füllt
 * alles vor, was sie sicher weiß — Betrag, Datum, Steuersatz, Text. Was sie
 * nicht sicher weiß, lässt sie offen: vor allem das Aufwandskonto, denn ob
 * eine Rechnung Bürobedarf, Fachliteratur oder Fremdleistung ist, steht nicht
 * im XML. Gebucht wird erst, wenn der Mensch bestätigt.
 *
 * Seit S2.4 kommt der Vorschlag mit **einer Zeile je Steuersatz** (§ 14 UStG
 * verlangt die Aufteilung ohnehin auf der Rechnung). Das Aufwandskonto wird
 * deshalb je Zeile gewählt: Zwei Steuersätze bedeuten fast immer zwei
 * verschiedene Aufwandsarten — 7 % Fachliteratur neben 19 % Bürobedarf.
 * Vorher musste dafür zweimal gebucht werden, obwohl es ein Geschäftsvorfall
 * ist und einen Beleg hat.
 */

type ZeileForm = {
  konto: string;
  sollHaben: "S" | "H";
  betrag: string;
  schluessel: string;
  bezeichnung: string;
  bemessung: string | null;
  steuerbetrag: string | null;
  schluesselBezeichnung: string | null;
};

/**
 * Das Abzeichen zur Frage „ist das eine E-Rechnung im Sinne des § 14 UStG?".
 *
 * `ist_erechnung` hat DREI Zustände, nicht zwei (`services/erechnung.py`,
 * Funktion `profil_bewerten`):
 *
 *   true   Die Spezifikationskennung ist bekannt und EN-16931-konform —
 *          XRechnung oder eine EN-16931-Ausprägung.
 *   false  Die Kennung ist bekannt und reicht NICHT (MINIMUM, BASIC WL).
 *   null   Die Datei nennt gar keine Kennung, oder eine unbekannte. Der
 *          Server sagt dazu wörtlich: „konnte nicht festgestellt werden."
 *
 * Die Seite prüfte an beiden Stellen nur `=== false`. Damit sahen `null` und
 * `true` gleich aus — nämlich unauffällig. „Wir wissen es nicht" war von
 * „geprüft und in Ordnung" nicht zu unterscheiden, und zwar in der Richtung,
 * die schadet: Wer eine unbekannte Datei archiviert und sie für eine geprüfte
 * XRechnung hält, merkt den Unterschied erst, wenn jemand danach fragt.
 *
 * `true` bleibt bewusst ohne Abzeichen. Solange `null` eines trägt, ist die
 * Abwesenheit eindeutig — und ein Bestätigungsvermerk auf jeder normgerechten
 * Zeile wäre Lärm, den man nach der dritten Rechnung nicht mehr liest.
 *
 * Der Text des `null`-Falls ist der des Servers, nicht ein eigener: dort steht
 * „konnte nicht festgestellt werden". Nichts erfinden gilt auch für
 * Beschriftungen.
 */
function ErechnungAbzeichen({
  wert,
  klein = false,
}: {
  wert: boolean | null;
  klein?: boolean;
}) {
  if (wert === true) return null;
  const stil = klein
    ? "ml-2 rounded px-1.5 py-0.5 text-xs"
    : "rounded px-2 py-0.5 text-xs font-medium";
  if (wert === false) {
    return (
      <span
        className={`${stil} bg-amber-200 text-amber-900 dark:bg-amber-900 dark:text-amber-100`}
      >
        keine E-Rechnung{klein ? "" : " i. S. d. § 14 UStG"}
      </span>
    );
  }
  return (
    <span
      className={`${stil} border border-stone-400 bg-stone-100 text-stone-700 dark:border-stone-600 dark:bg-stone-800 dark:text-stone-300`}
    >
      Art nicht feststellbar
    </span>
  );
}

/**
 * Die Pflichtangaben, die der Server in der Datei NICHT gefunden hat.
 *
 * `fehlende_felder` entsteht in `services/erechnung.py` und trägt Klarnamen —
 * „Rechnungsnummer", „Rechnungsdatum", „Name des Rechnungsstellers",
 * „Gesamtbetrag brutto". Der Kommentar dort lautet: „Fehlendes benennen,
 * statt es stillschweigend als Null zu behandeln."
 *
 * Stillschweigend behandelt wurde es trotzdem — von hier. Das Feld ist an
 * zwei Stellen deklariert und wurde an keiner gelesen. Auf dem Bildschirm
 * stand statt der fehlenden Rechnungsnummer „ohne Nummer" und statt des
 * fehlenden Betrags „?", und beides liest sich wie eine Schwäche der Anzeige,
 * nicht wie ein Mangel der Rechnung.
 *
 * Anders als die Profilbegründung wird `fehlende_felder` NIRGENDS in
 * `warnungen` eingemischt (`erech_verarbeitung.py` mischt dort nur
 * `erechnung_begruendung` ein). Es gibt für diese Angabe also keinen zweiten
 * Weg zum Nutzer — sie kommt hier an oder gar nicht.
 */
function FehlendeFelder({ felder }: { felder: string[] }) {
  if (!felder.length) return null;
  return (
    <p className="mt-1 text-xs text-amber-800 dark:text-amber-400">
      In der Datei nicht gefunden: {felder.join(", ")}.
    </p>
  );
}

export default function ERechnungSeite() {
  const heute = new Date().toISOString().slice(0, 10);

  const [offene, setOffene] = useState<OffeneERechnung[]>([]);
  const [vorschlag, setVorschlag] = useState<ERechnungVorschlag | null>(null);

  // Felder des Buchungsformulars — aus dem Vorschlag vorbefüllt
  const [zeilen, setZeilen] = useState<ZeileForm[]>([]);
  const [gegenkonto, setGegenkonto] = useState("1200");
  const [gegenseite, setGegenseite] = useState<"S" | "H">("H");
  const [datum, setDatum] = useState(heute);
  const [text, setText] = useState("");

  const [fehler, setFehler] = useState("");
  const [nachtraeglich, setNachtraeglich] = useState<string[]>([]);
  const [erfolg, setErfolg] = useState("");
  const [laedt, setLaedt] = useState(false);
  const dateiFeld = useRef<HTMLInputElement>(null);

  const offeneLaden = useCallback(() => {
    api.offeneERechnungen().then(setOffene).catch(() => undefined);
  }, []);

  useEffect(() => {
    offeneLaden();
  }, [offeneLaden]);

  function vorschlagUebernehmen(v: ERechnungVorschlag) {
    setVorschlag(v);
    setZeilen(
      v.zeilen.map((z) => ({
        konto: "",
        sollHaben: z.soll_haben,
        betrag: z.betrag,
        schluessel: z.steuerschluessel ?? "",
        bezeichnung: z.bezeichnung,
        bemessung: z.bemessung,
        steuerbetrag: z.steuerbetrag,
        schluesselBezeichnung: z.steuerschluessel_bezeichnung,
      })),
    );
    setGegenkonto(v.gegenkonto);
    setGegenseite(v.gegenkonto_seite);
    setDatum(v.buchungsdatum);
    setText(v.buchungstext);
    setErfolg("");
  }

  async function hochladen(e: React.ChangeEvent<HTMLInputElement>) {
    const datei = e.target.files?.[0];
    if (!datei) return;
    setFehler("");
    setErfolg("");
    setLaedt(true);
    try {
      vorschlagUebernehmen(await api.erechnungEinlesen(datei));
      offeneLaden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
      setVorschlag(null);
    } finally {
      setLaedt(false);
      if (dateiFeld.current) dateiFeld.current.value = "";
    }
  }

  function zeileAendern(nr: number, aenderung: Partial<ZeileForm>) {
    setZeilen((alt) => alt.map((z, i) => (i === nr ? { ...z, ...aenderung } : z)));
  }

  // Das Gegenkonto trägt die Summe der Zeilen. Es wird nicht getippt, sondern
  // gerechnet: Was der Rechnungssteller aufgeteilt hat, zahlt man in einer
  // Summe. So kann der Satz gar nicht erst schief werden.
  const summeCent = zeilen.reduce((s, z) => s + alsCent(z.betrag), 0);
  const alleKontenGewaehlt = zeilen.length > 0 && zeilen.every((z) => z.konto.trim() !== "");

  async function buchen(e: React.FormEvent) {
    e.preventDefault();
    if (!vorschlag) return;
    setFehler("");
    setLaedt(true);
    try {
      const nutzlast: BuchungsZeile[] = [
        ...zeilen.map((z) => ({
          konto: z.konto.trim(),
          soll_haben: z.sollHaben,
          betrag: z.betrag,
          steuerschluessel: z.schluessel || null,
        })),
        {
          konto: gegenkonto.trim(),
          soll_haben: gegenseite,
          betrag: ausCent(summeCent),
          steuerschluessel: null,
        },
      ];
      const ergebnis = await api.buchen({
        zeilen: nutzlast,
        datum,
        belegdatum: vorschlag.rechnungsdatum,
        buchungstext: text,
        beleg_id: vorschlag.beleg_id,
        erech_id: vorschlag.erech_id,
      });
      setErfolg(`Gebucht: ${text}`);
      // Wie auf der Bankseite: Der Warnapparat des Servers lief, seine
      // Antwort wurde nicht einmal entgegengenommen.
      setNachtraeglich(ergebnis.warnungen);
      setVorschlag(null);
      setZeilen([]);
      offeneLaden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-4xl p-6">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">E-Rechnung</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            XRechnung und ZUGFeRD einlesen — die Buchung wird vorbereitet, du
            bestätigst sie.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/journal" className="underline underline-offset-4">Journal</Link>
          <Link href="/buchen" className="underline underline-offset-4">Neue Buchung</Link>
        </nav>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {erfolg && <div className="mb-4"><Meldung art="erfolg">{erfolg}</Meldung></div>}
      {nachtraeglich.map((w, i) => (
        <div key={i} className="mb-4">
          <Meldung art="hinweis">{w}</Meldung>
        </div>
      ))}

      {/* Upload */}
      {!vorschlag && (
        <section className="mb-6 rounded-lg border-2 border-dashed border-stone-300 bg-white p-6 dark:border-stone-700 dark:bg-stone-900">
          <label htmlFor="erech-datei" className="mb-1 block font-medium">
            Rechnung hochladen
          </label>
          <p className="mb-3 text-sm text-stone-600 dark:text-stone-400">
            XML (XRechnung) oder PDF mit eingebettetem XML (ZUGFeRD). Das Original
            wird unverändert im Belegarchiv aufbewahrt.
          </p>
          <input
            id="erech-datei"
            ref={dateiFeld}
            type="file"
            accept=".xml,application/xml,text/xml,application/pdf"
            onChange={hochladen}
            disabled={laedt}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm file:mr-3 file:rounded file:border-0 file:bg-stone-100 file:px-3 file:py-1 file:text-sm dark:border-stone-700 dark:bg-stone-900 dark:file:bg-stone-800"
          />
          {laedt && (
            <p role="status" className="mt-2 text-sm text-stone-600 dark:text-stone-400">
              Wird eingelesen …
            </p>
          )}
        </section>
      )}

      {/* Vorschlag */}
      {vorschlag && (
        <section className="mb-6 rounded-lg border border-teal-200 bg-teal-50 p-5 dark:border-teal-900 dark:bg-teal-950">
          <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="font-semibold text-teal-950 dark:text-teal-100">
                {vorschlag.verkaeufer ?? "Unbekannter Rechnungssteller"}
              </h2>
              <p className="text-sm text-teal-900 dark:text-teal-200">
                {vorschlag.rechnungsnummer ?? "ohne Nummer"} ·{" "}
                {vorschlag.rechnungsdatum ?? "ohne Datum"} ·{" "}
                <span className="zahlen">{vorschlag.betrag_brutto ?? "?"} €</span>
              </p>
              <FehlendeFelder felder={vorschlag.fehlende_felder} />
            </div>
            <ErechnungAbzeichen wert={vorschlag.ist_erechnung} />
          </div>

          {vorschlag.warnungen.length > 0 && (
            <div className="mb-4">
              <Meldung art="hinweis">
                <ul className="list-disc space-y-1 pl-4">
                  {vorschlag.warnungen.map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              </Meldung>
            </div>
          )}

          <form onSubmit={buchen} className="flex flex-col gap-4" noValidate>
            <Feld
              label="Buchungstext"
              value={text}
              onChange={(e) => setText(e.target.value)}
              required
              maxLength={500}
            />

            {zeilen.length === 0 ? (
              <Meldung>
                Aus dieser Rechnung ließ sich keine Buchungszeile ableiten. Bitte
                über „Neue Buchung“ von Hand erfassen — das Original liegt bereits
                im Belegarchiv.
              </Meldung>
            ) : (
              <fieldset className="flex flex-col gap-3">
                <legend className="text-sm font-medium text-teal-950 dark:text-teal-100">
                  {zeilen.length === 1
                    ? "Buchungszeile"
                    : `Buchungszeilen — je Steuersatz eine (${zeilen.length})`}
                </legend>

                {zeilen.map((z, i) => (
                  <div
                    key={i}
                    className="rounded-md border border-teal-300 bg-white p-3 dark:border-teal-800 dark:bg-stone-900"
                  >
                    <p className="mb-2 flex flex-wrap items-baseline justify-between gap-2 text-sm">
                      <span className="font-medium">{z.bezeichnung}</span>
                      <span className="zahlen text-stone-700 dark:text-stone-300">
                        {z.bemessung !== null && z.steuerbetrag !== null && (
                          <span className="mr-2 text-xs text-stone-500">
                            netto {z.bemessung} + Steuer {z.steuerbetrag} =
                          </span>
                        )}
                        {z.betrag} €
                      </span>
                    </p>
                    <div className="grid gap-3 sm:grid-cols-[1fr_8rem_8rem]">
                      <KontoFeld
                        label={`Aufwandskonto für ${z.bezeichnung}`}
                        wert={z.konto}
                        onChange={(nummer) => zeileAendern(i, { konto: nummer })}
                      />
                      <Feld
                        label="Betrag (brutto)"
                        value={z.betrag}
                        onChange={(e) => zeileAendern(i, { betrag: e.target.value })}
                        inputMode="decimal"
                        required
                        className="zahlen"
                      />
                      <Feld
                        label="Steuerschlüssel"
                        value={z.schluessel}
                        onChange={(e) => zeileAendern(i, { schluessel: e.target.value })}
                        maxLength={5}
                        className="zahlen"
                        hinweis={z.schluesselBezeichnung ?? "bitte selbst wählen"}
                      />
                    </div>
                  </div>
                ))}

                <div className="grid gap-3 sm:grid-cols-[1fr_8rem_8rem]">
                  <KontoFeld
                    label={gegenseite === "S" ? "Gegenkonto (Soll)" : "Gegenkonto (Haben)"}
                    wert={gegenkonto}
                    onChange={setGegenkonto}
                  />
                  <div className="flex flex-col gap-1.5">
                    <span className="text-sm font-medium text-stone-800 dark:text-stone-200">
                      Summe
                    </span>
                    <output className="zahlen rounded-md border border-stone-200 bg-stone-50 px-3 py-2 text-right dark:border-stone-700 dark:bg-stone-800">
                      {ausCent(summeCent)}
                    </output>
                  </div>
                  <Feld
                    label="Datum"
                    type="date"
                    value={datum}
                    onChange={(e) => setDatum(e.target.value)}
                    required
                  />
                </div>
                <p className="text-xs text-teal-900 dark:text-teal-300">
                  Das Gegenkonto trägt die Summe der Zeilen — sie wird gerechnet,
                  nicht getippt, damit der Buchungssatz gar nicht erst schief
                  werden kann.
                </p>
              </fieldset>
            )}

            <p className="text-xs text-teal-900 dark:text-teal-300">
              Das Aufwandskonto steht nicht in der Rechnung — ob das Bürobedarf,
              Fachliteratur oder Fremdleistung ist, entscheidest du, und bei
              mehreren Steuersätzen für jede Zeile einzeln. Alles andere ist aus
              dem XML vorbefüllt und bleibt änderbar.
            </p>
            <div className="flex items-center gap-3">
              <Knopf type="submit" laedt={laedt} disabled={!alleKontenGewaehlt}>
                Buchung speichern
              </Knopf>
              <button
                type="button"
                onClick={() => setVorschlag(null)}
                className="text-sm underline underline-offset-4"
              >
                Später buchen
              </button>
              <a
                href={`/api/beleg/${vorschlag.beleg_id}`}
                target="_blank"
                rel="noopener"
                className="text-sm underline underline-offset-4"
              >
                Original ansehen
              </a>
            </div>
          </form>
        </section>
      )}

      {/* Offene Rechnungen */}
      <section>
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
          Eingelesen, noch nicht gebucht
        </h2>
        {offene.length === 0 ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">
            Keine offenen E-Rechnungen.
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {offene.map((o) => (
              <li
                key={o.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-stone-200 bg-white p-3 text-sm dark:border-stone-800 dark:bg-stone-900"
              >
                <div className="min-w-0">
                  <span className="font-medium">{o.verkaeufer ?? "Unbekannt"}</span>{" "}
                  <span className="text-stone-500">
                    {o.rechnungsnummer ?? "ohne Nummer"} · {o.rechnungsdatum ?? "?"}
                  </span>
                  <ErechnungAbzeichen wert={o.ist_erechnung} klein />
                  <FehlendeFelder felder={o.fehlende_felder} />
                </div>
                <div className="flex items-center gap-3">
                  <span className="zahlen">{o.betrag_brutto ?? "?"} {o.waehrung}</span>
                  <a
                    href={`/api/beleg/${o.beleg_id}`}
                    target="_blank"
                    rel="noopener"
                    className="text-xs underline underline-offset-4"
                  >
                    Original
                  </a>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

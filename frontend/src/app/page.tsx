"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiFehler, api, type Dashboard, type Einblick, type Ich } from "@/lib/api";
import { Knopf, Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";
import { Monatsbalken } from "@/components/einblick/Monatsbalken";

const MONATE = [
  "Januar", "Februar", "März", "April", "Mai", "Juni",
  "Juli", "August", "September", "Oktober", "November", "Dezember",
];

function euro(wert: string | undefined): string {
  if (wert === undefined) return "—";
  return Number(wert).toLocaleString("de-DE", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/** Kleine Fassung des Einblicks (EINBLICK-01): Monatsverlauf wie die Anlage EÜR. */
function EinblickKachel({ jahr }: { jahr: number }) {
  const [daten, setDaten] = useState<Einblick | null>(null);
  useEffect(() => {
    let aktiv = true;
    api.einblick(jahr).then((d) => aktiv && setDaten(d)).catch(() => aktiv && setDaten(null));
    return () => {
      aktiv = false;
    };
  }, [jahr]);
  if (!daten) return null;
  return (
    <section className="mb-6 rounded-lg border border-stone-200 p-4 dark:border-stone-800">
      <div className="mb-2 flex items-baseline justify-between gap-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">Einblick {jahr}</h2>
        <span className="text-sm">
          <span className="text-stone-500">{Number(daten.ergebnis) < 0 ? "Verlust" : "Gewinn"} bisher </span>
          <span className={`zahlen ${Number(daten.ergebnis) < 0 ? "text-red-700 dark:text-red-400" : "text-teal-800 dark:text-teal-300"}`}>
            {euro(daten.ergebnis)} €
          </span>
        </span>
      </div>
      <Monatsbalken monate={daten.monate} kompakt />
      <p className="mt-2 flex gap-4 text-sm">
        <Link href="/einblick" className="underline underline-offset-4">Zum Einblick</Link>
        <Link href="/bwa" className="text-stone-600 underline underline-offset-4 dark:text-stone-400">BWA ansehen</Link>
      </p>
    </section>
  );
}

/** Eine Kennzahl. Groß genug, dass man sie im Vorbeigehen liest. */
function Zahl({
  titel,
  wert,
  zusatz,
  negativ,
  ziel,
}: {
  titel: string;
  wert: string;
  zusatz?: string;
  negativ?: boolean;
  ziel?: string;
}) {
  const inhalt = (
    <>
      <p className="text-xs font-medium uppercase tracking-wide text-stone-500">
        {titel}
      </p>
      <p
        className={`zahlen mt-1 text-2xl font-semibold ${
          negativ ? "text-red-700 dark:text-red-400" : ""
        }`}
      >
        {wert}
      </p>
      {zusatz && <p className="mt-0.5 text-xs text-stone-500">{zusatz}</p>}
    </>
  );
  const klasse =
    "rounded-lg border border-stone-200 bg-white p-4 dark:border-stone-800 dark:bg-stone-900";
  return ziel ? (
    <Link href={ziel} className={`${klasse} hover:border-teal-600`}>
      {inhalt}
    </Link>
  ) : (
    <div className={klasse}>{inhalt}</div>
  );
}

const FARBE = {
  hoch: "border-red-300 bg-red-50 dark:border-red-900 dark:bg-red-950",
  mittel: "border-amber-300 bg-amber-50 dark:border-amber-900 dark:bg-amber-950",
  niedrig: "border-stone-200 bg-stone-50 dark:border-stone-800 dark:bg-stone-900",
} as const;

/**
 * Startseite.
 *
 * Zwei Hälften: oben die Zahlen, unten was zu tun ist. Die zweite Hälfte ist
 * die wichtigere — eine Buchhaltung, die nur Zahlen zeigt, überlässt dem
 * Nutzer die Frage, ob er etwas vergessen hat. Genau die soll sie beantworten.
 */
export default function Startseite() {
  const router = useRouter();
  const [ich, setIch] = useState<Ich | null>(null);
  const [daten, setDaten] = useState<Dashboard | null>(null);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(true);

  useEffect(() => {
    api
      .ich()
      .then((i) => {
        setIch(i);
        if (i.mandant_id) {
          return api.dashboard().then(setDaten).catch(() => undefined);
        }
      })
      .catch((f) => {
        if (f instanceof ApiFehler && f.status === 401) {
          router.replace("/anmelden");
          return;
        }
        setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
      })
      .finally(() => setLaedt(false));
  }, [router]);

  async function abmelden() {
    await api.abmelden().catch(() => undefined);
    router.push("/anmelden");
    router.refresh();
  }

  if (laedt) {
    return (
      <div className="flex flex-1 items-center justify-center p-8">
        <p role="status" className="text-sm text-stone-600 dark:text-stone-400">
          Wird geladen …
        </p>
      </div>
    );
  }

  if (fehler) {
    return (
      <div className="mx-auto w-full max-w-md p-8">
        <Meldung>{fehler}</Meldung>
      </div>
    );
  }

  if (!ich) return null;

  const k = daten?.kennzahlen;
  // Vorbelegt mit Nullen: Waehrend des Ladens soll die Kachelreihe schon
  // stehen und nicht erst aufpoppen, wenn die Antwort da ist.
  const b = daten?.bereiche ?? {
    buchungen: 0,
    bank_offen: 0,
    bank_gebucht: 0,
    erechnungen_offen: 0,
    anlagen: 0,
    konten_bebucht: 0,
    belege: 0,
    belege_offen: 0,
  };
  const monatsname = daten ? MONATE[daten.zeitraum.monat - 1] : "";

  return (
    <div className="mx-auto w-full max-w-5xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-4 border-b border-stone-200 pb-5 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Übersicht</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            {ich.email}
            {!ich.zweiter_faktor_aktiv && " · zweiter Faktor nicht eingerichtet"}
          </p>
        </div>
        <Knopf
          type="button"
          onClick={abmelden}
          className="bg-stone-200 text-stone-900 hover:bg-stone-300 dark:bg-stone-800 dark:text-stone-100 dark:hover:bg-stone-700"
        >
          Abmelden
        </Knopf>
      </header>

      {!ich.mandant_id ? (
        <section className="rounded-lg border border-teal-200 bg-teal-50 p-5 dark:border-teal-900 dark:bg-teal-950">
          <h2 className="mb-1 font-medium text-teal-900 dark:text-teal-200">
            Ein Schritt fehlt noch
          </h2>
          <p className="text-sm text-teal-900 dark:text-teal-200">
            Gebucht wird immer für einen Mandanten — also für einen konkreten
            Betrieb. Sobald er angelegt ist, kann es losgehen.
          </p>
          <Link
            href="/mandant"
            className="mt-3 inline-block rounded-md bg-teal-800 px-4 py-2 text-sm font-medium text-white hover:bg-teal-900"
          >
            Mandant anlegen
          </Link>
        </section>
      ) : (
        <>
          {k && (
            <section className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Zahl
                titel={`Ergebnis ${monatsname}`}
                wert={`${euro(k.ergebnis_monat)} €`}
                zusatz={`seit Jahresbeginn ${euro(k.ergebnis_jahr)} €`}
                negativ={Number(k.ergebnis_monat ?? 0) < 0}
                ziel="/bwa"
              />
              <Zahl
                titel={`Umsatz ${monatsname}`}
                wert={`${euro(k.umsatz_monat)} €`}
                zusatz={`seit Jahresbeginn ${euro(k.umsatz_jahr)} €`}
                ziel="/bwa"
              />
              <Zahl
                titel="Bankbestand"
                wert={`${euro(k.bank)} €`}
                zusatz={
                  k.bank_offen
                    ? `${k.bank_offen} Umsatz${k.bank_offen === 1 ? "" : "e"} noch nicht zugeordnet`
                    : "alle Umsätze zugeordnet"
                }
                negativ={Number(k.bank) < 0}
                ziel={k.bank_offen ? "/bank" : "/konten/1200"}
              />
              <Zahl
                titel="Anlagevermögen"
                wert={`${euro(k.anlagen_restbuchwert)} €`}
                zusatz={`${k.anlagen_anzahl} Anlagegüter, Restbuchwert`}
                ziel="/anlagen"
              />
            </section>
          )}

          {daten && daten.verlauf.length > 0 && <EinblickKachel jahr={daten.zeitraum.jahr} />}

          {daten && daten.zu_tun.length > 0 && (
            <section className="mb-6">
              <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
                Was noch zu tun ist
              </h2>
              <ul className="flex flex-col gap-2">
                {daten.zu_tun.map((p, i) => (
                  <li key={i} className={`rounded-lg border p-4 ${FARBE[p.dringlichkeit]}`}>
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="font-medium">{p.titel}</p>
                        <p className="mt-0.5 text-sm text-stone-700 dark:text-stone-300">
                          {p.text}
                        </p>
                      </div>
                      {p.ziel && (
                        <Link
                          href={p.ziel}
                          className="shrink-0 rounded-md border border-stone-400 px-3 py-1.5 text-sm hover:border-teal-700 dark:border-stone-600"
                        >
                          Erledigen
                        </Link>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {daten && daten.zu_tun.length === 0 && (
            <section className="mb-6 rounded-lg border border-teal-200 bg-teal-50 p-4 text-sm text-teal-900 dark:border-teal-900 dark:bg-teal-950 dark:text-teal-200">
              Nichts offen. Buchungen, Rechnungen und Abschreibungen sind auf Stand.
            </section>
          )}

          <div className="grid gap-6 lg:grid-cols-2">
            <section>
              <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
                Zuletzt gebucht
              </h2>
              {daten && daten.letzte_buchungen.length > 0 ? (
                <ul className="flex flex-col gap-1 text-sm">
                  {daten.letzte_buchungen.map((b) => (
                    <li
                      key={b.beleg_nr}
                      className="flex justify-between gap-3 border-b border-stone-100 py-1.5 dark:border-stone-800"
                    >
                      <span className="min-w-0 truncate">
                        <span className="zahlen text-stone-400">
                          {new Date(b.datum).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" })}
                        </span>{" "}
                        <span className={b.storniert ? "text-stone-400 line-through" : ""}>
                          {b.text}
                        </span>
                      </span>
                      <span className="zahlen shrink-0 text-stone-600 dark:text-stone-400">
                        {euro(b.betrag)} €
                      </span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-stone-600 dark:text-stone-400">
                  Noch nichts gebucht.
                </p>
              )}
              <Link
                href="/journal"
                className="mt-2 inline-block text-sm underline underline-offset-4"
              >
                Ganzes Journal
              </Link>
            </section>

            <section>
              <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
                Bereiche
              </h2>
              {/* Jede Kachel sagt, was hinter ihr liegt. Zehn gleich
                  aussehende Kaesten sind eine Liste von Links, kein
                  Ueberblick — und sie lassen eine App leer wirken, in der
                  gearbeitet wurde. Die Zahlen sind an anderer Stelle bereits
                  erhoben und werden hier nur weitergereicht. */}
              <div className="grid grid-cols-2 gap-2 text-sm">
                {(
                  [
                    [
                      "/belege",
                      "Belegeingang",
                      b.belege_offen
                        ? `${b.belege_offen} Beleg${b.belege_offen === 1 ? "" : "e"} noch nicht gebucht`
                        : "PDFs hochladen und zuordnen",
                    ],
                    [
                      "/schnellbuchung",
                      "Schnellbuchung",
                      "Viele Belege untereinander prüfen und buchen",
                    ],
                    ["/buchen", "Buchen", "Konto an Gegenkonto, auch aufgeteilt"],
                    [
                      "/journal",
                      "Journal",
                      `${b.buchungen} Buchung${b.buchungen === 1 ? "" : "en"} dieses Jahr`,
                    ],
                    [
                      "/bank",
                      "Bankumsätze",
                      b.bank_offen
                        ? `${b.bank_offen} offen, ${b.bank_gebucht} gebucht`
                        : b.bank_gebucht
                          ? `${b.bank_gebucht} zugeordnet`
                          : "Kontoauszug einlesen",
                    ],
                    [
                      "/erechnung",
                      "E-Rechnung",
                      b.erechnungen_offen
                        ? `${b.erechnungen_offen} noch nicht gebucht`
                        : "ZUGFeRD und XRechnung",
                    ],
                    [
                      "/anlagen",
                      "Anlagen und AfA",
                      b.anlagen === 1 ? "1 Anlagegut" : `${b.anlagen} Anlagegüter`,
                    ],
                    [
                      "/konten",
                      "Konten und Salden",
                      `${b.konten_bebucht} Konten bebucht`,
                    ],
                    ["/einblick", "Einblick", "Wohin das Geld fließt, wie die Anlage EÜR"],
                    ["/bwa", "Auswertung (BWA)", "Kaskade und Vorjahresvergleich"],
                    ["/eur", "Anlage EÜR", "Formularzeilen des Jahrgangs"],
                    [
                      "/einkommensteuer",
                      "Einkommensteuer",
                      "Vom Gewinn zur Steuer, mit Splitting und Soli",
                    ],
                    ["/abschluss", "Jahresabschluss", "Homeoffice, Arbeitszimmer"],
                    [
                      "/wertabgabe",
                      "Private Entnahmen",
                      "Kfz, Waren, Telefon — Zeile 20 und 21",
                    ],
                    ["/bewirtung", "Bewirtung", "70/30 mit Nachweis"],
                    ["/geschenke", "Geschenke", "Freigrenze je Empfänger und Jahr"],
                    ["/ustva", "Umsatzsteuer", "Voranmeldung zum Abschreiben"],
                    ["/ki", "KI-Vorschläge", "Nur nötig, wenn deine KI Buchungen vorschlägt"],
                    ["/einstellungen/agent-zugaenge", "Agent-Zugänge", "Schlüssel für Bots und KI-Agenten"],
                  ] as [string, string, string][]
                ).map(([ziel, name, unterzeile]) => (
                  <Link
                    key={ziel}
                    href={ziel}
                    className="rounded-lg border border-stone-200 bg-white p-3 hover:border-teal-600 dark:border-stone-800 dark:bg-stone-900"
                  >
                    <span className="block font-medium">{name}</span>
                    <span className="mt-0.5 block text-xs text-stone-500">
                      {unterzeile}
                    </span>
                  </Link>
                ))}
              </div>
            </section>
          </div>

          {daten && daten.hinweise.length > 0 && (
            <section className="mt-6">
              <Meldung art="hinweis">
                <ul className="list-disc space-y-1 pl-4">
                  {daten.hinweise.map((h, i) => (
                    <li key={i}>{h}</li>
                  ))}
                </ul>
              </Meldung>
            </section>
          )}
        </>
      )}
    </div>
  );
}

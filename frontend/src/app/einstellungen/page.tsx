"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ApiFehler, api, type UStStatus } from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

/**
 * Umsatzsteuer-Status des Betriebs.
 *
 * Der Status wurde bei der Ersteinrichtung einmal geschrieben und war danach
 * unerreichbar — es gab keine Route, die ihn ändern konnte. Daran hingen drei
 * Auswertungen: die Anlage EÜR ordnet die Erlöse danach zu (Zeile 12 statt
 * Zeile 15), die Umsatzsteuer-Voranmeldung wertet ihn aus, und die
 * Erfassungsmaske zeigt die EÜR-Zeile danach an. Jede Kleinunternehmerin
 * bekam still die Regelbesteuerung.
 *
 * Zwei Dinge, die diese Seite bewusst anders macht als ein Häkchen in einem
 * Einstellungsdialog:
 *
 * 1. **Sie verlangt ein Datum und einen Grund.** Der Wechsel verändert die
 *    Zuordnung sämtlicher Erlöse des Zeitraums. Wer das in zwei Jahren
 *    nachvollziehen muss, braucht mehr als ein Häkchen.
 * 2. **Sie zeigt den Verlauf.** Ein alter Zeitraum wird nach dem Status
 *    ausgewertet, der damals galt — nicht nach dem von heute.
 */
export default function EinstellungenSeite() {
  const [status, setStatus] = useState<UStStatus | null>(null);
  const [kleinunternehmer, setKleinunternehmer] = useState(false);
  const [verfahren, setVerfahren] = useState<"SOLL" | "IST">("SOLL");
  const [gueltigAb, setGueltigAb] = useState(`${new Date().getFullYear()}-01-01`);
  const [grund, setGrund] = useState("");

  // Stammdaten (S0.6). Steuernummer und USt-IdNr werden für Anlage EÜR und
  // Voranmeldung gebraucht und liegen serverseitig verschlüsselt.
  const [sdName, setSdName] = useState("");
  const [sdRechtsform, setSdRechtsform] = useState("");
  const [sdSteuernummer, setSdSteuernummer] = useState("");
  const [sdUstId, setSdUstId] = useState("");
  const [sdErfolg, setSdErfolg] = useState("");
  const [sdLaedt, setSdLaedt] = useState(false);

  const [fehler, setFehler] = useState("");
  const [erfolg, setErfolg] = useState("");
  const [laedt, setLaedt] = useState(false);

  const laden = useCallback(() => {
    api
      .ustStatus()
      .then((s) => {
        setStatus(s);
        if (s.aktuell) {
          setKleinunternehmer(s.aktuell.kleinunternehmer);
          setVerfahren(s.aktuell.ust_verfahren);
        }
      })
      .catch((f) => setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler."));
    api
      .mandantStammdaten()
      .then((s) => {
        setSdName(s.name);
        setSdRechtsform(s.rechtsform ?? "");
        setSdSteuernummer(s.steuernummer ?? "");
        setSdUstId(s.ust_id ?? "");
      })
      .catch(() => {
        // Noch kein Mandant angelegt: kein Fehler, nur nichts zu zeigen.
      });
  }, []);

  async function stammdatenSpeichern(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setSdErfolg("");
    setSdLaedt(true);
    try {
      const d = await api.mandantStammdatenSpeichern({
        name: sdName,
        rechtsform: sdRechtsform || null,
        steuernummer: sdSteuernummer || null,
        ust_id: sdUstId || null,
      });
      setSdName(d.name);
      setSdRechtsform(d.rechtsform ?? "");
      setSdSteuernummer(d.steuernummer ?? "");
      setSdUstId(d.ust_id ?? "");
      setSdErfolg("Stammdaten gespeichert.");
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setSdLaedt(false);
    }
  }

  useEffect(() => {
    laden();
  }, [laden]);

  async function absenden(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setErfolg("");
    setLaedt(true);
    try {
      const ergebnis = await api.ustStatusSetzen({
        kleinunternehmer,
        ust_verfahren: verfahren,
        gueltig_ab: gueltigAb,
        grund,
      });
      setErfolg(
        `Gespeichert, gültig ab ${gueltigAb}.` +
          (ergebnis.ersetzte_saetze > 0
            ? " Der bisherige Eintrag begann am selben Tag und wurde ersetzt — er steht im Protokoll."
            : " Der bisherige Eintrag wurde am Vortag beendet."),
      );
      setGrund("");
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  const aktuell = status?.aktuell ?? null;
  const eingabeStil =
    "rounded-md border border-stone-300 bg-white px-3 py-2 text-stone-900 shadow-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100";

  return (
    <div className="mx-auto w-full max-w-3xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Umsatzsteuer-Status</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Bestimmt, wie Erlöse in der Anlage EÜR zugeordnet werden und ob eine
            Voranmeldung abzugeben ist.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/ustva" className="underline underline-offset-4">Umsatzsteuer</Link>
          <Link href="/eur" className="underline underline-offset-4">Anlage EÜR</Link>
          <Link href="/einstellungen/agent-zugaenge" className="underline underline-offset-4">Agent-Zugänge</Link>
        </nav>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}
      {erfolg && <div className="mb-4"><Meldung art="erfolg">{erfolg}</Meldung></div>}

      {/* Stammdaten des Betriebs (S0.6) */}
      <form
        onSubmit={stammdatenSpeichern}
        className="mb-6 flex flex-col gap-4 rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900"
        noValidate
      >
        <div>
          <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">
            Stammdaten des Betriebs
          </h2>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Steuernummer und USt-IdNr. werden für die Anlage EÜR und die
            Umsatzsteuer-Voranmeldung gebraucht. Sie werden verschlüsselt
            gespeichert.
          </p>
        </div>

        {sdErfolg && <Meldung art="erfolg">{sdErfolg}</Meldung>}

        <Feld
          label="Name des Betriebs"
          value={sdName}
          onChange={(e) => setSdName(e.target.value)}
          required
          maxLength={200}
        />
        <Feld
          label="Rechtsform (optional)"
          value={sdRechtsform}
          onChange={(e) => setSdRechtsform(e.target.value)}
          maxLength={100}
          hinweis="Einzelunternehmen, Freiberufler, GbR …"
        />
        <Feld
          label="Steuernummer (optional)"
          value={sdSteuernummer}
          onChange={(e) => setSdSteuernummer(e.target.value)}
          maxLength={25}
          hinweis="Wie vom Finanzamt vergeben, z. B. 21/815/08150"
        />
        <Feld
          label="USt-IdNr. (optional)"
          value={sdUstId}
          onChange={(e) => setSdUstId(e.target.value)}
          maxLength={20}
          hinweis="Länderkürzel und Nummer, z. B. DE123456789"
        />
        <div>
          <Knopf type="submit" disabled={sdLaedt}>
            {sdLaedt ? "Speichert …" : "Stammdaten speichern"}
          </Knopf>
        </div>
      </form>

      {/* Aktueller Stand */}
      <section className="mb-6 rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900">
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-500">
          Heute gültig
        </h2>
        {!aktuell ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">
            Für heute ist kein Status hinterlegt. Die Auswertungen gehen dann von
            der Regelbesteuerung aus — sichtbar, aber ungeprüft.
          </p>
        ) : (
          <dl className="grid grid-cols-[10rem_1fr] gap-y-1.5 text-sm">
            <dt className="font-medium">Besteuerung</dt>
            <dd>
              {aktuell.kleinunternehmer
                ? "Kleinunternehmer nach § 19 UStG"
                : "Regelbesteuerung"}
            </dd>
            <dt className="font-medium">Verfahren</dt>
            <dd>
              {aktuell.ust_verfahren === "IST"
                ? "Ist-Besteuerung (§ 20 UStG)"
                : "Soll-Besteuerung"}
            </dd>
            <dt className="font-medium">Gültig ab</dt>
            <dd className="zahlen">{aktuell.gueltig_ab}</dd>
            {aktuell.grund && (
              <>
                <dt className="font-medium">Grund</dt>
                <dd>{aktuell.grund}</dd>
              </>
            )}
          </dl>
        )}
        {aktuell?.kleinunternehmer && (
          <p className="mt-4 rounded-md border border-teal-200 bg-teal-50 p-3 text-sm text-teal-900 dark:border-teal-900 dark:bg-teal-950 dark:text-teal-200">
            Als Kleinunternehmer besteht <strong>kein Vorsteuerabzug</strong>
            {" "}(§ 19 Abs. 1 Satz 4 UStG). Gebuchte Vorsteuer bleibt in der
            Voranmeldung unberücksichtigt und gehört als Teil der
            Anschaffungskosten auf das Aufwandskonto. Von der Steuerschuldnerschaft
            als Leistungsempfänger (§ 13b UStG) und von der Erwerbsbesteuerung
            befreit § 19 UStG dagegen nicht.
          </p>
        )}
      </section>

      {/* Ändern */}
      <form
        onSubmit={absenden}
        className="mb-6 flex flex-col gap-4 rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900"
        noValidate
      >
        <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">
          Ändern
        </h2>

        <div className="flex flex-col gap-1.5">
          <span className="text-sm font-medium text-stone-800 dark:text-stone-200">
            Besteuerung
          </span>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="besteuerung"
              className="mt-1"
              checked={!kleinunternehmer}
              onChange={() => setKleinunternehmer(false)}
            />
            <span>
              <strong>Regelbesteuerung</strong> — Umsatzsteuer wird ausgewiesen und
              abgeführt, Vorsteuer ist abziehbar.
            </span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="besteuerung"
              className="mt-1"
              checked={kleinunternehmer}
              onChange={() => setKleinunternehmer(true)}
            />
            <span>
              <strong>Kleinunternehmer (§ 19 UStG)</strong> — keine Umsatzsteuer auf
              eigene Umsätze, dafür kein Vorsteuerabzug. Die Erlöse gehen in Zeile 12
              der Anlage EÜR statt in Zeile 15.
            </span>
          </label>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <label htmlFor="verfahren" className="text-sm font-medium text-stone-800 dark:text-stone-200">
              Verfahren
            </label>
            <select
              id="verfahren"
              value={verfahren}
              onChange={(e) => setVerfahren(e.target.value as "SOLL" | "IST")}
              className={eingabeStil}
            >
              <option value="SOLL">Soll-Besteuerung (nach vereinbarten Entgelten)</option>
              <option value="IST">Ist-Besteuerung nach § 20 UStG</option>
            </select>
            {/* Die Wahl wird gespeichert und historisiert, aber nur die
                Soll-Besteuerung wird gerechnet. Das gehört hierher und nicht
                erst in die Voranmeldung: Wer die Option wählt, nimmt sonst an,
                sie wirke. Dieselbe Offenheit wie beim §-19-Absatz unten. */}
            <p className="text-xs text-amber-700 dark:text-amber-500">
              Die Wahl wird gespeichert und historisiert, in die Berechnung geht
              sie bisher nur als Hinweis ein. Die Umsatzsteuer-Voranmeldung
              ordnet nach dem Leistungsdatum zu (Soll-Besteuerung). Für die
              Ist-Besteuerung nach § 20 UStG braucht FibuKlar die Verknüpfung
              zwischen einer Zahlung und der Rechnung, die sie ausgleicht — die
              gibt es noch nicht.
            </p>
          </div>
          <Feld
            label="Gültig ab"
            type="date"
            value={gueltigAb}
            onChange={(e) => setGueltigAb(e.target.value)}
            required
            hinweis="Meist der 1. Januar"
          />
        </div>

        <Feld
          label="Grund"
          value={grund}
          onChange={(e) => setGrund(e.target.value)}
          required
          maxLength={500}
          hinweis="Warum gilt das ab diesem Datum? Zum Beispiel: Umsatz im Vorjahr unter der Grenze des § 19 UStG"
        />

        <Knopf type="submit" laedt={laedt} disabled={grund.trim().length < 3}>
          Status speichern
        </Knopf>
        <p className="text-xs text-stone-600 dark:text-stone-400">
          Der bisherige Eintrag wird nicht überschrieben, sondern beendet. Ein
          Zeitraum vor dem Wechsel wird weiterhin nach dem Status ausgewertet, der
          damals galt — sonst wäre eine alte Voranmeldung nicht mehr erklärbar.
        </p>
        <p className="text-xs text-amber-700 dark:text-amber-500">
          Ob die Kleinunternehmerregelung für dich gilt, entscheidet das
          Umsatzsteuergesetz und nicht diese App. Die Umsatzgrenzen des § 19 UStG
          prüft FibuKlar nicht.
        </p>
      </form>

      {/* Verlauf */}
      {status && status.verlauf.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
            Verlauf
          </h2>
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-stone-200 text-left text-xs uppercase text-stone-500 dark:border-stone-700">
                <th scope="col" className="pb-2">Ab</th>
                <th scope="col" className="pb-2">Bis</th>
                <th scope="col" className="pb-2">Besteuerung</th>
                <th scope="col" className="pb-2">Grund</th>
              </tr>
            </thead>
            <tbody>
              {status.verlauf.map((v, i) => (
                <tr key={i} className="border-b border-stone-100 dark:border-stone-800">
                  <td className="zahlen py-1.5">{v.gueltig_ab}</td>
                  <td className="zahlen py-1.5">{v.gueltig_bis ?? "offen"}</td>
                  <td className="py-1.5">
                    {v.kleinunternehmer ? "§ 19 UStG" : "Regelbesteuerung"}
                    {v.ust_verfahren === "IST" ? " · Ist" : ""}
                  </td>
                  <td className="py-1.5 text-stone-600 dark:text-stone-400">
                    {v.grund ?? ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}

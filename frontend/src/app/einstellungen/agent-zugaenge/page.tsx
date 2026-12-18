"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  ApiFehler,
  api,
  type AgentZugaenge,
  type AgentZugangNeu,
} from "@/lib/api";
import { Feld, Knopf, Meldung } from "@/components/formular";
import { Logo } from "@/components/logo";

/**
 * Agent-Zugänge anlegen und sperren (AGENT-ZUGANG-UI-01).
 *
 * Ein Agent-Zugang ist ein Schlüssel, mit dem ein Bot oder KI-Agent über
 * `/api/agent` in deinem Namen arbeitet: Belege einliefern, lesen, buchen.
 * Bis Dezember 2026 ging das nur mit einem Befehl auf dem Server.
 *
 * Bewusst so gebaut:
 * 1. **Passwort und 2FA-Code bei jedem Anlegen.** Der Zugang wirkt weiter,
 *    wenn du längst abgemeldet bist.
 * 2. **Der Schlüssel erscheint genau einmal.** Gespeichert wird nur seine
 *    Prüfsumme; wer ihn verliert, sperrt den Zugang und legt einen neuen an.
 * 3. **Sperren ist endgültig** und braucht einen Grund, damit es später
 *    erklärbar bleibt.
 */

const STAND_TEXT: Record<string, string> = {
  AKTIV: "aktiv",
  ABGELAUFEN: "abgelaufen",
  WIDERRUFEN: "gesperrt",
};

function datum(iso: string | null): string {
  if (!iso) return "noch nie";
  return new Date(iso).toLocaleString("de-DE", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function AgentZugaengeSeite() {
  const [daten, setDaten] = useState<AgentZugaenge | null>(null);
  const [fehler, setFehler] = useState("");

  const [bezeichnung, setBezeichnung] = useState("");
  const [rechte, setRechte] = useState<string[]>(["LESEN"]);
  const [tage, setTage] = useState("30");
  const [passwort, setPasswort] = useState("");
  const [code, setCode] = useState("");
  const [laedt, setLaedt] = useState(false);

  const [neu, setNeu] = useState<AgentZugangNeu | null>(null);
  const [kopiert, setKopiert] = useState(false);

  const [sperrId, setSperrId] = useState<string | null>(null);
  const [sperrGrund, setSperrGrund] = useState("");
  const [sperrLaedt, setSperrLaedt] = useState(false);

  const laden = useCallback(() => {
    api
      .agentZugaenge()
      .then((d) => {
        setDaten(d);
        setTage((t) => t || String(d.tage_vorschlag));
      })
      .catch((f) => setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler."));
  }, []);

  useEffect(() => {
    laden();
  }, [laden]);

  function rechtUmschalten(recht: string) {
    setRechte((alt) =>
      alt.includes(recht) ? alt.filter((r) => r !== recht) : [...alt, recht],
    );
  }

  async function anlegen(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setNeu(null);
    setKopiert(false);
    setLaedt(true);
    try {
      const ergebnis = await api.agentZugangAnlegen({
        bezeichnung: bezeichnung.trim(),
        rechte,
        tage: Number(tage),
        passwort,
        code: code.trim(),
      });
      setNeu(ergebnis);
      setBezeichnung("");
      setRechte(["LESEN"]);
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      // Passwort und Code nie im Formular stehen lassen, auch nicht nach einem Fehler.
      setPasswort("");
      setCode("");
      setLaedt(false);
    }
  }

  async function kopieren() {
    if (!neu) return;
    try {
      await navigator.clipboard.writeText(neu.token);
      setKopiert(true);
    } catch {
      setFehler("Kopieren ging nicht. Bitte den Schlüssel von Hand markieren und kopieren.");
    }
  }

  async function sperren(e: React.FormEvent) {
    e.preventDefault();
    if (!sperrId) return;
    setFehler("");
    setSperrLaedt(true);
    try {
      await api.agentZugangSperren(sperrId, sperrGrund.trim());
      setSperrId(null);
      setSperrGrund("");
      laden();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setSperrLaedt(false);
    }
  }

  const tageZahl = Number(tage);
  const hoechstens = daten?.tage_hoechstens ?? 365;
  const eingabeGueltig =
    bezeichnung.trim().length > 0 &&
    rechte.length > 0 &&
    Number.isInteger(tageZahl) &&
    tageZahl >= 1 &&
    tageZahl <= hoechstens &&
    passwort.length > 0 &&
    /^\d{6}$/.test(code.trim());

  const aktive = daten?.zugaenge.filter((z) => z.stand === "AKTIV") ?? [];
  const alte = daten?.zugaenge.filter((z) => z.stand !== "AKTIV") ?? [];

  return (
    <div className="mx-auto w-full max-w-3xl p-6">
      <header className="mb-6 flex flex-wrap items-start justify-between gap-3 border-b border-stone-200 pb-4 dark:border-stone-800">
        <div>
          <Logo />
          <h1 className="mt-1 text-2xl font-semibold">Agent-Zugänge</h1>
          <p className="mt-1 text-sm text-stone-600 dark:text-stone-400">
            Schlüssel für Bots und KI-Agenten, die über die Agent-Schnittstelle
            in deinem Namen Belege einliefern, lesen oder buchen.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/" className="underline underline-offset-4">Übersicht</Link>
          <Link href="/einstellungen" className="underline underline-offset-4">Einstellungen</Link>
          <Link href="/ki" className="underline underline-offset-4">KI-Vorschläge</Link>
        </nav>
      </header>

      {fehler && <div className="mb-4"><Meldung>{fehler}</Meldung></div>}

      {/* Der neue Schlüssel, genau einmal */}
      {neu && (
        <section className="mb-6 rounded-lg border border-amber-300 bg-amber-50 p-5 dark:border-amber-800 dark:bg-amber-950">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-amber-900 dark:text-amber-200">
            Dein neuer Schlüssel
          </h2>
          <p className="mt-1 text-sm text-amber-900 dark:text-amber-200">
            {neu.hinweis} Gültig bis {datum(neu.laeuft_ab_am)}.
          </p>
          <code
            className="mt-3 block break-all rounded-md border border-amber-300 bg-white p-3 font-mono text-sm text-stone-900 dark:border-amber-800 dark:bg-stone-900 dark:text-stone-100"
            aria-label="Neuer Agent-Schlüssel"
          >
            {neu.token}
          </code>
          <div className="mt-3 flex flex-wrap gap-3">
            <Knopf type="button" onClick={kopieren}>
              {kopiert ? "Kopiert" : "Schlüssel kopieren"}
            </Knopf>
            <button
              type="button"
              className="text-sm underline underline-offset-4"
              onClick={() => setNeu(null)}
            >
              Ich habe ihn gesichert, ausblenden
            </button>
          </div>
          <p className="mt-3 text-xs text-amber-900 dark:text-amber-200">
            Gib den Schlüssel nur dem Programm, für das er gedacht ist, und
            schreib ihn nicht in Chats oder E-Mails. Wer ihn hat, arbeitet mit
            den Rechten dieses Zugangs in deinen Büchern.
          </p>
        </section>
      )}

      {/* Aktive Zugänge */}
      <section className="mb-6 rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900">
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-stone-500">
          Aktiv
        </h2>
        {!daten ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">Lädt …</p>
        ) : aktive.length === 0 ? (
          <p className="text-sm text-stone-600 dark:text-stone-400">
            Kein aktiver Zugang. Kein Bot kann gerade in deinen Büchern arbeiten.
          </p>
        ) : (
          <ul className="flex flex-col gap-3">
            {aktive.map((z) => (
              <li key={z.id} className="rounded-md border border-stone-200 p-3 dark:border-stone-700">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <p className="font-medium">{z.bezeichnung}</p>
                    <p className="mt-0.5 text-xs text-stone-600 dark:text-stone-400">
                      {z.rechte.join(", ")} · gültig bis {datum(z.laeuft_ab_am)} ·
                      zuletzt benutzt: {datum(z.zuletzt_benutzt_am)}
                    </p>
                  </div>
                  {sperrId !== z.id && (
                    <button
                      type="button"
                      className="text-sm text-red-700 underline underline-offset-4 dark:text-red-400"
                      onClick={() => {
                        setSperrId(z.id);
                        setSperrGrund("");
                      }}
                    >
                      Sperren
                    </button>
                  )}
                </div>
                {sperrId === z.id && (
                  <form onSubmit={sperren} className="mt-3 flex flex-col gap-3" noValidate>
                    <Feld
                      label="Grund für das Sperren"
                      value={sperrGrund}
                      onChange={(e) => setSperrGrund(e.target.value)}
                      maxLength={500}
                      hinweis="Zum Beispiel: Arbeit erledigt, Schlüssel verloren, Bot abgeschaltet"
                      autoFocus
                    />
                    <div className="flex flex-wrap gap-3">
                      <Knopf type="submit" laedt={sperrLaedt} disabled={sperrGrund.trim().length < 3}>
                        Endgültig sperren
                      </Knopf>
                      <button
                        type="button"
                        className="text-sm underline underline-offset-4"
                        onClick={() => setSperrId(null)}
                      >
                        Abbrechen
                      </button>
                    </div>
                    <p className="text-xs text-stone-600 dark:text-stone-400">
                      Ein gesperrter Zugang lässt sich nicht wieder öffnen. Was
                      er schon gebucht hat, bleibt gebucht.
                    </p>
                  </form>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Neuer Zugang */}
      {daten && !daten.zweiter_faktor_aktiv ? (
        <section className="mb-6">
          <Meldung art="hinweis">
            Ohne eingerichtete Zwei-Faktor-Anmeldung lässt sich kein Agent-Zugang anlegen.
          </Meldung>
        </section>
      ) : (
        <form
          onSubmit={anlegen}
          className="mb-6 flex flex-col gap-4 rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900"
          noValidate
        >
          <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">
            Neuer Zugang
          </h2>

          <Feld
            label="Bezeichnung"
            value={bezeichnung}
            onChange={(e) => setBezeichnung(e.target.value)}
            maxLength={200}
            hinweis="Steht in der Liste und an jeder Buchung des Bots, z. B. „Buchhaltungs-Agent (Claude)“"
          />

          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1 text-sm font-medium text-stone-800 dark:text-stone-200">
              Rechte
            </legend>
            {(daten?.rechte ?? []).map(({ recht, text }) => (
              <label key={recht} className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={rechte.includes(recht)}
                  onChange={() => rechtUmschalten(recht)}
                />
                <span>
                  <strong className="font-mono text-xs">{recht}</strong>
                  {text && <> · {text}</>}
                </span>
              </label>
            ))}
          </fieldset>

          <Feld
            label="Laufzeit in Tagen"
            type="number"
            inputMode="numeric"
            min={1}
            max={hoechstens}
            value={tage}
            onChange={(e) => setTage(e.target.value)}
            hinweis={`1 bis ${hoechstens} Tage. Lieber kurz: Ein neuer Zugang ist schnell angelegt.`}
          />

          <div className="grid gap-3 sm:grid-cols-2">
            <Feld
              label="Dein Passwort"
              type="password"
              autoComplete="current-password"
              value={passwort}
              onChange={(e) => setPasswort(e.target.value)}
            />
            <Feld
              label="Code aus der Authenticator-App"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </div>

          <div>
            <Knopf type="submit" laedt={laedt} disabled={!eingabeGueltig}>
              Zugang anlegen
            </Knopf>
          </div>
          <p className="text-xs text-stone-600 dark:text-stone-400">
            Passwort und Code werden bei jedem neuen Zugang abgefragt, weil der
            Zugang auch dann weiterarbeitet, wenn du abgemeldet bist. Mehrere
            Fehlversuche sperren das Konto für eine Weile, wie bei der Anmeldung.
          </p>
        </form>
      )}

      {/* Abgelaufen und gesperrt */}
      {alte.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-stone-500">
            Abgelaufen und gesperrt
          </h2>
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-stone-200 text-left text-xs uppercase text-stone-500 dark:border-stone-700">
                <th scope="col" className="pb-2">Bezeichnung</th>
                <th scope="col" className="pb-2">Rechte</th>
                <th scope="col" className="pb-2">Stand</th>
                <th scope="col" className="pb-2">Zuletzt benutzt</th>
              </tr>
            </thead>
            <tbody>
              {alte.map((z) => (
                <tr key={z.id} className="border-b border-stone-100 align-top dark:border-stone-800">
                  <td className="py-1.5">{z.bezeichnung}</td>
                  <td className="py-1.5 font-mono text-xs">{z.rechte.join(", ")}</td>
                  <td className="py-1.5">
                    {STAND_TEXT[z.stand] ?? z.stand}
                    {z.widerrufen_grund && (
                      <span className="block text-xs text-stone-500">{z.widerrufen_grund}</span>
                    )}
                  </td>
                  <td className="zahlen py-1.5">{datum(z.zuletzt_benutzt_am)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}

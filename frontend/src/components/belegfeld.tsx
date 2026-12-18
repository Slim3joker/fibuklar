"use client";

import { useEffect, useRef, useState } from "react";

import { ApiFehler, api } from "@/lib/api";

/**
 * Der Beleg an der Buchungsmaske — einmal, für beide Masken.
 *
 * WARUM ES DIESES BAUTEIL GIBT
 *
 * Die Auswahl des Belegs stand zweimal da: in `/buchen` und in `/erfassen`.
 * Die beiden Kopien waren schon auseinandergelaufen — verschiedene
 * Meldungstexte, und der Hinweis „lag bereits im Archiv" war in der einen
 * ein eigener Satz und in der anderen ein Anhängsel hinter der Prüfsumme.
 * Dasselbe Muster hat dieses Projekt an vier anderen Stellen schon
 * eingeholt; die Antwort war jedes Mal, die zweite Kopie abzuschaffen.
 *
 * WAS ES BESSER MACHT ALS BEIDE VORLAGEN
 *
 * Kommt der Beleg aus dem Belegeingang, ist er bereits im Archiv und bereits
 * zugeordnet. Beide Masken zeigten trotzdem ein leeres Dateifeld mit der
 * Aufschrift „Beleg (optional)" und darunter klein den Hinweis, woher er
 * kommt. Das liest sich wie eine Aufforderung, etwas hochzuladen, das längst
 * da ist — der häufigste Grund, warum dieselbe Rechnung ein zweites Mal
 * ausgewählt wurde.
 *
 * Deshalb zwei Zustände statt einem: Ist ein Beleg zugeordnet, steht das da,
 * und das Dateifeld erscheint erst, wenn jemand ausdrücklich einen anderen
 * wählen will. Ist keiner zugeordnet, ist es wie bisher.
 *
 * Ein doppelter Upload entstünde ohnehin nicht — der Server gibt bei
 * gleichem Hash den vorhandenen Beleg zurück, statt einen zweiten anzulegen
 * (services/belege.py). Die Arbeit macht man sich aber zweimal, und beim
 * zweiten Griff in den Ordner erwischt man nicht sicher dieselbe Datei.
 */

export type BelegHerkunft = "EINGANG" | "UPLOAD";

export type Belegfeld = {
  /** Die ID für `beleg_id` an der Buchung. `null`, solange keiner hängt. */
  belegId: string | null;
  /** Nach dem Speichern aufrufen — die nächste Buchung fängt ohne Beleg an. */
  zuruecksetzen: () => void;
  /** Ist die Vorschau aufgeklappt? Die rechte Spalte fragt danach. */
  vorschauOffen: boolean;
  /** Was in der Vorschau steht — Quelle und ob es ein PDF ist. */
  vorschau: { quelle: string; istPdf: boolean } | null;
  /** Alles, was die Darstellung braucht. Nicht selbst auswerten. */
  intern: {
    herkunft: BelegHerkunft | null;
    anzeige: string;
    doppelt: boolean;
    laedt: boolean;
    tauschen: boolean;
    setTauschen: (w: boolean) => void;
    offen: boolean;
    setOffen: (w: boolean) => void;
    feld: React.RefObject<HTMLInputElement | null>;
    waehlen: (e: React.ChangeEvent<HTMLInputElement>) => Promise<void>;
    fragtNach: Weg | null;
    setFragtNach: (w: Weg | null) => void;
    grund: string;
    setGrund: (w: string) => void;
    arbeitet: boolean;
    ablehnung: string;
    ausfuehren: () => Promise<void>;
  };
};

/** Was mit einem Fehlupload geschehen soll. */
export type Weg = "LOESCHEN" | "AUS_EINGANG";

/**
 * @param ausEingang Beleg-ID aus der Adresse, wenn aus dem Belegeingang
 *                   gekommen — sonst `null`.
 * @param nameAusEingang Dateiname zum Anzeigen; nur Beiwerk.
 * @param onFehler Die Maske zeigt Fehler an ihrer eigenen Stelle; dieses
 *                 Bauteil hat keine.
 */
export function useBelegfeld(
  ausEingang: string | null,
  nameAusEingang: string | null,
  onFehler: (text: string) => void,
): Belegfeld {
  // Der Anfangszustand kommt aus der Adresse und nicht aus einem Effekt:
  // Was sich aus der Adresse ergibt, ist kein nachträglicher Zustand.
  const [belegId, setBelegId] = useState<string | null>(ausEingang);
  const [herkunft, setHerkunft] = useState<BelegHerkunft | null>(
    ausEingang ? "EINGANG" : null,
  );
  const [anzeige, setAnzeige] = useState(
    ausEingang ? nameAusEingang || "Beleg aus dem Belegeingang" : "",
  );
  const [doppelt, setDoppelt] = useState(false);
  const [laedt, setLaedt] = useState(false);
  // Ob das Dateifeld ausgeklappt ist, obwohl schon ein Beleg hängt.
  const [tauschen, setTauschen] = useState(false);
  // Ob die Vorschau aufgeklappt ist. Sie startet zu: Die Datei wird erst
  // geladen, wenn jemand sie sehen will — ein Beleg kann groß sein, und bei
  // einer Buchung aus dem Belegeingang ist oft schon klar, was drinsteht.
  const [offen, setOffen] = useState(false);
  // Welcher Weg gerade abgefragt wird — Löschen oder nur aus dem Eingang
  // nehmen. `null`, solange niemand danach gefragt hat.
  const [fragtNach, setFragtNach] = useState<Weg | null>(null);
  const [grund, setGrund] = useState("");
  const [arbeitet, setArbeitet] = useState(false);
  // Die Antwort des Servers, wenn er das Löschen ablehnt. Sie steht in ganzen
  // Sätzen und nennt den Ausweg — deshalb wird sie gezeigt und nicht durch
  // einen eigenen Text ersetzt.
  const [ablehnung, setAblehnung] = useState("");
  const feld = useRef<HTMLInputElement>(null);

  async function ausfuehren() {
    if (!belegId || !fragtNach) return;
    const text = grund.trim();
    if (!text) return;
    setArbeitet(true);
    setAblehnung("");
    onFehler("");
    try {
      if (fragtNach === "LOESCHEN") {
        await api.belegLoeschen(belegId, text);
      } else {
        await api.belegVerwerfen(belegId, text);
      }
      // In beiden Fällen hängt der Beleg nicht mehr an dieser Buchung: Beim
      // Löschen gibt es ihn nicht mehr, beim Aus-dem-Eingang-Nehmen soll er
      // hier nicht weiterverwendet werden — wer ihn doch braucht, wählt ihn
      // neu.
      zuruecksetzen();
    } catch (f) {
      if (f instanceof ApiFehler && f.status === 409) {
        // Der Beleg gehört zu einer Aufzeichnung. Kein Fehler des Nutzers —
        // deshalb bleibt die Abfrage stehen und bietet den anderen Weg an.
        setAblehnung(f.message);
        setFragtNach("AUS_EINGANG");
      } else {
        onFehler(
          f instanceof ApiFehler ? f.message : "Das hat leider nicht geklappt.",
        );
        setFragtNach(null);
      }
    } finally {
      setArbeitet(false);
    }
  }

  async function waehlen(e: React.ChangeEvent<HTMLInputElement>) {
    const datei = e.target.files?.[0];
    if (!datei) return;
    setLaedt(true);
    onFehler("");
    try {
      const info = await api.belegHochladen(datei);
      setBelegId(info.beleg_id);
      setHerkunft("UPLOAD");
      setAnzeige(
        `${datei.name} · ${(info.groesse / 1024).toFixed(0)} KB · Prüfsumme ${info.hash_kurz}`,
      );
      // Eigener Zustand und nicht Teil des Anzeigetextes: Wer versehentlich
      // die Rechnung vom Vormonat auswählt, bekäme sonst dieselbe zufriedene
      // Meldung wie bei einer neuen Datei.
      setDoppelt(info.bereits_vorhanden);
      setTauschen(false);
      setOffen(false);
    } catch (f) {
      onFehler(
        f instanceof ApiFehler ? f.message : "Der Beleg konnte nicht abgelegt werden.",
      );
      setBelegId(null);
      setHerkunft(null);
      setAnzeige("");
      setDoppelt(false);
      if (feld.current) feld.current.value = "";
    } finally {
      setLaedt(false);
    }
  }

  function zuruecksetzen() {
    setBelegId(null);
    setHerkunft(null);
    setAnzeige("");
    setDoppelt(false);
    setTauschen(false);
    setOffen(false);
    setFragtNach(null);
    setGrund("");
    setAblehnung("");
    if (feld.current) feld.current.value = "";
  }

  return {
    belegId,
    zuruecksetzen,
    vorschauOffen: offen && belegId !== null,
    vorschau: belegId
      ? {
          quelle: `/api/beleg/${belegId}`,
          // Am Anzeigetext und nicht am Typ aus der Datenbank: Der Text ist
          // das, was der Nutzer sieht, und beim Upload steht der Dateiname
          // darin, bevor irgendetwas gelesen wurde.
          istPdf:
            anzeige.toLowerCase().includes(".pdf") ||
            !anzeige.toLowerCase().match(/\.(jpe?g|png)/),
        }
      : null,
    intern: {
      herkunft,
      anzeige,
      doppelt,
      laedt,
      tauschen,
      setTauschen,
      offen,
      setOffen,
      feld,
      waehlen,
      fragtNach,
      setFragtNach,
      grund,
      setGrund,
      arbeitet,
      ablehnung,
      ausfuehren,
    },
  };
}

export function BelegFeld({ griff }: { griff: Belegfeld }) {
  const {
    herkunft,
    anzeige,
    doppelt,
    laedt,
    tauschen,
    setTauschen,
    offen,
    setOffen,
    feld,
    waehlen,
    fragtNach,
    setFragtNach,
    grund,
    setGrund,
    arbeitet,
    ablehnung,
    ausfuehren,
  } = griff.intern;
  const haengt = griff.belegId !== null;
  const quelle = griff.belegId ? `/api/beleg/${griff.belegId}` : null;

  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-sm font-medium text-stone-800 dark:text-stone-200">
        Beleg {haengt ? "" : "(optional)"}
      </span>

      {haengt && (
        <div className="rounded-md border border-teal-200 bg-teal-50 px-3 py-2 dark:border-teal-900 dark:bg-teal-950/40">
          <p className="text-sm text-teal-900 dark:text-teal-200">
            <span aria-hidden="true">✓ </span>
            {herkunft === "EINGANG"
              ? "Aus dem Belegeingang übernommen und zugeordnet"
              : "Abgelegt und zugeordnet"}
          </p>
          <p className="mt-0.5 break-all text-xs text-teal-800 dark:text-teal-400">{anzeige}</p>

          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1">
            <button
              type="button"
              onClick={() => setOffen(!offen)}
              aria-expanded={offen}
              className="text-xs font-medium underline underline-offset-4 hover:text-teal-700"
            >
              {offen ? "Vorschau schließen" : "Beleg ansehen"}
            </button>
            {quelle && (
              <a
                href={quelle}
                target="_blank"
                rel="noopener"
                className="text-xs underline underline-offset-4 hover:text-teal-700"
              >
                In neuem Tab
              </a>
            )}
            {!tauschen && (
              <button
                type="button"
                onClick={() => setTauschen(true)}
                className="text-xs underline underline-offset-4 hover:text-teal-700"
              >
                Anderen Beleg wählen
              </button>
            )}
            {/* „Entfernen" nimmt ihn nur von dieser Buchung ab. Die Datei
                bleibt im Archiv — das ist der Normalfall und harmlos. */}
            <button
              type="button"
              onClick={griff.zuruecksetzen}
              className="text-xs text-stone-600 underline underline-offset-4 hover:text-stone-900 dark:text-stone-400"
            >
              Von der Buchung lösen
            </button>
            {/* Das hier ist der andere Fall: Es ist gar kein Beleg. Bewusst
                als letzter Punkt und in Rot — und die Abfrage danach
                verlangt einen Grund, statt nur „wirklich?" zu fragen. */}
            {!fragtNach && (
              <button
                type="button"
                onClick={() => setFragtNach("LOESCHEN")}
                className="text-xs text-stone-600 underline underline-offset-4 hover:text-red-700 dark:text-stone-400"
              >
                Datei löschen
              </button>
            )}
          </div>

          {fragtNach && (
            <div className="mt-3 rounded border border-stone-300 bg-white p-3 dark:border-stone-700 dark:bg-stone-900">
              {ablehnung ? (
                <p className="text-xs text-amber-700 dark:text-amber-500">{ablehnung}</p>
              ) : (
                <p className="text-xs text-stone-700 dark:text-stone-300">
                  {fragtNach === "LOESCHEN"
                    ? "Die Datei wird aus dem Archiv entfernt. Das geht nur, solange keine Buchung auf sie zeigt — und es wird protokolliert."
                    : "Der Beleg bleibt erhalten, verschwindet aber aus dem Belegeingang."}
                </p>
              )}
              <label
                htmlFor="beleg-grund"
                className="mt-2 block text-xs font-medium text-stone-800 dark:text-stone-200"
              >
                Warum?
              </label>
              <input
                id="beleg-grund"
                value={grund}
                onChange={(e) => setGrund(e.target.value)}
                maxLength={500}
                autoFocus
                placeholder={
                  fragtNach === "LOESCHEN"
                    ? "z. B. AGB statt Rechnung hochgeladen"
                    : "z. B. schon gebucht"
                }
                className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1 text-sm dark:border-stone-700 dark:bg-stone-900"
              />
              <div className="mt-2 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={ausfuehren}
                  disabled={arbeitet || !grund.trim()}
                  className="rounded-md bg-red-700 px-3 py-1 text-xs font-medium text-white disabled:opacity-40 hover:bg-red-800"
                >
                  {fragtNach === "LOESCHEN"
                    ? "Endgültig löschen"
                    : "Aus dem Eingang nehmen"}
                </button>
                <button
                  type="button"
                  onClick={() => setFragtNach(null)}
                  className="text-xs underline underline-offset-4"
                >
                  Abbrechen
                </button>
                {arbeitet && (
                  <span role="status" className="text-xs text-stone-600">
                    Einen Moment …
                  </span>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      {doppelt && (
        <p className="text-xs text-amber-700 dark:text-amber-500">
          Diese Datei liegt bereits im Archiv. Es wird kein zweiter Beleg angelegt — die
          Buchung verweist auf den vorhandenen. Falls du eigentlich eine andere Datei
          meintest, wähle sie jetzt aus.
        </p>
      )}

      {(!haengt || tauschen) && (
        <input
          id="beleg"
          ref={feld}
          type="file"
          accept="application/pdf,image/jpeg,image/png"
          onChange={waehlen}
          disabled={laedt}
          aria-label={haengt ? "Anderen Beleg wählen" : "Beleg wählen"}
          className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm file:mr-3 file:rounded file:border-0 file:bg-stone-100 file:px-3 file:py-1 file:text-sm dark:border-stone-700 dark:bg-stone-900 dark:file:bg-stone-800"
        />
      )}

      {laedt && (
        <p role="status" className="text-xs text-stone-600 dark:text-stone-400">
          Wird abgelegt …
        </p>
      )}

      {!haengt && (
        <p className="text-xs text-stone-600 dark:text-stone-400">
          PDF, JPEG oder PNG. Der Beleg wird beim Erfassen fest mit der Buchung verknüpft —
          nachträglich geht das nicht, weil Buchungen unveränderbar sind.
        </p>
      )}
    </div>
  );
}

/**
 * Die Belegvorschau für die rechte Spalte.
 *
 * WARUM SIE NICHT MEHR UNTER DEM DATEIFELD STEHT
 *
 * Dort lag sie im Formular — zwischen „Buchungstext" und „Speichern". Eine
 * aufgeklappte Rechnung schob den Speichern-Knopf um knapp dreißig Zentimeter
 * nach unten, und genau dann, wenn man beides gleichzeitig braucht: Man sieht
 * auf den Beleg, um den Betrag abzutippen. Nebeneinander ist das eine
 * Handbewegung, untereinander sind es zwei Bildschirmseiten.
 *
 * Die rechte Spalte trägt schon „Das passiert" — den Buchungssatz, der aus
 * den Eingaben entsteht. Der Beleg gehört daneben: links, was man eingibt;
 * rechts, woher es kommt und was daraus wird.
 *
 * GELADEN WIRD ERST BEIM AUFKLAPPEN
 *
 * Ein Beleg kann groß sein, und bei einer Buchung aus dem Belegeingang ist
 * oft schon klar, was drinsteht. `vorschauOffen` ist deshalb anfangs falsch
 * und die Datei wird gar nicht erst angefordert.
 *
 * GROSS GENUG ZUM ABLESEN
 *
 * Die Vorschau war ein Drittel der Seite breit und 34rem hoch — ein
 * Rechnungskopf, kein Beleg. Abgetippt wird aber die Zeile mit dem Betrag,
 * und die steht unten. Jetzt nimmt sie fast die ganze Bildschirmhöhe, die
 * Maske gibt ihr die breitere Spalte (`/buchen`), und „Groß anzeigen" legt
 * den Beleg über die ganze Seite. Dabei liegt er nur EINMAL im Dokument:
 * Solange die große Ansicht offen ist, steht in der Spalte ein Platzhalter —
 * sonst würde die Datei zweimal geladen.
 */
export function BelegVorschau({ griff }: { griff: Belegfeld }) {
  const [gross, setGross] = useState(false);

  // Escape schließt die große Ansicht — wie jedes Fenster, das sich über die
  // Seite legt.
  useEffect(() => {
    if (!gross) return;
    function beiTaste(e: KeyboardEvent) {
      if (e.key === "Escape") setGross(false);
    }
    document.addEventListener("keydown", beiTaste);
    return () => document.removeEventListener("keydown", beiTaste);
  }, [gross]);

  if (!griff.vorschauOffen || !griff.vorschau) return null;
  const { quelle, istPdf } = griff.vorschau;
  // Der PDF-Betrachter des Browsers passt die Seite an die Breite an, statt
  // sie verkleinert in die Mitte zu setzen.
  const pdfQuelle = `${quelle}#view=FitH`;

  // PDFs kommen in einen Rahmen, Bilder direkt — für beides erlaubt die
  // Anwendung ihre eigene Herkunft (core/http.sicherheitskopfzeilen,
  // `einbettbar`).
  const inhalt = (hoehe: string, bildhoehe: string) =>
    istPdf ? (
      <iframe
        src={pdfQuelle}
        title="Beleg"
        className={`${hoehe} w-full rounded border border-stone-200 bg-white dark:border-stone-700`}
      />
    ) : (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={quelle}
        alt="Beleg"
        className={`${bildhoehe} w-full rounded border border-stone-200 bg-white object-contain dark:border-stone-700`}
      />
    );

  return (
    <section className="rounded-lg border border-stone-200 bg-white p-5 dark:border-stone-800 dark:bg-stone-900">
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">
          Der Beleg
        </h2>
        <button
          type="button"
          onClick={() => setGross(true)}
          className="text-sm underline underline-offset-4 hover:text-teal-700"
        >
          Groß anzeigen
        </button>
      </div>
      {gross ? (
        <p className="rounded border border-dashed border-stone-300 p-6 text-center text-sm text-stone-500 dark:border-stone-700">
          Der Beleg ist gerade groß geöffnet.
        </p>
      ) : (
        inhalt("h-[80vh] min-h-[34rem]", "max-h-[80vh]")
      )}
      <p className="mt-2 text-xs text-stone-600 dark:text-stone-400">
        Zeigt der Rahmen nichts an, öffnet &bdquo;In neuem Tab&ldquo; die Datei
        direkt.
      </p>

      {gross && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Beleg, große Ansicht"
          className="fixed inset-0 z-50 flex flex-col bg-stone-900/80 p-3 sm:p-5"
          onClick={() => setGross(false)}
        >
          <div
            className="flex min-h-0 flex-1 flex-col rounded-lg bg-white p-3 shadow-2xl dark:bg-stone-900"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-2 flex items-center justify-between gap-3">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-500">
                Der Beleg
              </h2>
              <button
                type="button"
                autoFocus
                onClick={() => setGross(false)}
                className="rounded-md border border-stone-300 px-3 py-1 text-sm hover:bg-stone-100 dark:border-stone-700 dark:hover:bg-stone-800"
              >
                Schließen (Esc)
              </button>
            </div>
            <div className="flex min-h-0 flex-1 overflow-auto">
              {inhalt("h-full min-h-0", "max-h-full")}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

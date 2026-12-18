"use client";

import type { ReactNode } from "react";

import type { Hint } from "@/lib/api";

/**
 * „Warum so?" — der Erklär-Hint zu einer Buchung.
 *
 * WARUM EIN GEMEINSAMES BAUTEIL
 *
 * Es gab diese Tafel zweimal: in der Kontenmaske (`/buchen`) vollständig, in
 * der Einsteigermaske (`/erfassen`) nur mit `kurz` und `paragraph`. Genau
 * verkehrt herum — die ausführliche Fassung steht in `hint_lang_md`, und dort
 * stehen die Einschränkungen, die dem Einsteiger fehlen:
 *
 *   „Als Kleinunternehmer nach § 19 UStG hast du keinen Vorsteuerabzug —
 *    dann ist der volle Bruttobetrag dein Aufwand."
 *
 * Wer das nicht liest, bucht als Kleinunternehmer netto plus Vorsteuer und
 * setzt seinen Aufwand dauerhaft zu niedrig an. Die Kontenmaske zeigte den
 * Satz, die Einsteigermaske nicht — die Ebene also, die ihn braucht.
 *
 * Zwei Fassungen derselben Anzeige laufen wieder auseinander. Deshalb hier
 * eine.
 *
 * ZUR AUSZEICHNUNG
 *
 * Die Spalte heißt `hint_lang_md` und enthält Markdown, allerdings nur zwei
 * Formen: Absätze durch Leerzeilen und `**fett**`. Beides wird hier von Hand
 * umgesetzt statt mit einer Markdown-Bibliothek — die brächte einen
 * HTML-Pfad mit, den diese Anzeige nicht braucht. React setzt jeden Text als
 * Text; ohne `dangerouslySetInnerHTML` gibt es hier keine Einschleusung.
 *
 * Vorher wurden die Sternchen weggeworfen. Sie stehen aber nicht zur Zierde:
 * Ausgezeichnet ist jeweils der Vorbehalt („**Wichtig:**", „**Voraussetzung:**").
 */

/** Zerlegt einen Absatz an `**` und zeichnet jeden zweiten Teil fett aus. */
function fett(absatz: string): ReactNode[] {
  const teile = absatz.split("**");
  // Ungerade Anzahl Teile = paarige Sternchen. Ist ein Sternchenpaar
  // unvollständig, wird nichts ausgezeichnet und die Marker verschwinden —
  // lieber schmucklos als mitten im Satz fett beginnend.
  if (teile.length % 2 === 0) return [absatz.replace(/\*\*/g, "")];
  return teile.map((teil, i) =>
    i % 2 === 1 ? <strong key={i}>{teil}</strong> : <span key={i}>{teil}</span>,
  );
}

export function Hinweistafel({
  hint,
  vorspann,
  leer,
}: {
  /** `null` heißt: es gibt noch nichts zu erklären (kein Konto gewählt). */
  hint: Hint | null;
  /** Zeile über der Erklärung, z. B. auf welche Buchungszeile sie sich bezieht. */
  vorspann?: ReactNode;
  /** Was statt der Erklärung steht, solange `hint` fehlt. */
  leer?: string;
}) {
  return (
    <section className="rounded-lg border border-teal-200 bg-teal-50 p-5 dark:border-teal-900 dark:bg-teal-950">
      <h2 className="mb-2 text-sm font-semibold uppercase tracking-wider text-teal-800 dark:text-teal-400">
        Warum so?
      </h2>
      {!hint ? (
        <p className="text-sm text-teal-900 dark:text-teal-200">
          {leer ??
            "Hier steht zu jeder Zeile, warum sie so gebucht wird — sobald ein Konto und ein Betrag eingetragen sind."}
        </p>
      ) : (
        <>
          {vorspann && (
            <p className="mb-2 text-xs text-teal-700 dark:text-teal-400">{vorspann}</p>
          )}
          <p className="text-sm font-medium text-teal-950 dark:text-teal-100">
            {hint.kurz}
          </p>
          {hint.lang && (
            <div className="mt-3 space-y-2 text-sm text-teal-900 dark:text-teal-200">
              {hint.lang.split("\n\n").map((absatz, i) => (
                <p key={i}>{fett(absatz)}</p>
              ))}
            </div>
          )}
          {hint.paragraph && (
            <p className="mt-3 text-xs text-teal-700 dark:text-teal-400">
              Rechtsgrundlage: {hint.paragraph}
            </p>
          )}
          {!hint.verifiziert && (
            <p className="mt-3 text-xs text-amber-800 dark:text-amber-500">
              Diese Erklärung ist noch nicht gegen eine Primärquelle geprüft.
            </p>
          )}
        </>
      )}
    </section>
  );
}

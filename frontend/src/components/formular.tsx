/**
 * Formularbausteine.
 *
 * Die Barrierefreiheit steckt hier drin, nicht in jeder Seite einzeln:
 * jedes Feld hat ein echtes <label>, Fehler haengen per aria-describedby am
 * Feld und werden als role="alert" angesagt. Das ist Vorgabe aus
 * SECURITY.md §11 (WCAG 2.1 AA) — und es ist einfacher, das an einer Stelle
 * richtig zu machen als an zwanzig.
 */
"use client";

import { forwardRef, useId } from "react";

type FeldProps = {
  label: string;
  fehler?: string;
  hinweis?: string;
} & React.InputHTMLAttributes<HTMLInputElement>;

export const Feld = forwardRef<HTMLInputElement, FeldProps>(function Feld(
  { label, fehler, hinweis, className = "", ...rest },
  ref,
) {
  const id = useId();
  const hinweisId = `${id}-hinweis`;
  const fehlerId = `${id}-fehler`;
  const beschriebenVon =
    [hinweis ? hinweisId : null, fehler ? fehlerId : null].filter(Boolean).join(" ") ||
    undefined;

  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-sm font-medium text-stone-800 dark:text-stone-200">
        {label}
      </label>
      {hinweis && (
        <p id={hinweisId} className="text-xs text-stone-600 dark:text-stone-400">
          {hinweis}
        </p>
      )}
      <input
        {...rest}
        id={id}
        ref={ref}
        aria-describedby={beschriebenVon}
        aria-invalid={fehler ? true : undefined}
        className={
          "rounded-md border bg-white px-3 py-2 text-stone-900 shadow-sm " +
          "dark:bg-stone-900 dark:text-stone-100 " +
          (fehler
            ? "border-red-600 dark:border-red-500 "
            : "border-stone-300 dark:border-stone-700 ") +
          className
        }
      />
      {fehler && (
        <p id={fehlerId} role="alert" className="text-sm text-red-700 dark:text-red-400">
          {fehler}
        </p>
      )}
    </div>
  );
});

export function Knopf({
  laedt,
  children,
  className = "",
  ...rest
}: { laedt?: boolean } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      {...rest}
      disabled={rest.disabled || laedt}
      // aria-busy statt nur eines Spinners: Screenreader melden damit, dass
      // gearbeitet wird, ohne dass es sichtbar sein muss.
      aria-busy={laedt || undefined}
      className={
        "rounded-md bg-teal-800 px-4 py-2 font-medium text-white shadow-sm " +
        "hover:bg-teal-900 disabled:cursor-not-allowed disabled:opacity-60 " +
        className
      }
    >
      {laedt ? "Bitte warten …" : children}
    </button>
  );
}

/** Fehlermeldung, die den Fokus bekommt, damit sie auch vorgelesen wird. */
export function Meldung({
  art = "fehler",
  children,
}: {
  art?: "fehler" | "hinweis" | "erfolg";
  children: React.ReactNode;
}) {
  const farben = {
    fehler:
      "border-red-300 bg-red-50 text-red-900 dark:border-red-800 dark:bg-red-950 dark:text-red-200",
    hinweis:
      "border-stone-300 bg-stone-100 text-stone-800 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200",
    erfolg:
      "border-teal-300 bg-teal-50 text-teal-900 dark:border-teal-800 dark:bg-teal-950 dark:text-teal-200",
  }[art];

  return (
    <div
      role={art === "fehler" ? "alert" : "status"}
      className={`rounded-md border px-3 py-2 text-sm ${farben}`}
    >
      {children}
    </div>
  );
}

export function Karte({
  titel,
  beschreibung,
  children,
}: {
  titel: string;
  beschreibung?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-1 items-center justify-center px-4 py-10">
      <div className="w-full max-w-md">
        <div className="mb-6">
          <p className="mb-1 text-xs font-semibold uppercase tracking-widest text-teal-800 dark:text-teal-500">
            FibuKlar
          </p>
          <h1 className="text-2xl font-semibold text-balance">{titel}</h1>
          {beschreibung && (
            <p className="mt-2 text-sm text-stone-600 dark:text-stone-400">{beschreibung}</p>
          )}
        </div>
        <div className="rounded-lg border border-stone-200 bg-white p-6 shadow-sm dark:border-stone-800 dark:bg-stone-900">
          {children}
        </div>
      </div>
    </div>
  );
}

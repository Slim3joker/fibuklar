"use client";

/**
 * Herunterladen einer Auswertung als PDF.
 *
 * Bewusst ein gewöhnlicher Verweis und kein `fetch` mit Blob: Der Browser
 * schickt das Sitzungscookie mit, liest den Dateinamen aus
 * `Content-Disposition` und legt die Datei dort ab, wo der Nutzer seine
 * Downloads erwartet. Ein selbstgebauter Blob-Download müsste all das
 * nachbilden und würde die Datei zusätzlich durch den Arbeitsspeicher der
 * Seite schleusen — bei einer Auswertung, die sämtliche Salden enthält, ohne
 * jeden Gewinn.
 *
 * Kein `target="_blank"`: Die Antwort ist `attachment`, es öffnet sich also
 * nichts, was ein leeres Fenster zurückließe.
 */
export function PdfKnopf({ href, titel }: { href: string; titel: string }) {
  return (
    <a
      href={href}
      download
      className="inline-flex items-center gap-1.5 rounded-md border border-stone-300 px-3 py-1.5 text-sm text-stone-800 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-200 dark:hover:bg-stone-800"
    >
      <span aria-hidden="true">↓</span>
      {titel}
    </a>
  );
}

import Link from "next/link";

/**
 * Wortmarke „Fibu?Klar!" (Entwurf B, 05.11.2026): Schreibmaschinenschrift in
 * Versalien, Satzzeichen grün, darunter der doppelte Summenstrich — das
 * Buchhaltungszeichen für „abgeschlossen". Aus der Frage wird die Antwort.
 *
 * Der Link führt zur Übersicht. Die Schrift (IBM Plex Mono) liefert layout.tsx
 * selbst aus; es gibt keine Bilddatei, die nachgeladen werden müsste.
 */
export function Logo({ className = "" }: { className?: string }) {
  return (
    <Link
      href="/"
      aria-label="FibuKlar — zur Übersicht"
      title="Zur Übersicht"
      className={`group mb-3 inline-block rounded-sm focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-teal-700 ${className}`}
    >
      <span className="font-mono text-lg font-semibold uppercase leading-none tracking-wide text-stone-900 dark:text-stone-100">
        Fibu
        <span className="text-teal-700 dark:text-teal-400">?</span>
        Klar
        <span className="text-teal-700 dark:text-teal-400">!</span>
      </span>
      {/* Summenstrich: zwei feine Linien, die bei Hover zusammenrücken */}
      <span
        aria-hidden="true"
        className="mt-1.5 block h-[5px] border-y-2 border-teal-700 transition-[height] group-hover:h-[3px] dark:border-teal-400"
      />
    </Link>
  );
}

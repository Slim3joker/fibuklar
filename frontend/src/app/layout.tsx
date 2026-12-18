import type { Metadata } from "next";
// Schriften der Ledgerline-Vorlage als Pakete (fontsource): Die Dateien kommen
// aus npm ins Abbild und werden von FibuKlar selbst ausgeliefert. Bewusst
// KEINE Schriften ueber next/font/google — das laedt beim Bauen von
// Google-Servern, und SECURITY.md sagt "Kein Google Fonts (Selbst-hosten)".
// Nur lateinische Teilmengen kommen beim Browser an (unicode-range).
import "@fontsource-variable/newsreader/opsz.css";
import "@fontsource-variable/newsreader/opsz-italic.css";
import "@fontsource/ibm-plex-mono/400.css";
import "@fontsource/ibm-plex-mono/500.css";
import "@fontsource/ibm-plex-mono/600.css";
import "./globals.css";
import { DemoBand, DemoFuss } from "@/components/demorahmen";

export const metadata: Metadata = {
  title: "FibuKlar",
  description: "Buchhaltung für Freelancer und Kleinunternehmer",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    // lang="de" ist keine Kosmetik: Screenreader waehlen danach die Aussprache,
    // Browser die Silbentrennung. WCAG 2.1, Kriterium 3.1.1.
    <html lang="de" className="h-full antialiased">
      <body className="flex min-h-full flex-col bg-stone-50 text-stone-900 dark:bg-stone-950 dark:text-stone-100">
        {/* Sprungmarke fuer Tastaturnutzer: erste fokussierbare Stelle der Seite,
            sichtbar nur bei Fokus. WCAG 2.4.1 */}
        <a
          href="#inhalt"
          className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded focus:bg-teal-800 focus:px-4 focus:py-2 focus:text-white"
        >
          Zum Inhalt springen
        </a>
        {/* Die schwarze Linie am oberen Rand ist das Erkennungszeichen der
            Ledgerline-Vorlage — wie der Kopf einer Zeitungsseite. */}
        <div aria-hidden="true" className="h-[3px] shrink-0 bg-stone-950 dark:bg-teal-700" />
        <DemoBand />
        <main id="inhalt" className="flex flex-1 flex-col">
          {children}
        </main>
        <DemoFuss />
      </body>
    </html>
  );
}

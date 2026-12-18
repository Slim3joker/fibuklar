"use client";

import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { Suspense, useEffect, useRef, useState } from "react";

import { ApiFehler, api, zielNachAnmeldung } from "@/lib/api";
import { Feld, Karte, Knopf, Meldung } from "@/components/formular";

/**
 * Anmeldung in zwei Schritten.
 *
 * Der zweite Schritt braucht zwingend den Vorgangsschein aus dem ersten —
 * ohne ihn ist keine Sitzung zu bekommen. Das ist keine Bequemlichkeit der
 * Oberflaeche, sondern die Absicherung gegen den schwersten Befund des
 * Sicherheitsreviews: Vorher liess sich der Passwortschritt schlicht
 * ueberspringen.
 */
export default function AnmeldenSeite() {
  // `useSearchParams` verlangt in dieser Next-Fassung eine Suspense-Grenze —
  // dasselbe Muster wie in /erfassen.
  return (
    <Suspense fallback={<p className="p-6 text-sm text-stone-500">Wird geladen …</p>}>
      <AnmeldenInhalt />
    </Suspense>
  );
}

function AnmeldenInhalt() {
  const router = useRouter();
  const [schritt, setSchritt] = useState<"passwort" | "code">("passwort");
  const [email, setEmail] = useState("");
  const [passwort, setPasswort] = useState("");
  const [vorgang, setVorgang] = useState("");
  const [code, setCode] = useState("");
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(false);
  const codeFeld = useRef<HTMLInputElement>(null);
  // Der Direkteinstieg fuer die Entwicklung. `null` heisst „noch nicht
  // gefragt", die leere Zeichenkette „gibt es hier nicht" — in Produktion
  // ist der Router gar nicht eingehaengt und der Aufruf endet mit 404.
  const [direktAls, setDirektAls] = useState<string | null>(null);
  // Die öffentliche Demo: kein Formular, kein „Konto anlegen", nur ein Knopf.
  const [istDemo, setIstDemo] = useState(false);
  // Wohin es nach der Anmeldung geht, und ob man wegen einer fehlenden
  // Sitzung hier ist. Gesetzt von `zurAnmeldung` in lib/api.ts.
  const suche = useSearchParams();
  const ziel = zielNachAnmeldung(suche.get("weiter"));
  const abgelaufen = suche.get("abgelaufen") === "1";

  useEffect(() => {
    api
      .entwicklungAnmeldungMoeglich()
      .then((a) => {
        setDirektAls(a.email);
        setIstDemo(a.demo === true);
      })
      .catch(() => setDirektAls(""));
  }, []);

  // Nach dem Wechsel in den zweiten Schritt den Fokus mitnehmen, sonst muss
  // ein Tastaturnutzer sich neu orientieren.
  useEffect(() => {
    if (schritt === "code") codeFeld.current?.focus();
  }, [schritt]);

  async function passwortAbsenden(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setLaedt(true);
    try {
      const antwort = await api.anmelden(email, passwort);
      setVorgang(antwort.vorgang);
      setSchritt("code");
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  async function direktAnmelden() {
    setFehler("");
    setLaedt(true);
    try {
      await api.entwicklungAnmelden();
      router.push(ziel);
      router.refresh();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  async function codeAbsenden(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setLaedt(true);
    try {
      await api.zweiterFaktor(vorgang, code);
      router.push(ziel);
      router.refresh();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
      setCode("");
      codeFeld.current?.focus();
    } finally {
      setLaedt(false);
    }
  }

  if (schritt === "code") {
    return (
      <Karte
        titel="Bestätigungscode eingeben"
        beschreibung="Öffne deine Authenticator-App und gib den sechsstelligen Code ein. Alternativ funktioniert auch einer deiner Wiederherstellungscodes."
      >
        <form onSubmit={codeAbsenden} className="flex flex-col gap-4" noValidate>
          {fehler && <Meldung>{fehler}</Meldung>}
          <Feld
            ref={codeFeld}
            label="Code"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            // inputMode statt type="number": type="number" erzeugt Pfeiltasten
            // und schluckt fuehrende Nullen — beides ist hier falsch.
            inputMode="text"
            autoComplete="one-time-code"
            autoFocus
            required
            maxLength={20}
            hinweis="Sechs Ziffern aus der App oder ein Wiederherstellungscode im Format ABCD-EFGH."
            className="zahlen text-lg tracking-widest"
          />
          <Knopf type="submit" laedt={laedt}>
            Anmelden
          </Knopf>
          <button
            type="button"
            onClick={() => {
              setSchritt("passwort");
              setCode("");
              setFehler("");
            }}
            className="text-sm text-stone-600 underline underline-offset-4 hover:text-stone-900 dark:text-stone-400 dark:hover:text-stone-100"
          >
            Zurück zur Anmeldung
          </button>
        </form>
      </Karte>
    );
  }

  if (istDemo) {
    return (
      <Karte
        titel="FibuKlar ausprobieren"
        beschreibung="Buchhaltung für Freelancer und Kleinunternehmer: Buchen, Belege zuordnen, EÜR, BWA und Umsatzsteuer, an einem erfundenen Medienbüro mit zwei Geschäftsjahren."
      >
        <div className="flex flex-col gap-4">
          {fehler && <Meldung>{fehler}</Meldung>}
          <p className="text-sm text-stone-700 dark:text-stone-300">
            Du brauchst kein Konto und keine Anmeldung. Die Daten sind frei
            erfunden. Du kannst buchen und stornieren; nachts wird alles
            zurückgesetzt. Datei-Uploads und die Agent-Schnittstelle sind in
            der Demo abgeschaltet.
          </p>
          <Knopf type="button" laedt={laedt} onClick={direktAnmelden}>
            Demo öffnen
          </Knopf>
        </div>
      </Karte>
    );
  }

  return (
    <Karte titel="Anmelden" beschreibung="Buchhaltung für Freelancer und Kleinunternehmer.">
      <form onSubmit={passwortAbsenden} className="flex flex-col gap-4" noValidate>
        {abgelaufen && !fehler && (
          <Meldung art="hinweis">
            Du bist nicht angemeldet — vielleicht ist die Sitzung abgelaufen.
            Nach der Anmeldung geht es auf der Seite weiter, auf der du warst.
          </Meldung>
        )}
        {fehler && <Meldung>{fehler}</Meldung>}
        <Feld
          label="E-Mail-Adresse"
          type="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          autoComplete="username"
          required
        />
        <Feld
          label="Passwort"
          type="password"
          value={passwort}
          onChange={(e) => setPasswort(e.target.value)}
          autoComplete="current-password"
          required
        />
        <Knopf type="submit" laedt={laedt}>
          Weiter
        </Knopf>
        {/* Nur in der Entwicklung, und nur wenn ENTWICKLUNG_DIREKTANMELDUNG
            auf ein Konto zeigt. In Produktion gibt es den Pfad nicht, der
            Abruf oben endet mit 404, und dieser Block erscheint nie.
            Bewusst unter dem regulaeren Knopf und ohne Farbe: Es ist eine
            Hintertuer fuer den Bauplatz, keine zweite Anmeldeart. */}
        {direktAls ? (
          <div className="rounded-md border border-dashed border-amber-400 bg-amber-50 p-3 dark:border-amber-700 dark:bg-amber-950/30">
            <p className="text-xs text-amber-800 dark:text-amber-300">
              Entwicklungsmodus: Anmeldung ohne Passwort und ohne zweiten Faktor.
              In Produktion gibt es diesen Weg nicht.
            </p>
            <button
              type="button"
              onClick={direktAnmelden}
              disabled={laedt}
              className="mt-2 rounded-md border border-amber-400 px-3 py-1 text-sm font-medium text-amber-900 disabled:opacity-40 hover:bg-amber-100 dark:border-amber-700 dark:text-amber-200 dark:hover:bg-amber-900/40"
            >
              Direkt anmelden als {direktAls}
            </button>
          </div>
        ) : null}
        <p className="text-sm text-stone-600 dark:text-stone-400">
          Noch kein Zugang?{" "}
          <Link
            href="/registrieren"
            className="underline underline-offset-4 hover:text-stone-900 dark:hover:text-stone-100"
          >
            Konto anlegen
          </Link>
        </p>
      </form>
    </Karte>
  );
}

"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ApiFehler, api } from "@/lib/api";
import { Feld, Karte, Knopf, Meldung } from "@/components/formular";

/**
 * Mandant anlegen.
 *
 * Legt zugleich Wirtschaftsjahr, Nummernkreis und Umsatzsteuerstatus an. Ein
 * halb eingerichteter Mandant waere ein Zustand, in dem nichts buchbar ist,
 * ohne dass der Nutzer den Grund sieht.
 */
export default function MandantSeite() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [rechtsform, setRechtsform] = useState("");
  const [jahr, setJahr] = useState(String(new Date().getFullYear()));
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(false);

  async function absenden(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setLaedt(true);
    try {
      await api.mandantAnlegen(name, rechtsform || null, Number(jahr));
      router.push("/buchen");
      router.refresh();
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  return (
    <Karte
      titel="Mandant anlegen"
      beschreibung="Der Mandant ist der Betrieb, für den gebucht wird. Wirtschaftsjahr und Belegnummernkreis werden gleich mit angelegt."
    >
      <form onSubmit={absenden} className="flex flex-col gap-4" noValidate>
        {fehler && <Meldung>{fehler}</Meldung>}
        <Feld
          label="Name des Betriebs"
          value={name}
          onChange={(e) => setName(e.target.value)}
          required
          maxLength={200}
          hinweis="Zum Beispiel: Max Muster, Beratung"
        />
        <Feld
          label="Rechtsform (optional)"
          value={rechtsform}
          onChange={(e) => setRechtsform(e.target.value)}
          maxLength={100}
          hinweis="Einzelunternehmen, Freiberufler, GbR …"
        />
        <Feld
          label="Wirtschaftsjahr"
          value={jahr}
          onChange={(e) => setJahr(e.target.value)}
          inputMode="numeric"
          required
          maxLength={4}
          className="zahlen"
          hinweis="Das Jahr, für das gebucht wird. Weitere Jahre kommen später dazu."
        />
        <Knopf type="submit" laedt={laedt}>
          Anlegen und loslegen
        </Knopf>
        <p className="text-xs text-stone-600 dark:text-stone-400">
          Gewinnermittlung als Einnahmen-Überschuss-Rechnung, Kontenrahmen SKR03.
          Beides ist derzeit fest eingestellt.
        </p>
      </form>
    </Karte>
  );
}

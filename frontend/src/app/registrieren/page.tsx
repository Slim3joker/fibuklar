"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import QRCode from "qrcode";

import { ApiFehler, api } from "@/lib/api";
import { Feld, Karte, Knopf, Meldung } from "@/components/formular";

type Phase = "konto" | "qr" | "codes";

/**
 * Registrierung mit anschliessender Einrichtung des zweiten Faktors.
 *
 * Der zweite Faktor ist Pflicht, nicht Angebot: Ohne ihn entsteht serverseitig
 * gar keine Sitzung. Deshalb fuehrt diese Seite direkt hindurch, statt den
 * Nutzer spaeter damit zu ueberraschen.
 */
export default function RegistrierenSeite() {
  const router = useRouter();
  const [phase, setPhase] = useState<Phase>("konto");

  const [email, setEmail] = useState("");
  const [passwort, setPasswort] = useState("");
  const [token, setToken] = useState("");
  const [geheimnis, setGeheimnis] = useState("");
  const [qrBild, setQrBild] = useState("");
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [fehler, setFehler] = useState("");
  const [laedt, setLaedt] = useState(false);
  const codeFeld = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (phase === "qr") codeFeld.current?.focus();
  }, [phase]);

  async function kontoAnlegen(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    if (passwort.length < 12) {
      setFehler("Das Passwort muss mindestens 12 Zeichen haben.");
      return;
    }
    setLaedt(true);
    try {
      const reg = await api.registrieren(email, passwort);
      setToken(reg.einrichtungstoken);
      const ein = await api.zweitenFaktorEinrichten(reg.einrichtungstoken);
      setGeheimnis(ein.geheimnis);

      // Der QR-Code wird HIER im Browser gezeichnet, nicht von einem Dienst
      // geholt. Ein externer QR-Generator bekaeme das TOTP-Geheimnis in der
      // URL uebermittelt — der zweite Faktor waere damit wertlos, noch bevor
      // er das erste Mal benutzt wird.
      setQrBild(
        await QRCode.toDataURL(ein.qr_url, {
          width: 220,
          margin: 1,
          errorCorrectionLevel: "M",
        }),
      );
      setPhase("qr");
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
    } finally {
      setLaedt(false);
    }
  }

  async function faktorBestaetigen(e: React.FormEvent) {
    e.preventDefault();
    setFehler("");
    setLaedt(true);
    try {
      const antwort = await api.zweitenFaktorBestaetigen(token, code);
      setCodes(antwort.wiederherstellungscodes);
      setPhase("codes");
    } catch (f) {
      setFehler(f instanceof ApiFehler ? f.message : "Unerwarteter Fehler.");
      setCode("");
      codeFeld.current?.focus();
    } finally {
      setLaedt(false);
    }
  }

  /* ----------------------------------------------------------------- */
  if (phase === "codes") {
    return (
      <Karte
        titel="Wiederherstellungscodes sichern"
        beschreibung="Diese Codes werden genau einmal angezeigt. Danach sind sie auch für uns nicht mehr lesbar."
      >
        <div className="flex flex-col gap-4">
          <Meldung art="erfolg">
            Der zweite Faktor ist aktiv. Du bist bereits angemeldet.
          </Meldung>
          <p className="text-sm text-stone-700 dark:text-stone-300">
            Geht das Gerät mit der Authenticator-App verloren, sind diese Codes der
            einzige Weg zurück in deine Buchhaltung. Druck sie aus oder leg sie in
            deinen Passwortspeicher — nicht in dieselbe App, die den zweiten Faktor
            erzeugt.
          </p>
          <ul className="zahlen grid grid-cols-2 gap-2 rounded-md border border-stone-200 bg-stone-50 p-4 text-sm dark:border-stone-700 dark:bg-stone-950">
            {codes.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
          <Knopf
            type="button"
            onClick={() => {
              router.push("/");
              router.refresh();
            }}
          >
            Ich habe die Codes gesichert
          </Knopf>
        </div>
      </Karte>
    );
  }

  /* ----------------------------------------------------------------- */
  if (phase === "qr") {
    return (
      <Karte
        titel="Zweiten Faktor einrichten"
        beschreibung="Scanne den Code mit einer Authenticator-App, etwa Aegis, 2FAS oder Google Authenticator."
      >
        <form onSubmit={faktorBestaetigen} className="flex flex-col gap-4" noValidate>
          {fehler && <Meldung>{fehler}</Meldung>}

          {qrBild && (
            <div className="flex justify-center rounded-md border border-stone-200 bg-white p-4 dark:border-stone-700">
              {/* Kein next/image: Das ist eine im Browser erzeugte Data-URL,
                  die weder optimiert noch zwischengespeichert werden soll. */}
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={qrBild}
                alt="QR-Code zur Einrichtung der Authenticator-App"
                width={220}
                height={220}
              />
            </div>
          )}

          <details className="text-sm text-stone-600 dark:text-stone-400">
            <summary className="cursor-pointer">Kein Scanner zur Hand?</summary>
            <p className="mt-2">Dann gib diesen Schlüssel manuell in der App ein:</p>
            <code className="zahlen mt-1 block break-all rounded bg-stone-100 p-2 text-xs dark:bg-stone-950">
              {geheimnis}
            </code>
          </details>

          <Feld
            ref={codeFeld}
            label="Code aus der App"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            inputMode="numeric"
            autoComplete="one-time-code"
            required
            maxLength={10}
            hinweis="Sechs Ziffern. Der Code wechselt alle 30 Sekunden."
            className="zahlen text-lg tracking-widest"
          />
          <Knopf type="submit" laedt={laedt}>
            Einrichtung abschließen
          </Knopf>
        </form>
      </Karte>
    );
  }

  /* ----------------------------------------------------------------- */
  return (
    <Karte
      titel="Konto anlegen"
      beschreibung="Im nächsten Schritt richtest du den zweiten Faktor ein. Ohne ihn ist keine Anmeldung möglich — deine Buchhaltung ist zu wertvoll für ein einzelnes Passwort."
    >
      <form onSubmit={kontoAnlegen} className="flex flex-col gap-4" noValidate>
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
          autoComplete="new-password"
          required
          minLength={12}
          hinweis="Mindestens 12 Zeichen. Länge zählt mehr als Sonderzeichen — eine Folge aus vier Wörtern ist sicherer und leichter zu merken."
        />
        <Knopf type="submit" laedt={laedt}>
          Weiter zur Einrichtung
        </Knopf>
        <p className="text-sm text-stone-600 dark:text-stone-400">
          Schon registriert?{" "}
          <Link
            href="/anmelden"
            className="underline underline-offset-4 hover:text-stone-900 dark:hover:text-stone-100"
          >
            Anmelden
          </Link>
        </p>
      </form>
    </Karte>
  );
}

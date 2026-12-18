/**
 * Zugriff auf die FibuKlar-API.
 *
 * Alle Aufrufe laufen ueber denselben Ursprung (siehe rewrites in
 * next.config.ts), damit das Sitzungscookie mit SameSite=strict mitgeschickt
 * wird. Das Cookie selbst ist HttpOnly — dieser Code kann es weder lesen noch
 * setzen, und genau das ist beabsichtigt: Ein eingeschleustes Skript koennte
 * die Sitzung sonst auslesen.
 */

const CSRF_COOKIE = "fibuklar_csrf";

/**
 * Macht aus einem Feldpfad der API etwas, das man vorlesen kann.
 *
 * Der Server bildet den Pfad in `main.py` (Behandler `eingabefehler`) als
 * `loc[1:]`, mit Punkten verbunden — also `betrag` oder `zeilen.0.konto_nr`.
 *
 * Der Feldname selbst bleibt hier UNVERÄNDERT stehen. Ihn in „Kontonummer" zu
 * übersetzen hieße, eine Zuordnungstabelle zu pflegen, die still falsch wird,
 * sobald jemand ein Feld umbenennt — und ein falscher deutscher Name ist
 * schlechter als ein richtiger technischer. Das ist dieselbe Regel wie
 * überall in diesem Projekt: lieber unübersetzt als geraten.
 *
 * Umgerechnet wird allein der Zeilenindex: `zeilen.0.` wird zu `Zeile 1 · `.
 * Das ist keine Deutung, sondern dieselbe Umrechnung, die die Masken ohnehin
 * anzeigen — im Körper 0-basiert, auf dem Bildschirm ab 1.
 */
function feldpfad(pfad: string): string {
  const zeile = /^zeilen\.(\d+)\.(.+)$/.exec(pfad);
  if (zeile) return `Zeile ${Number(zeile[1]) + 1} · ${zeile[2]}`;
  return pfad;
}

/**
 * Ein Fehler, den die API bewusst so und nicht anders gemeldet hat.
 *
 * ZWEI TEXTE, UND DAS IST ABSICHT
 *
 * `meldung` ist der Satz, den der Server geschickt hat. `message` — das, was
 * `Error` nach außen trägt und was jede Seite anzeigt — ist derselbe Satz
 * **plus** der Liste der beanstandeten Felder.
 *
 * Warum das im Konstruktor zusammengesetzt wird und nicht in den Seiten:
 *
 * Der Server trennt in `main.py` bewusst zwei Dinge. Die eingegebenen WERTE
 * gehen nicht zurück — bei einem Anmeldeversuch wäre das unter Umständen das
 * Passwort, das dann in Proxy-Protokollen landet. Die FELDNAMEN dagegen sind
 * unbedenklich, und er schickt sie in `felder` getrennt mit, genau damit die
 * Angabe nicht verloren geht.
 *
 * Verloren ging sie trotzdem: `felder` war deklariert, wurde befüllt — und in
 * keiner einzigen der 16 Seiten gelesen. Bei jedem 422 stand auf dem
 * Bildschirm „Eingabe unvollständig oder ungültig." und sonst nichts. In einer
 * Maske mit einem Dutzend Feldern ist das die Aufforderung, alles noch einmal
 * durchzusehen.
 *
 * Im Konstruktor und nicht in den Seiten, weil es 31 Fangstellen in 16 Dateien
 * sind und weil eine neue Seite es sonst wieder vergessen kann. Genau diese
 * Kette — Server liefert, Typ deklariert, Oberfläche verschweigt — ist der
 * Gegenstand dieses Suchlaufs; sie hier strukturell zu schließen ist mehr wert
 * als sechzehn Einzelkorrekturen.
 */
export class ApiFehler extends Error {
  /** Der Satz des Servers, ohne die Feldliste. */
  public readonly meldung: string;

  constructor(
    public readonly status: number,
    meldung: string,
    public readonly felder?: string[],
  ) {
    const benannt = (felder ?? []).filter((f) => f.trim().length > 0);
    super(
      benannt.length
        ? `${meldung} Betroffen: ${benannt.map(feldpfad).join(", ")}`
        : meldung,
    );
    this.meldung = meldung;
    this.name = "ApiFehler";
  }
}

function csrfAusCookie(): string | null {
  if (typeof document === "undefined") return null;
  const treffer = document.cookie
    .split("; ")
    .find((teil) => teil.startsWith(`${CSRF_COOKIE}=`));
  return treffer ? decodeURIComponent(treffer.split("=")[1]) : null;
}

/**
 * Holt bei Bedarf ein CSRF-Token. Der Server setzt es als lesbares Cookie;
 * wir schicken es zusaetzlich als Kopfzeile zurueck. Eine fremde Seite kann
 * das Cookie zwar mitsenden lassen, es aber nicht auslesen — und damit die
 * Kopfzeile nicht setzen.
 */
async function csrfToken(): Promise<string> {
  const vorhanden = csrfAusCookie();
  if (vorhanden) return vorhanden;
  const antwort = await fetch("/api/auth/csrf", { credentials: "same-origin" });
  if (!antwort.ok) throw new ApiFehler(antwort.status, "Verbindung zum Server fehlgeschlagen.");
  const daten = (await antwort.json()) as { csrf_token: string };
  return daten.csrf_token;
}

type Methode = "GET" | "POST" | "PUT" | "DELETE";

/**
 * Bei „Nicht angemeldet" zur Anmeldung — und danach zurück hierher.
 *
 * Vorher reagierte keine Seite außer der Startseite auf eine 401. Lief die
 * Sitzung ab oder fehlte der zweite Anmeldeschritt, blieb eine Maske wie
 * `/erfassen` einfach leer: keine Kategorien, keine Steuerschlüssel, in der
 * Belegvorschau ein rohes `{"detail":"Nicht angemeldet."}`. Man konnte alles
 * eintippen und scheiterte erst beim Speichern.
 *
 * Ausgenommen sind die Anmeldewege selbst (dort ist 401 eine Antwort, kein
 * Zustand) und die Seiten, auf denen man ohnehin gerade anmeldet — sonst
 * entstünde eine Schleife. Mehrere gleichzeitige 401 lösen nur EINE
 * Weiterleitung aus.
 */
let leiteWeiter = false;

function zurAnmeldung(pfad: string): void {
  if (typeof window === "undefined" || leiteWeiter) return;
  if (pfad.startsWith("/api/auth/") || pfad.startsWith("/api/entwicklung/")) return;
  const hier = window.location.pathname;
  // Die Startseite leitet selbst weiter (app/page.tsx) — ein zweiter Weg
  // dorthin würde nur mit dem ersten um die Adresse konkurrieren.
  if (hier === "/") return;
  if (hier.startsWith("/anmelden") || hier.startsWith("/registrieren")) return;
  leiteWeiter = true;
  const weiter = encodeURIComponent(hier + window.location.search);
  // Bewusst ein ganzer Seitenwechsel und kein Router-Sprung: Diese Funktion
  // läuft außerhalb jeder Komponente, und der Zustand der Seite ohne Sitzung
  // soll ohnehin nicht mitgenommen werden.
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign(`/anmelden?abgelaufen=1&weiter=${weiter}`);
}

/**
 * Wohin nach der Anmeldung. Nur Pfade dieser Anwendung — ein `weiter`, das
 * auf eine fremde Seite zeigt („//boese.example"), wäre eine offene
 * Weiterleitung direkt hinter der Passworteingabe.
 */
export function zielNachAnmeldung(weiter: string | null): string {
  if (!weiter || !weiter.startsWith("/")) return "/";
  if (weiter.startsWith("//") || weiter.startsWith("/\\")) return "/";
  if (weiter.startsWith("/anmelden") || weiter.startsWith("/registrieren")) return "/";
  return weiter;
}

async function anfrage<T>(pfad: string, methode: Methode, koerper?: unknown): Promise<T> {
  const kopf: Record<string, string> = { "Content-Type": "application/json" };
  if (methode !== "GET") {
    kopf["X-CSRF-Token"] = await csrfToken();
  }

  let antwort: Response;
  try {
    antwort = await fetch(pfad, {
      method: methode,
      headers: kopf,
      credentials: "same-origin",
      body: koerper === undefined ? undefined : JSON.stringify(koerper),
    });
  } catch {
    // Netzwerkfehler klar von Fachfehlern trennen — sonst raetselt der Nutzer,
    // ob seine Eingabe falsch war oder der Server nicht laeuft.
    throw new ApiFehler(0, "Der Server ist nicht erreichbar. Laeuft das Backend?");
  }

  if (antwort.status === 204) return undefined as T;

  let daten: unknown = null;
  try {
    daten = await antwort.json();
  } catch {
    daten = null;
  }

  if (antwort.status === 401) zurAnmeldung(pfad);

  if (!antwort.ok) {
    const d = daten as { detail?: string; felder?: string[] } | null;
    throw new ApiFehler(
      antwort.status,
      d?.detail ?? "Der Vorgang ist fehlgeschlagen.",
      d?.felder,
    );
  }
  return daten as T;
}

/* ------------------------------------------------------------------ */
/* Antworttypen der API                                                */
/* ------------------------------------------------------------------ */
export type RegistrierungAntwort = {
  einrichtungstoken: string;
  hinweis: string;
};

export type EinrichtungAntwort = {
  geheimnis: string;
  qr_url: string;
};

export type BestaetigungAntwort = {
  wiederherstellungscodes: string[];
  angemeldet: boolean;
  hinweis: string;
};

export type AnmeldungAntwort = {
  vorgang: string;
  zweiter_faktor_noetig: boolean;
};

export type Ich = {
  email: string;
  mandant_id: string | null;
  zweiter_faktor_aktiv: boolean;
};

/* ------------------------------------------------------------------ */
/* Endpunkte                                                           */
/* ------------------------------------------------------------------ */
/** Ein amtlicher Kurs: Einheiten der Fremdwährung für einen Euro. */
export type AmtlicherKurs = {
  kurs: string;
  fundstelle: string;
  /** Euro-Betrag, auf Cent gerundet; null, wenn ohne Betrag gefragt wurde. */
  euro: string | null;
};

export type Umrechnung = {
  waehrung: string;
  tag: string;
  betrag: string | null;
  /** EZB-Referenzkurs; `tag` ist der Tag des Kurses (am Wochenende der letzte davor). */
  ezb: (AmtlicherKurs & { tag: string }) | null;
  ezb_meldung: string | null;
  /** Umsatzsteuer-Umrechnungskurs des BMF für den Monat (§ 16 Abs. 6 UStG). */
  bmf: (AmtlicherKurs & { monat: string }) | null;
  bmf_meldung: string | null;
};

export type Konto = {
  nummer: string;
  bezeichnung: string;
  art: string;
  /** Kontenklasse, die erste Ziffer der Nummer (SKR03). */
  klasse: string;
  verifiziert: boolean;
  /** Kasse oder Bank. Ein solches Konto trägt nie Steuer. */
  geldkonto: boolean;
};

export type SteuerschluesselEintrag = {
  schluessel: string;
  bezeichnung: string;
  art: string;
  steuersatz: string | null;
  verifiziert: boolean;
};

export type VorschauPosition = {
  position_nr: number;
  konto_nr: string;
  konto_bezeichnung: string;
  soll_haben: "S" | "H";
  betrag: string;
  steuersatz: string | null;
};

/**
 * Eine Kategorie in Alltagssprache: „Bürobedarf" statt 4930.
 *
 * Zwei Vorbehalte, die nicht dasselbe sind — beide gehören sichtbar gemacht:
 * `verifiziert` betrifft die Zuordnung Kategorie → Konto (eine Entscheidung),
 * `konto_verifiziert` die Bezeichnung des Kontos im SKR03-Seed (maschinell
 * ausgelesen), `eur_verifiziert` die Zeilennummer des Formulars.
 */
export type Kategorie = {
  schluessel: string;
  bezeichnung: string;
  erlaeuterung: string | null;
  konto_nr: string;
  konto_bezeichnung: string | null;
  verifiziert: boolean;
  konto_verifiziert: boolean;
  quelle: string | null;
  /** Nur bei Erlösen gesetzt — dort trägt das Konto den Satz im eigenen Namen. */
  steuerschluessel_vorschlag: string | null;
  eur_zeile: string | null;
  eur_bezeichnung: string | null;
  eur_verifiziert: boolean | null;
};

/**
 * Umsatzsteuer-Status des Mandanten. Historisiert: `verlauf` enthält auch die
 * abgelaufenen Sätze — ein alter Zeitraum wird nach dem Status ausgewertet,
 * der damals galt.
 */
/**
 * Was in einer hochgeladenen Kontoauszug-Datei steht — vor dem Import.
 *
 * `zuordnung` ist ein **Vorschlag** aus den Spaltenüberschriften, kein
 * hinterlegtes Bankformat. Sie entscheidet, ob ein Betrag als Einnahme oder
 * als Ausgabe gilt, und wird deshalb bestätigt statt geraten.
 */
export type BankAnalyse = {
  kodierung: string;
  trennzeichen: string;
  spalten: string[];
  zuordnung: Record<string, string | null>;
  zeilen_gesamt: number;
  beispiele: {
    buchungstag: string;
    betrag: string;
    waehrung: string;
    verwendungszweck: string | null;
    gegenpartei: string | null;
  }[];
  fehler: string[];
  pflichtfelder: string[];
  hinweis: string;
};

/** Gelernte Zuordnung „Gegenpartei → Kategorie“. Nur ein Vorschlag. */
export type BankRegel = {
  id: string;
  muster: string;
  richtung: "AUSGABE" | "EINNAHME";
  aktion: "KATEGORIE" | "ABLEGEN";
  kategorie_schluessel: string | null;
  kategorie_bezeichnung?: string | null;
  steuerschluessel: string | null;
  grund: string | null;
};

export type BankUmsatz = {
  id: string;
  buchungstag: string;
  betrag: string;
  richtung: "AUSGABE" | "EINNAHME";
  waehrung: string;
  verwendungszweck: string | null;
  gegenpartei: string | null;
  sachkonto_nr: string;
  sachkonto_bezeichnung: string | null;
  vorschlag: {
    richtung: "AUSGABE" | "EINNAHME";
    betrag: string;
    datum: string;
    buchungstext: string;
    zahlungsweg_konto: string;
  };
  /** Passende Regel, falls es eine gibt. Gebucht wird trotzdem erst nach Bestätigung. */
  regel: BankRegel | null;
  /** Anfang für das Muster einer neuen Regel, änderbar. */
  muster_vorschlag: string;
};

export type BankUebersicht = {
  regeln: BankRegel[];
  offene: BankUmsatz[];
  stand: { offen: number; gebucht: number; ignoriert: number };
  importe: {
    id: string;
    dateiname: string;
    sachkonto_nr: string;
    gelesen: number;
    neu: number;
    dubletten: number;
    fehler: number;
    importiert_am: string;
    spaltenzuordnung: Record<string, string | null>;
  }[];
};

export type UStStatusEintrag = {
  kleinunternehmer: boolean;
  ust_verfahren: "SOLL" | "IST";
  gueltig_ab: string;
  gueltig_bis: string | null;
  grund: string | null;
};

export type UStStatus = {
  aktuell: UStStatusEintrag | null;
  verlauf: UStStatusEintrag[];
};

/**
 * Stammdaten des Mandanten (S0.6). Steuernummer und USt-IdNr sind optional und
 * werden serverseitig verschlüsselt abgelegt — hier kommen sie im Klartext an
 * die Oberfläche, damit der Inhaber sie sieht und ändern kann.
 */
export type MandantStammdaten = {
  name: string;
  rechtsform: string | null;
  steuernummer: string | null;
  ust_id: string | null;
};

export type Kategorien = {
  veranlagungszeitraum: number;
  /** Aus welchem Formularjahrgang die Zeilenangaben stammen. Weicht er vom
   *  Buchungsjahr ab, steht der Grund in `hinweise`. */
  formularjahrgang: number | null;
  besteuerungsart: "KLEINUNTERNEHMER" | "REGELBESTEUERUNG";
  hinweise: string[];
  ausgaben: Kategorie[];
  einnahmen: Kategorie[];
  zahlungswege: Kategorie[];
  geladen: boolean;
};

export type Hint = {
  kurz: string;
  lang: string | null;
  paragraph: string | null;
  verifiziert: boolean;
};

/** Eine Zeile so, wie sie erfasst wurde — mit ihrer eigenen Erklärung. */
export type VorschauZeile = {
  konto_nr: string;
  konto_bezeichnung: string;
  soll_haben: "S" | "H";
  betrag: string;
  steuerschluessel: string | null;
  steuerschluessel_bezeichnung: string | null;
  hint: Hint;
};

export type Vorschau = {
  positionen: VorschauPosition[];
  /** Die Eingabezeilen. Eine Zeile kann zwei Positionen erzeugen (netto + Steuer). */
  zeilen: VorschauZeile[];
  summe_soll: string;
  summe_haben: string;
  /** Soll minus Haben. Solange das nicht 0,00 ist, wird nicht gebucht. */
  differenz: string;
  ausgeglichen: boolean;
  soll_bezeichnung: string | null;
  haben_bezeichnung: string | null;
  steuerschluessel_bezeichnung: string | null;
  hint: Hint;
  warnungen: string[];
};

/** Eine Buchungszeile auf dem Weg zum Server. `betrag` ist brutto. */
export type BuchungsZeile = {
  konto: string;
  soll_haben: "S" | "H";
  betrag: string;
  steuerschluessel?: string | null;
  /**
   * Der Satz vom Beleg statt eines Schlüssels, z. B. "19.00". Ob das
   * Vorsteuer oder Umsatzsteuer ist, erkennt der Server am Konto. Nie
   * zusammen mit `steuerschluessel`.
   */
  steuersatz?: string | null;
};

type Kopf = {
  datum: string;
  belegdatum?: string | null;
  leistungsdatum?: string | null;
};

/**
 * Zwei Eingabeformen, absichtlich beide: die allgemeine mit n Zeilen und die
 * Kurzform für den einfachen Buchungssatz. Genau eine davon, nie beide —
 * die Schnittstelle weist alles andere ab.
 */
export type ZeilenForm = Kopf & { zeilen: BuchungsZeile[] };
export type KurzForm = Kopf & {
  soll_konto: string;
  haben_konto: string;
  betrag: string;
  steuerschluessel: string;
};

/**
 * Eine Position, wie das JOURNAL sie liefert — nicht wie die Vorschau sie
 * liefert.
 *
 * Die beiden sehen sich ähnlich und sind es nicht:
 *
 *   Vorschau  …, steuersatz        (der Satz, den die Buchung anwenden wird)
 *   Journal   …, steuerschluessel  (der Schlüssel, mit dem gebucht WURDE)
 *
 * `JournalEintrag.positionen` war als `VorschauPosition[]` deklariert. Damit
 * versprach der Typ ein Feld `steuersatz`, das die Antwort nicht enthält —
 * ein Zugriff darauf hätte `undefined` geliefert, während TypeScript
 * `string | null` zusicherte, also ohne Warnung. Und `steuerschluessel`, das
 * tatsächlich mitkommt, hätte der Compiler zurückgewiesen.
 *
 * Heute liest die Journalseite keins von beiden. Der Typ ist trotzdem falsch,
 * und der Fehler wartet auf den Nächsten, der die Spalte anzeigen will.
 *
 * Beide Formen stehen in `services/buchen.py`: `vorschau()` baut die eine,
 * `journal()` die andere.
 */
export type JournalPosition = {
  position_nr: number;
  konto_nr: string;
  konto_bezeichnung: string;
  soll_haben: "S" | "H";
  betrag: string;
  /** Der gebuchte Schlüssel, z. B. „9". `null` bei Positionen ohne Steuer. */
  steuerschluessel: string | null;
};

export type JournalEintrag = {
  id: string;
  beleg_nr: number;
  buchungsdatum: string;
  buchungstext: string;
  storniert: boolean;
  ist_stornobuchung: boolean;
  beleg_id: string | null;
  positionen: JournalPosition[];
};

/** Was zum Jahresende mit einem Konto geschieht (KONTEN-02), aus der
 *  Tabelle `konto_abschlussweg`. null, wenn kein Bereich passt. */
export type Abschlussweg = {
  weg: "AUSGLEICHEN" | "UEBERTRAG" | "UMSATZSTEUER" | "ERFOLG" | "VORTRAG" | "STATISTIK";
  ziel_konto: string | null;
  ziel_bezeichnung: string | null;
  erlaeuterung: string;
  fundstelle: string;
  verifiziert: boolean;
};

export type SaldoZeile = {
  konto_nr: string;
  bezeichnung: string;
  art: string;
  soll: string;
  haben: string;
  saldo: string;
  anzahl: number;
  abschluss: Abschlussweg | null;
  /** Verrechnungskonto, das zum Jahresende auf null stehen müsste. */
  nicht_ausgeglichen: boolean;
};

export type Saldenliste = {
  jahr: number | null;
  zeilen: SaldoZeile[];
  nicht_ausgeglichen: string[];
  // Die Kontrollsummen kommen fertig aus dem Backend. Im Browser gerechnet
  // waeren sie Gleitkomma — und ausgerechnet die Zahl, die zeigen soll, dass
  // nichts verrutscht ist, waere die unzuverlaessigste auf der Seite.
  summe_soll: string;
  summe_haben: string;
  differenz: string;
};

export type Bewegung = {
  beleg_nr: number;
  datum: string;
  text: string;
  soll_haben: "S" | "H";
  betrag: string;
  storniert: boolean;
  ist_stornobuchung: boolean;
  buchung_id: string;
};

export type Kontenblatt = {
  konto_nr: string;
  bezeichnung: string;
  art: string;
  verifiziert: boolean;
  abschluss: Abschlussweg | null;
  nicht_ausgeglichen: boolean;
  summe_soll: string;
  summe_haben: string;
  saldo: string;
  saldo_seite: "S" | "H";
  bewegungen: Bewegung[];
};

export type UStVA = {
  zeitraum: { von: string; bis: string; bezeichnung: string };
  kleinunternehmer: boolean;
  /** Wonach gerechnet wurde. null heisst: fuer den Zeitraum ist kein
   *  Umsatzsteuer-Status hinterlegt. */
  ust_verfahren: "SOLL" | "IST" | null;
  zeilen: {
    kennziffer: string;
    bezeichnung: string;
    betrag: string;
    /** BEMESSUNG, STEUER oder VORSTEUER. Die dritte Art gibt es seit § 13b:
     *  Ein solcher Beleg füllt drei Kennziffern — Bemessungsgrundlage, die
     *  geschuldete Steuer und die Vorsteuer aus derselben Leistung. */
    art: string;
    verifiziert: boolean;
  }[];
  nicht_zugeordnet: {
    steuerschluessel: string;
    bezeichnung?: string;
    grund: string;
    /** Ob der Betrag in der Zahllast oben enthalten ist. Es gibt zwei Fälle,
     *  und sie unterscheiden sich genau darin — die Seite darf sie nicht
     *  über einen Kamm scheren. */
    in_zahllast: boolean;
    bemessung: string;
    steuer: string;
  }[];
  /** Nur bei Ist-Besteuerung gefüllt: Umsatzbuchungen, die über kein Bank-
   *  oder Kassenkonto laufen. Wann dort gezahlt wurde, weiß FibuKlar nicht;
   *  sie stehen am Buchungsdatum und sind in der Summe enthalten. */
  ohne_zahlung: {
    buchung_id: string;
    beleg_nr: number;
    buchungsdatum: string;
    buchungstext: string;
  }[];
  summen: {
    umsatzsteuer: string;
    vorsteuer: string;
    zahllast: string;
    /** Die Kennziffer, in die die Zahllast im Vordruck gehört. */
    zahllast_kennziffer: string;
    zahllast_kennziffer_verifiziert: boolean;
    erstattung: boolean;
  };
  hinweise: string[];
  abgabe: string;
};

export type AnlageEUR = {
  veranlagungszeitraum: number;
  /** KLEINUNTERNEHMER (§ 19 UStG) oder REGELBESTEUERUNG — entscheidet,
   *  ob die Erlöse in Zeile 12 oder in die Zeilen 15 bis 18 gehören. */
  besteuerungsart: "KLEINUNTERNEHMER" | "REGELBESTEUERUNG";
  zeilen: {
    zeile: string;
    bezeichnung: string;
    block: "BETRIEBSEINNAHMEN" | "BETRIEBSAUSGABEN" | "ERGEBNIS";
    betrag: string;
    erlaeuterung: string | null;
    fundstelle: string;
    verifiziert: boolean;
    ist_summe: boolean;
    /** Spalte „nicht abziehbar" (Zeilen 62–67); null, wo die Zeile keine hat. Nicht in der Summe. */
    nicht_abziehbar: string | null;
  }[];
  gewinn: string;
  nicht_zugeordnet: {
    konto_nr: string;
    bezeichnung: string;
    art: string;
    betrag: string;
  }[];
  kontrolle: {
    ergebnis_alle_erfolgskonten: string;
    wirkung_umsatzsteuerzeilen: string;
    nicht_abziehbar: string;
    /** Wirkung auf den Gewinn: Erträge minus Aufwendungen. */
    nicht_zugeordnet: string;
    erwarteter_gewinn: string;
    ausgewiesener_gewinn: string;
    differenz: string;
    stimmt: boolean;
  };
  hinweise: string[];
  /** Zeilennummern und Bezeichnungen gegen den amtlichen Vordruck geprüft. */
  verifiziert: boolean;
  /** Konten → Zeilen gegen DATEV geprüft (der Vordruck nennt keine Konten). */
  zuordnung_verifiziert: boolean;
};

/** Die drei Einkunftsarten, deren Einkunft der Gewinn ist (§ 2 Abs. 2 Satz 1 Nr. 1 EStG). */
export type Gewinneinkunftsart = "GEWERBE" | "SELBSTAENDIG" | "LAND_FORST";

/** Grundtarif oder Splitting-Verfahren (Zusammenveranlagung, § 32a Abs. 5 EStG). */
export type Veranlagung = "EINZEL" | "ZUSAMMEN";

/** Vom Gewinn zum zu versteuernden Einkommen — § 2 EStG, Schema R 2 Abs. 1 EStR. */
/** Arbeitslohn einer Person, wie getippt („9.000,00"). */
export type ArbeitslohnEingabe = {
  einnahmen: string;
  werbungskosten: string;
  gewerkschaft: string;
};

export type Einkommensteuer = {
  veranlagungszeitraum: number;
  gewinn_einkunftsart: Gewinneinkunftsart;
  veranlagung: Veranlagung;
  /** Überschuss der Anlage EÜR — die einzige Zahl aus der Buchhaltung. */
  gewinn: string;
  zeilen: {
    /** Schemazeile 2–17; bei Einkunftsarten die Nummer aus § 2 Abs. 1 EStG. */
    nr: number;
    art: "EINKUNFTSART" | "ABZUG" | "HINZURECHNUNG" | "SUMME" | "ENTFAELLT";
    vorzeichen: "" | "+" | "–" | "=";
    schluessel: string;
    bezeichnung: string;
    fundstelle: string;
    block: "EINKUENFTE" | "GESAMTBETRAG" | "EINKOMMEN" | "ZVE";
    erlaeuterung: string;
    betrag: string;
    /** Nimmt die Zeile einen Betrag an? */
    eingabe: boolean;
    aus_buchhaltung: boolean;
    /** Aus Arbeitslohn und Werbungskosten gerechnet (§ 9a EStG). */
    gerechnet: boolean;
  }[];
  /** Je Person der Weg vom Arbeitslohn zu den Einkünften; null ohne Arbeitslohn. */
  arbeitslohn:
    | {
        einnahmen: string;
        werbungskosten: string;
        gewerkschaft: string;
        abzug: string;
        grundlage: "PAUSCHBETRAG" | "WERBUNGSKOSTEN" | "OHNE_PAUSCHBETRAG";
        einkuenfte: string;
        rechenweg: string[];
      }[]
    | null;
  /** Arbeitnehmer-Pauschbetrag des Jahres (§ 9a EStG); null, wenn nicht hinterlegt. */
  an_pauschbetrag: {
    betrag: number;
    gewerkschaft_daneben: boolean;
    rechtsgrundlage: string;
    fundstelle: string;
    verifiziert: boolean;
  } | null;
  summe_der_einkuenfte: string;
  gesamtbetrag_der_einkuenfte: string;
  einkommen: string;
  zu_versteuerndes_einkommen: string;
  hinweise: string[];
  quelle: string;
  /**
   * Tarifliche Einkommensteuer (§ 32a Abs. 1 EStG, bei Zusammenveranlagung
   * Abs. 5). null, wenn für das Jahr kein Tarif hinterlegt ist.
   */
  steuer: {
    /** Volle Euro. */
    betrag: string;
    zve_abgerundet: string;
    /** Tarifzone 1 bis 5. */
    zone: number;
    /** Nach dem Splitting-Verfahren gerechnet? */
    splitting: boolean;
    grundfreibetrag: string;
    /** Steuer im Verhältnis zum zvE in Prozent; null bei zvE ≤ 0. */
    durchschnittssatz: string | null;
    rechenweg: string[];
    rechtsgrundlage: string;
    fundstelle: string;
    /** Tarifwerte gegen den Gesetzestext geprüft? */
    verifiziert: boolean;
  } | null;
  /** Die private Belegsammlung des Jahres — neben der Aufstellung, nicht in ihr. */
  sammlung: EstSammlung[];
  posten: EstPosten[];
  /**
   * Solidaritätszuschlag auf diese Einkommensteuer (§§ 3, 4 SolzG). null,
   * wenn Tarif oder Zuschlagswerte für das Jahr fehlen.
   */
  solz: {
    /** Euro und Cent. */
    betrag: string;
    bemessungsgrundlage: string;
    freigrenze: string;
    rechenweg: string[];
    rechtsgrundlage: string;
    fundstelle: string;
    verifiziert: boolean;
  } | null;
};

/** Der Zustand der Hash-Kette — die billige Auskunft, ohne Nachrechnen. */
export type KettenZustand = {
  verkettet: number;
  ohne_kette: number;
  erste_beleg_nr: number | null;
  begonnen: boolean;
};

export type Dashboard = {
  stand: string;
  zeitraum: { jahr: number; monat: number };
  kennzahlen: {
    umsatz_monat?: string;
    umsatz_jahr?: string;
    ergebnis_monat?: string;
    ergebnis_jahr?: string;
    buchungen_jahr: number;
    bank: string;
    erechnungen_offen: number;
    anlagen_anzahl: number;
    anlagen_restbuchwert: string;
    bank_offen: number;
    ungeprueft: { steuerschluessel: number; bwa_bereiche: number; afa_grenzen: number };
  };
  /** Zwölf Monatswerte, aus derselben Kaskade wie die BWA. Leer, solange für
   *  das Jahr kein Wirtschaftsjahr angelegt ist. */
  verlauf: { monat: number; umsatz: string; ergebnis: string }[];
  /** Wie viel in jedem Bereich liegt — damit die Kacheln nicht auf zehn
   *  gleich aussehende leere Türen zeigen. */
  bereiche: {
    buchungen: number;
    bank_offen: number;
    bank_gebucht: number;
    erechnungen_offen: number;
    anlagen: number;
    konten_bebucht: number;
    belege: number;
    belege_offen: number;
  };
  zu_tun: {
    art: string;
    titel: string;
    text: string;
    ziel: string | null;
    dringlichkeit: "hoch" | "mittel" | "niedrig";
  }[];
  letzte_buchungen: {
    beleg_nr: number;
    datum: string;
    text: string;
    betrag: string;
    storniert: boolean;
  }[];
  hinweise: string[];
};

export type Methodenvorschlag = {
  methode: string;
  bezeichnung: string;
  erlaeuterung: string | null;
  rechtsgrundlage: string;
  verzeichnispflicht: boolean;
  aufwandskonto: string;
  anlagekonto: string | null;
  nutzungsdauer_noetig: boolean;
  alternativen: { methode: string; grund: string }[];
  hinweise: string[];
  verifiziert: boolean;
};

export type Nutzungsdauer = {
  stichwort: string;
  jahre: number;
  anlagekonto: string | null;
  aufwandskonto: string | null;
  fundstelle: string;
  verifiziert: boolean;
};

export type Anlagegut = {
  id: string;
  inventarnummer: number;
  bezeichnung: string;
  anschaffungsdatum: string;
  ak_netto: string;
  nutzungsdauer_jahre: number | null;
  methode: string;
  methode_bezeichnung: string;
  anlagekonto: string;
  abgang_datum: string | null;
  abgang_grund: AbgangGrund | null;
  kumulierte_afa: string;
  /** Beim Ausscheiden als Betriebsausgabe gebuchter Restbuchwert (Anlage EÜR Zeile 38). */
  abgang_restbuchwert?: string;
  restbuchwert: string;
  letztes_afa_jahr: number | null;
  verifiziert: boolean;
};

/** Die drei Fälle der Anleitung zur Anlage EÜR, Zeile 38. */
export type AbgangGrund = "VERKAUF" | "ENTNAHME" | "VERSCHROTTUNG";

export type AbgangErgebnis = {
  anlagegut_id: string;
  afa_abgangsjahr: string;
  restbuchwert: string;
  abgang_buchung_id: string | null;
  hinweise: string[];
};

export type AfAPlan = {
  anlagegut: Anlagegut & { rechtsgrundlage: string; aufwandskonto: string; notiz: string | null };
  plan: {
    jahr: number;
    monate: number;
    betrag: string;
    restbuchwert: string;
    gebucht: boolean;
    buchung_id: string | null;
  }[];
  kumulierte_afa: string;
  abgang_restbuchwert: string;
  restbuchwert: string;
  abweichung: number[];
  verifiziert: boolean;
  hinweise: string[];
};

export type OffeneAfA = {
  anlagegut_id: string;
  inventarnummer: number;
  bezeichnung: string;
  methode: string;
  monate: number;
  betrag: string;
  soll_konto: string;
  haben_konto: string;
  restbuchwert_danach: string;
};

export type BWAZeile = {
  schluessel: string;
  bezeichnung: string;
  ist_summe: boolean;
  art: string | null;
  periode: string;
  kumuliert: string;
  vormonat: string | null;
  vorjahr: string | null;
  quote: string | null;
  erlaeuterung: string | null;
  verifiziert: boolean;
};

export type EinblickStrom = { bezeichnung: string; betrag: string };

/** Einblick-Seite (EINBLICK-01): Summen wie die Anlage EÜR, alle Beträge als Strings. */
export type Einblick = {
  jahr: number;
  einnahmen: string;
  ausgaben: string;
  ergebnis: string;
  quellen: EinblickStrom[];
  kostenarten: EinblickStrom[];
  umsatzsteuer: { ein: string; aus: string };
  monate: { monat: number; einnahmen: string; ausgaben: string; ergebnis_kumuliert: string }[];
  /** Für das Flussdiagramm: ohne negative Ströme, gleiche Summe. */
  zeichnen: { quellen: EinblickStrom[]; kostenarten: EinblickStrom[] };
  /** Gewinn je Euro Einnahme (Server), null ohne Einnahmen. */
  anteil_bleibt: string | null;
  nicht_abziehbar: string;
  hinweise: string[];
  stand: { vorlaeufig: boolean; letzte_buchung: string | null };
};

export type BWA = {
  zeitraum: { jahr: number; monat: number; von: string; bis: string; bezeichnung: string };
  zeilen: BWAZeile[];
  nicht_zugeordnet: {
    konto_nr: string;
    bezeichnung: string;
    art: string;
    betrag: string;
  }[];
  hinweise: string[];
  gliederung_verifiziert: boolean;
};

/**
 * Eine vorgeschlagene Buchungszeile — je Steuersatz der Rechnung eine.
 *
 * Ohne Konto: Ob eine Rechnung Bürobedarf, Fachliteratur oder Fremdleistung
 * ist, steht in keinem E-Rechnungsformat. Das entscheidet der Mensch, und
 * zwar je Zeile — zwei Steuersätze bedeuten fast immer zwei Aufwandsarten.
 */
export type ERechnungVorschlagszeile = {
  soll_haben: "S" | "H";
  /** Brutto dieses Steuersatz-Blocks: Bemessung plus Steuer. */
  betrag: string;
  bemessung: string | null;
  steuerbetrag: string | null;
  satz: string | null;
  kategorie: string | null;
  steuerschluessel: string | null;
  steuerschluessel_bezeichnung: string | null;
  bezeichnung: string;
};

export type ERechnungVorschlag = {
  erech_id: string;
  beleg_id: string;
  ist_erechnung: boolean | null;
  begruendung: string | null;
  rechnungsnummer: string | null;
  rechnungsdatum: string | null;
  buchungsdatum: string;
  verkaeufer: string | null;
  betrag_brutto: string | null;
  zeilen: ERechnungVorschlagszeile[];
  gegenkonto: string;
  gegenkonto_seite: "S" | "H";
  /** Summe der Zeilen. Weicht sie vom Rechnungsbetrag ab, steht das in warnungen. */
  gegenkonto_betrag: string | null;
  buchungstext: string;
  warnungen: string[];
  fehlende_felder: string[];
};

export type OffeneERechnung = {
  id: string;
  rechnungsnummer: string | null;
  rechnungsdatum: string | null;
  verkaeufer: string | null;
  betrag_brutto: string | null;
  waehrung: string;
  profil: string | null;
  ist_erechnung: boolean | null;
  faellig_am: string | null;
  beleg_id: string;
  fehlende_felder: string[];
};

/**
 * Ein gelesener Wert samt seiner Herkunft — die Datenstruktur des
 * Belegeingangs, gespiegelt aus `beleg_felder.Fund`.
 *
 * `zustand` ist der Kern, und es sind vier, nicht zwei:
 *   GELESEN         genau ein eindeutiger Kandidat → `wert` ist gesetzt
 *   MEHRDEUTIG      mehrere Kandidaten → `wert` ist null, `kandidaten` gefüllt
 *   NICHT_GEFUNDEN  nichts im Text → alles null
 *   NICHT_ANWENDBAR die Frage stellt sich nicht
 *
 * `wert` bleibt bewusst eine Zeichenkette, auch bei Beträgen: eine
 * JSON-Zahl wäre ein Gleitkommawert, und das Projekt rechnet in Decimal.
 */
export type BelegFund = {
  zustand: "GELESEN" | "MEHRDEUTIG" | "NICHT_GEFUNDEN" | "NICHT_ANWENDBAR";
  wert?: string;
  roh?: string;
  fundstelle?: string;
  kandidaten?: { wert: string; roh?: string; fundstelle?: string; hinweis?: string }[];
};

/** Was aus einem Beleg gelesen wurde. `null` an der Lesart heißt: nie gelesen
 *  — etwas anderes als `status: "NICHT_GEFUNDEN"` (gelesen, nichts drin). */
export type BelegLesart = {
  status: "GELESEN" | "NICHTS_GEFUNDEN" | "FEHLGESCHLAGEN";
  begruendung: string | null;
  lauf_nr: number;
  quelle: string;
  werkzeug: string;
  /** Nur bei `quelle === "OCR"`: mittlere Sicherheit der Texterkennung, 0–100. */
  konfidenz?: string | null;
  belegdatum: BelegFund;
  betrag_brutto: BelegFund;
  waehrung: BelegFund;
  steuersaetze: string[];
  reverse_charge: boolean;
  reverse_charge_fundstelle: string | null;
  fehlende_felder: string[];
};

/** Ein Beleg im Belegeingang, mit geltender Lesart und den ähnlichen daneben. */
export type BelegEintrag = {
  id: string;
  typ: string;
  hash_kurz: string;
  erfasst_am: string;
  erfassungsart: string | null;
  verwendungen: number;
  gebucht: boolean;
  dateiname: string | null;
  lesart: BelegLesart | null;
  /** Belege mit gleichem Datum, Betrag und Währung — ein Hinweis auf einen
   *  Doppelvorgang (Invoice + Receipt), keine Feststellung. */
  aehnliche: { id: string; gebucht: boolean; dateiname: string | null }[];
  /** Nur aus `belegErkennen`: lag die Datei schon im Archiv? */
  bereits_vorhanden?: boolean;
  /** Aus dem Eingang genommen, nicht gelöscht (Migration 0029). Der Grund
   *  steht hier; in der Liste des Belegeingangs fehlen solche Belege. */
  verworfen_grund: string | null;
  /** Wann aussortiert wurde (ISO), sonst null. */
  verworfen_am?: string | null;
  /** Der Einkommensteuer zugeordnet statt gebucht (Migration 0038): ein
   *  privater Beleg, der in der Erklärung zählt. Leer, wenn nicht zugeordnet. */
  einkommensteuer: {
    /** POSTEN: Ausgabe mit Betrag (0038). NACHWEIS: ohne Betrag, z. B. Rezept (0039). */
    art: "POSTEN" | "NACHWEIS";
    id: string;
    ziel: string;
    jahr: number;
    /** null bei einem Nachweis. */
    betrag: string | null;
    bezeichnung: string;
  }[];
};

/** Ein Beleg innerhalb einer Doppel-Gruppe (siehe `belegDoppelte`). */
export type DoppelBeleg = {
  id: string;
  dateiname: string;
  /** Belegdatum aus der Lesart, `""` wenn nicht erkannt. */
  datum: string;
  /** Betrag als Dezimaltext (`"26.18"`), `""` wenn nicht erkannt. */
  betrag: string;
  /** Vom Aussteller vergebene Nummer, normalisiert; `""` wenn keine. */
  nummer: string;
  dokumentart: string;
  gebucht: boolean;
  verwendungen: number;
  herkuenfte: number;
};

/** Eine Gruppe inhaltlich gleicher Belege. */
export type Doppelgruppe = {
  art: "DOPPELT" | "PAAR";
  sicherheit: "hoch" | "mittel";
  grund: string;
  belege: DoppelBeleg[];
  /** Vorschlag: dieser Beleg bleibt im Eingang. */
  behalten: string;
  /** Vorschlag zum Aussortieren; bei `PAAR` bewusst leer. */
  aussortieren: string[];
};

/** Eine Stelle der Einkommensteuererklärung, an der private Ausgaben zählen. */
export type EstZiel = {
  schluessel: string;
  bezeichnung: string;
  /** Zeile der Aufstellung, bei der die Summe angezeigt wird. */
  zeile: string;
  fundstelle: string;
  erlaeuterung: string;
  werbungskosten: boolean;
};

/** Summe der gezahlten, ungekürzten Beträge je Ziel und Jahr. */
export type EstSammlung = {
  ziel: string;
  bezeichnung: string;
  zeile: string;
  fundstelle: string;
  werbungskosten: boolean;
  summe: string;
  anzahl: number;
};

export type EstPosten = {
  id: string;
  ziel: string;
  ziel_bezeichnung: string;
  bezeichnung: string;
  betrag: string;
  beleg_id: string | null;
  erfasst_am: string;
  /** Die Nachweise, die an dieser Ausgabe hängen (z. B. das Rezept). */
  nachweise: EstNachweis[];
};

/** Ein Beleg ohne Betrag, der eine Ausgabe belegt — § 64 Abs. 1 EStDV. */
export type EstNachweis = {
  id: string;
  ziel: string;
  ziel_bezeichnung: string;
  bezeichnung: string;
  beleg_id: string;
  /** null, wenn er (noch) an keiner Ausgabe hängt. */
  posten_id: string | null;
  erfasst_am: string;
};

/**
 * Ein Kontovorschlag aus früheren Buchungen desselben Ausstellers.
 *
 * `steuer` sagt, was beim letzten Mal an diesem Konto stand: nichts, ein
 * Steuersatz oder — im Sonderfall — ein von Hand gewählter Schlüssel.
 */
export type KontoVorschlag = {
  konto: string;
  konto_bezeichnung: string;
  seite: "S" | "H";
  gegenkonto: string;
  gegenkonto_bezeichnung: string;
  steuer:
    | { art: "OHNE" }
    | { art: "SATZ"; satz: string }
    | { art: "SCHLUESSEL"; schluessel: string };
  /** `treffer` von `von` früheren Buchungen liefen auf dieses Konto. */
  treffer: number;
  von: number;
  /** Woran der Aussteller wiedererkannt wurde, z. B. „USt-IdNr. DE…". */
  merkmal: string;
  zuletzt_am: string;
  zuletzt_text: string;
};

/**
 * Die Vermutung nach Belegart — für Aussteller, von denen noch nichts gebucht
 * ist. Schwächer als ein `KontoVorschlag`: Sie stützt sich nur auf Stichworte
 * im Belegtext, und die Zuordnung Stichwort → Konto ist ungeprüft.
 */
export type KontoVermutung = {
  konto: string;
  konto_bezeichnung: string;
  /** Die Kategorie in Alltagssprache, z. B. „Telefon". */
  kategorie: string;
  /** Die Wörter auf dem Beleg, die dazu geführt haben. */
  stichworte: string[];
  verifiziert: boolean;
};

/** Was die Buchungsmaske aus einem Beleg vortragen kann. */
export type BelegBuchungsvorschlag = {
  beleg: BelegEintrag;
  konto: KontoVorschlag | null;
  /** Worauf sich der Vorschlag stützt — oder warum es keinen gibt. */
  konto_grund: string;
  /** Nur wenn `konto` fehlt: was es der Belegart nach sein könnte. */
  vermutung: KontoVermutung | null;
};

/** Eine Abzugsregel aus `abzugsregel` (S6.14) — jahresbezogen, mit Vorbehalt. */
export type AbzugsRegel = {
  art: string;
  bezeichnung: string;
  abziehbar_prozent: string | null;
  freigrenze: string | null;
  konto_abziehbar: string;
  konto_abziehbar_bezeichnung: string;
  konto_nicht_abziehbar: string | null;
  konto_nicht_abziehbar_bezeichnung: string | null;
  paragraph: string;
  rechtsgrundlage: string;
  erlaeuterung: string | null;
  verifiziert: boolean;
};

export type AbzugZeile = {
  konto: string;
  soll_haben: "S" | "H";
  betrag: string;
  steuerschluessel: string | null;
};

export type BewirtungAnlass = "GESCHAEFTLICH" | "MITARBEITER";

export type BewirtungVorschau = {
  anlass_art: BewirtungAnlass;
  regel: AbzugsRegel;
  vorsteuerabzug: boolean;
  brutto: string;
  abziehbar: string;
  nicht_abziehbar: string;
  zeilen: AbzugZeile[];
  vorschau: Vorschau;
  vorbehalte: string[];
  warnungen: string[];
};

export type BewirtungEingabe = {
  datum: string;
  betrag: string;
  zahlungsweg: string;
  anlass_art: BewirtungAnlass;
  steuerschluessel?: string | null;
  beleg_id?: string | null;
  buchungstext?: string | null;
  ort?: string | null;
  teilnehmer?: string | null;
  anlass?: string | null;
};

export type BewirtungErgebnis = {
  buchung_id: string;
  brutto: string;
  abziehbar: string;
  nicht_abziehbar: string;
  warnungen: string[];
};

export type Bewirtung = {
  id: string;
  buchung_id: string;
  anlass_art: BewirtungAnlass;
  brutto: string;
  abziehbar: string;
  ort: string | null;
  tag: string;
  teilnehmer: string | null;
  anlass: string | null;
  beleg_id: string | null;
};

export type Geschenk = {
  id: string;
  buchung_id: string;
  empfaenger: string;
  brutto: string;
  wert: string;
  abziehbar: boolean;
  gegenstand: string | null;
  datum: string;
  beleg_nr: number | string | null;
  beleg_id?: string | null;
};

export type GeschenkVorschau = {
  empfaenger: string;
  regel: AbzugsRegel;
  vorsteuerabzug: boolean;
  brutto: string;
  /** Der Betrag, der gegen die Freigrenze zählt: netto bei Vorsteuerabzug, sonst brutto. */
  wert: string;
  summe_bisher: string;
  summe_neu: string;
  freigrenze: string;
  abziehbar: boolean;
  konto: string;
  bisherige: Geschenk[];
  zeilen: AbzugZeile[];
  vorschau: Vorschau;
  vorbehalte: string[];
  warnungen: string[];
};

export type GeschenkEingabe = {
  datum: string;
  betrag: string;
  zahlungsweg: string;
  empfaenger: string;
  steuerschluessel?: string | null;
  beleg_id?: string | null;
  buchungstext?: string | null;
  gegenstand?: string | null;
};

export type GeschenkErgebnis = {
  buchung_id: string;
  empfaenger: string;
  brutto: string;
  wert: string;
  abziehbar: boolean;
  konto: string;
  summe_neu: string;
  freigrenze: string;
  warnungen: string[];
};

export type GeschenkeUebersicht = {
  jahr: number;
  regel: AbzugsRegel | null;
  freigrenze: string | null;
  empfaenger: {
    empfaenger: string;
    anzahl: number;
    summe_wert: string;
    summe_brutto: string;
    ueberschritten: boolean;
    korrektur_noetig: boolean;
  }[];
  geschenke: Geschenk[];
};

export type AbschlussPauschale = {
  art: string;
  bezeichnung: string;
  /** true = Tage × Satz, gedeckelt; false = fester Jahresbetrag. */
  tagesbezogen: boolean;
  betrag_pro_tag: string | null;
  hoechstbetrag: string | null;
  aufwandskonto: string;
  aufwand_bezeichnung: string;
  eur_zeile: string;
  paragraph: string;
  erlaeuterung: string | null;
  verifiziert: boolean;
};

export type AbschlussGebucht = {
  id: string;
  art: string;
  betrag: string;
  tage: number | null;
  buchung_id: string;
  eigenbeleg_id: string;
  gebucht_am: string;
};

export type AbschlussUebersicht = {
  jahr: number;
  pauschalen: AbschlussPauschale[];
  gebucht: AbschlussGebucht[];
};

export type AbschlussErgebnis = {
  buchung_id: string;
  eigenbeleg_id: string;
  art: string;
  jahr: number;
  betrag: string;
  eur_zeile: string;
  verifiziert: boolean;
  warnungen: string[];
  hinweis: string;
};

/**
 * Eine Entnahmeart der unentgeltlichen Wertabgaben (S6.11).
 *
 * `steuersatz` ist null, wenn die Entnahme nicht umsatzsteuerbar ist — dann
 * ist die Bemessungsgrundlage zugleich der gebuchte Betrag.
 */
export type WertabgabeArt = {
  art: string;
  bezeichnung: string;
  gruppe: string;
  ertragskonto: string;
  ertrag_bezeichnung: string;
  privatkonto: string;
  steuersatz: string | null;
  eur_zeile: string;
  paragraph: string;
  erlaeuterung: string | null;
  verifiziert: boolean;
};

export type WertabgabeGebucht = {
  id: string;
  art: string;
  bezeichnung: string;
  eur_zeile: string | null;
  datum: string;
  bemessungsgrundlage: string;
  umsatzsteuer: string;
  betrag: string;
  beschreibung: string | null;
  buchung_id: string;
  eigenbeleg_id: string;
  gebucht_am: string;
};

export type WertabgabeUebersicht = {
  jahr: number;
  arten: WertabgabeArt[];
  gebucht: WertabgabeGebucht[];
  /** Was am Ende in Zeile 20 bzw. 21 der Anlage EÜR steht — netto. */
  je_eur_zeile: { eur_zeile: string; summe: string }[];
};

/**
 * Wie der eingegebene Betrag zu lesen ist.
 *
 * BRUTTO ist die Vorgabe — dieselbe Lesart wie in der Buchungsmaske. NETTO
 * braucht, wer einen amtlichen Pauschbetrag oder einen Einkaufspreis ansetzt;
 * die stehen netto in der Quelle. Gerechnet wird in beiden Fällen mit dem
 * Nettowert (§ 10 Abs. 4 UStG).
 */
export type WertabgabeEingabeart = "BRUTTO" | "NETTO";

export type WertabgabeEingabe = {
  art: string;
  datum: string;
  betrag: string;
  eingabeart: WertabgabeEingabeart;
  beschreibung: string | null;
};

export type WertabgabeErgebnis = {
  buchung_id: string;
  eigenbeleg_id: string;
  art: string;
  datum: string;
  eingabeart: WertabgabeEingabeart;
  eingegeben: string;
  bemessungsgrundlage: string;
  umsatzsteuer: string;
  betrag: string;
  eur_zeile: string;
  verifiziert: boolean;
  warnungen: string[];
  hinweis: string;
};

/** Ein von der KI vorgeschlagener Buchungssatz, wie `ki_vorschlag` ihn hält. */
export type KIVorschlag = {
  id: string;
  quelle: string;
  eingabe_text: string | null;
  datum: string;
  buchungstext: string;
  zeilen: {
    konto: string;
    soll_haben: "S" | "H";
    betrag: string;
    steuerschluessel: string | null;
  }[];
  vorschau: {
    positionen: {
      position_nr: number;
      konto_nr: string;
      konto_bezeichnung: string;
      soll_haben: "S" | "H";
      betrag: string;
      steuersatz: string | null;
    }[];
    zeilen: { konto_nr: string; hint: { kurz: string | null; verifiziert: boolean } }[];
    summe_soll: string;
    summe_haben: string;
    differenz: string;
  };
  vorbehalte: string[];
  warnungen: string[];
  ausgeglichen: boolean;
  status: "OFFEN" | "GEBUCHT" | "VERWORFEN";
  buchung_id: string | null;
  verworfen_grund: string | null;
  entschieden_am: string | null;
  erstellt_am: string;
  // Ab Migration 0042: Vorschläge des Beleg-Bots (quelle "AGENT") bringen
  // ihren Beleg und ihre Begründung mit. Bei MCP-Vorschlägen leer.
  beleg_id: string | null;
  belegdatum: string | null;
  leistungsdatum: string | null;
  konfidenz: number | null;
  begruendung: string | null;
  fundstellen: { feld: string; fundstelle: string }[];
  agent_bezeichnung: string | null;
};

export type AgentZugangEintrag = {
  id: string;
  bezeichnung: string;
  rechte: string[];
  erstellt_am: string;
  laeuft_ab_am: string;
  zuletzt_benutzt_am: string | null;
  widerrufen_am: string | null;
  widerrufen_grund: string | null;
  stand: "AKTIV" | "ABGELAUFEN" | "WIDERRUFEN";
};

export type AgentZugaenge = {
  zugaenge: AgentZugangEintrag[];
  rechte: { recht: string; text: string }[];
  tage_vorschlag: number;
  tage_hoechstens: number;
  zweiter_faktor_aktiv: boolean;
};

export type AgentZugangNeu = {
  id: string;
  token: string;
  laeuft_ab_am: string;
  hinweis: string;
};

export const api = {
  // Agent-Zugänge (AGENT-ZUGANG-UI-01). Anlegen verlangt Passwort und Code.
  agentZugaenge: () => anfrage<AgentZugaenge>("/api/agent-zugaenge", "GET"),

  agentZugangAnlegen: (daten: {
    bezeichnung: string;
    rechte: string[];
    tage: number;
    passwort: string;
    code: string;
  }) => anfrage<AgentZugangNeu>("/api/agent-zugaenge", "POST", daten),

  agentZugangSperren: (id: string, grund: string) =>
    anfrage<{ id: string; stand: string }>(
      `/api/agent-zugaenge/${encodeURIComponent(id)}/sperren`,
      "POST",
      { grund },
    ),

  registrieren: (email: string, passwort: string) =>
    anfrage<RegistrierungAntwort>("/api/auth/registrieren", "POST", { email, passwort }),

  zweitenFaktorEinrichten: (einrichtungstoken: string) =>
    anfrage<EinrichtungAntwort>("/api/auth/2fa/einrichten", "POST", { einrichtungstoken }),

  zweitenFaktorBestaetigen: (einrichtungstoken: string, code: string) =>
    anfrage<BestaetigungAntwort>("/api/auth/2fa/bestaetigen", "POST", {
      einrichtungstoken,
      code,
    }),

  anmelden: (email: string, passwort: string) =>
    anfrage<AnmeldungAntwort>("/api/auth/anmelden", "POST", { email, passwort }),

  zweiterFaktor: (vorgang: string, code: string) =>
    anfrage<{ status: string }>("/api/auth/anmelden/2fa", "POST", { vorgang, code }),

  abmelden: () => anfrage<{ status: string }>("/api/auth/abmelden", "POST"),

  ich: () => anfrage<Ich>("/api/auth/ich", "GET"),

  mandantAnlegen: (name: string, rechtsform: string | null, jahr: number) =>
    anfrage<{ mandant_id: string }>("/api/mandant", "POST", { name, rechtsform, jahr }),

  mandantStammdaten: () => anfrage<MandantStammdaten>("/api/mandant", "GET"),

  mandantStammdatenSpeichern: (daten: MandantStammdaten) =>
    anfrage<MandantStammdaten>("/api/mandant", "PUT", daten),

  konten: (suche: string) =>
    anfrage<Konto[]>(`/api/konten?suche=${encodeURIComponent(suche)}`, "GET"),

  waehrungUmrechnen: (waehrung: string, datum: string, betrag: string) =>
    anfrage<Umrechnung>(
      `/api/waehrung/umrechnen?waehrung=${encodeURIComponent(waehrung)}&datum=${encodeURIComponent(datum)}&betrag=${encodeURIComponent(betrag)}`,
      "GET",
    ),

  waehrungen: () => anfrage<string[]>("/api/waehrung/liste", "GET"),

  /** Der ganze Kontenrahmen, nach Nummer sortiert. */
  kontenAlle: () => anfrage<Konto[]>("/api/konten?alle=true", "GET"),

  steuerschluessel: () =>
    anfrage<SteuerschluesselEintrag[]>("/api/steuerschluessel", "GET"),

  kategorien: (jahr: number) =>
    anfrage<Kategorien>(`/api/kategorien?jahr=${jahr}`, "GET"),

  ustStatus: () => anfrage<UStStatus>("/api/mandant/ust-status", "GET"),

  bankUmsaetze: () => anfrage<BankUebersicht>("/api/bank/umsaetze", "GET"),

  bankIgnorieren: (umsatzId: string, grund: string) =>
    anfrage<{ ignoriert: boolean }>(
      `/api/bank/umsatz/${encodeURIComponent(umsatzId)}/ignorieren`,
      "POST",
      { grund },
    ),

  bankRegelAnlegen: (daten: {
    muster: string;
    richtung: "AUSGABE" | "EINNAHME";
    aktion: "KATEGORIE" | "ABLEGEN";
    kategorie_schluessel?: string | null;
    steuerschluessel?: string | null;
    grund?: string | null;
  }) =>
    anfrage<{ id: string; ersetzt: boolean }>("/api/bank/regel", "POST", daten),

  bankRegelDeaktivieren: (regelId: string) =>
    anfrage<{ deaktiviert: boolean }>(
      `/api/bank/regel/${encodeURIComponent(regelId)}/deaktivieren`,
      "POST",
    ),

  ustStatusSetzen: (daten: {
    kleinunternehmer: boolean;
    ust_verfahren: "SOLL" | "IST";
    gueltig_ab: string;
    grund: string;
  }) =>
    anfrage<{ gesetzt: boolean; ersetzte_saetze: number }>(
      "/api/mandant/ust-status",
      "POST",
      daten,
    ),

  /**
   * `beleg_id` ist keine Pflicht und wird nicht gespeichert. Die Vorschau
   * vergleicht damit, was auf dem Beleg steht, gegen den gewählten
   * Steuerschlüssel (EUR_MVP0.md S1.3) — solange kein Beleg hochgeladen ist,
   * bleibt das Feld leer und der Vergleich entfällt.
   */
  vorschau: (daten: (ZeilenForm | KurzForm) & { beleg_id?: string | null }) =>
    anfrage<Vorschau>("/api/buchung/vorschau", "POST", daten),

  buchen: (
    daten: (ZeilenForm | KurzForm) & {
      buchungstext: string;
      beleg_id?: string | null;
      erech_id?: string | null;
      /** Aus welchem Bankumsatz die Buchung entstand — er gilt danach als
       *  erledigt, der Bezug bleibt. */
      bank_umsatz_id?: string | null;
    },
  ) =>
    anfrage<{ buchung_id: string; warnungen: string[] }>(
      "/api/buchung",
      "POST",
      daten,
    ),

  /**
   * Beleg hochladen. Nutzt FormData statt JSON, deshalb ein eigener Aufruf —
   * der Content-Type muss vom Browser gesetzt werden, damit die Grenze zwischen
   * den Teilen stimmt.
   */
  /** Liest die Datei, ohne etwas zu speichern. */
  bankAnalyse: async (datei: File) => {
    const daten = new FormData();
    daten.append("datei", datei);
    const antwort = await fetch("/api/bank/analyse", {
      method: "POST",
      headers: { "X-CSRF-Token": await csrfToken() },
      credentials: "same-origin",
      body: daten,
    });
    const inhalt = await antwort.json().catch(() => null);
    if (antwort.status === 401) zurAnmeldung(new URL(antwort.url).pathname);
    if (!antwort.ok) {
      const d = inhalt as { detail?: string } | null;
      throw new ApiFehler(antwort.status, d?.detail ?? "Die Datei ließ sich nicht lesen.");
    }
    return inhalt as BankAnalyse;
  },

  bankImport: async (
    datei: File,
    zuordnung: Record<string, string | null>,
    sachkontoNr: string,
  ) => {
    const daten = new FormData();
    daten.append("datei", datei);
    daten.append("zuordnung", JSON.stringify(zuordnung));
    daten.append("sachkonto_nr", sachkontoNr);
    const antwort = await fetch("/api/bank/import", {
      method: "POST",
      headers: { "X-CSRF-Token": await csrfToken() },
      credentials: "same-origin",
      body: daten,
    });
    const inhalt = await antwort.json().catch(() => null);
    if (antwort.status === 401) zurAnmeldung(new URL(antwort.url).pathname);
    if (!antwort.ok) {
      const d = inhalt as { detail?: string } | null;
      throw new ApiFehler(antwort.status, d?.detail ?? "Der Import ist fehlgeschlagen.");
    }
    return inhalt as {
      import_id: string;
      sachkonto_nr: string;
      sachkonto_bezeichnung: string;
      gelesen: number;
      neu: number;
      dubletten: number;
      fehler: string[];
    };
  },

  belegHochladen: async (datei: File) => {
    const daten = new FormData();
    daten.append("datei", datei);
    const antwort = await fetch("/api/beleg", {
      method: "POST",
      headers: { "X-CSRF-Token": await csrfToken() },
      credentials: "same-origin",
      body: daten,
    });
    const inhalt = await antwort.json().catch(() => null);
    if (antwort.status === 401) zurAnmeldung(new URL(antwort.url).pathname);
    if (!antwort.ok) {
      const d = inhalt as { detail?: string } | null;
      throw new ApiFehler(antwort.status, d?.detail ?? "Upload fehlgeschlagen.");
    }
    return inhalt as {
      beleg_id: string;
      typ: string;
      groesse: number;
      hash_kurz: string;
      bereits_vorhanden: boolean;
    };
  },

  /** Alle Belege mit ihrer geltenden Lesart und den ähnlichen daneben. */
  /** `mitVerworfenen`: auch die aussortierten — sonst ließen sie sich nicht zurückholen. */
  belege: (mitVerworfenen = false) =>
    anfrage<BelegEintrag[]>(
      mitVerworfenen ? "/api/belege?verworfene=true" : "/api/belege",
      "GET",
    ),

  /**
   * Inhaltlich gleiche Belege — nicht am Dateinamen erkannt, sondern an der
   * Dokumentnummer beziehungsweise an Datum, Betrag und Text.
   *
   * `art` trennt zwei Lagen: DOPPELT heisst dieselbe Beleg zweimal abgelegt,
   * PAAR heisst Rechnung und Zahlungsbeleg zu einer Zahlung — das Paar bleibt.
   * `aussortieren` ist ein Vorschlag, keine Ausführung; ausgeführt wird über
   * `belegVerwerfen`, mit Grund, und die Datei bleibt im Archiv.
   */
  belegDoppelte: () =>
    anfrage<{ gruppen: Doppelgruppe[]; aussortierbar: number }>(
      "/api/belege/doppelte",
      "GET",
    ),

  /** Legt einen Beleg ab UND liest ihn. Für den Belegeingang. */
  belegErkennen: async (datei: File) => {
    const daten = new FormData();
    daten.append("datei", datei);
    const antwort = await fetch("/api/beleg/erkennen", {
      method: "POST",
      headers: { "X-CSRF-Token": await csrfToken() },
      credentials: "same-origin",
      body: daten,
    });
    const inhalt = await antwort.json().catch(() => null);
    if (antwort.status === 401) zurAnmeldung(new URL(antwort.url).pathname);
    if (!antwort.ok) {
      const d = inhalt as { detail?: string; felder?: string[] } | null;
      throw new ApiFehler(
        antwort.status,
        d?.detail ?? "Der Beleg konnte nicht abgelegt werden.",
        d?.felder,
      );
    }
    return inhalt as BelegEintrag;
  },

  /**
   * Was sich aus einem Beleg in die Buchungsmaske vortragen lässt: Betrag,
   * Datum und ein Kontovorschlag aus früheren Buchungen. Liest den Beleg
   * dabei, falls er noch nicht gelesen ist.
   */
  belegVorschlag: (belegId: string) =>
    anfrage<BelegBuchungsvorschlag>(
      `/api/beleg/${encodeURIComponent(belegId)}/vorschlag`,
      "POST",
      {},
    ),

  /**
   * Direkteinstieg beim Entwickeln. Gibt es in Produktion nicht — der Router
   * wird dort nicht eingehängt und die Aufrufe antworten mit 404. Genau
   * daran erkennt die Anmeldeseite, ob sie den Knopf zeigt.
   */
  entwicklungAnmeldungMoeglich: () =>
    anfrage<{ verfuegbar: boolean; email: string; demo?: boolean }>(
      "/api/entwicklung/anmeldung",
      "GET",
    ),
  entwicklungAnmelden: () =>
    anfrage<{ status: string; email: string }>(
      "/api/entwicklung/anmelden",
      "POST",
      {},
    ),

  belegNachlesen: (id: string) =>
    anfrage<BelegEintrag>(`/api/beleg/${id}/lesen`, "POST"),

  /**
   * Einen Fehlupload zurücknehmen (Migration 0029).
   *
   * Zwei Wege, weil es zwei Lagen sind: `belegVerwerfen` nimmt den Beleg aus
   * dem Eingang und lässt ihn liegen, `belegLoeschen` entfernt ihn aus Archiv
   * und Datenbank. Letzteres geht nur, solange keine Aufzeichnung auf ihn
   * zeigt — das entscheidet die Datenbank, nicht diese Schicht. Kommt ein
   * 409 zurück, steht der Grund im Text und nennt den Ausweg.
   */
  belegVerwerfen: (id: string, grund: string) =>
    anfrage<{ status: string }>(`/api/beleg/${id}/verwerfen`, "POST", { grund }),
  belegZurueckholen: (id: string) =>
    anfrage<{ status: string }>(`/api/beleg/${id}/zurueckholen`, "POST", {}),
  belegLoeschen: (id: string, grund: string) =>
    anfrage<{ status: string }>(
      `/api/beleg/${id}?grund=${encodeURIComponent(grund)}`,
      "DELETE",
    ),

  /** KI-Vorschläge (docs/KI_MCP.md): entstehen über MCP, entschieden wird hier. */
  kiVorschlaege: (status: "OFFEN" | "GEBUCHT" | "VERWORFEN" = "OFFEN") =>
    anfrage<KIVorschlag[]>(`/api/ki/vorschlaege?status=${status}`, "GET"),
  kiFreigeben: (id: string) =>
    anfrage<{ buchung_id: string; warnungen: string[] }>(
      `/api/ki/vorschlaege/${id}/freigeben`,
      "POST",
      {},
    ),
  kiVerwerfen: (id: string, grund: string) =>
    anfrage<void>(`/api/ki/vorschlaege/${id}/verwerfen`, "POST", { grund }),

  journal: () => anfrage<JournalEintrag[]>("/api/journal", "GET"),

  kettenZustand: () => anfrage<KettenZustand>("/api/buchung/kette", "GET"),

  erechnungEinlesen: async (datei: File) => {
    const daten = new FormData();
    daten.append("datei", datei);
    const antwort = await fetch("/api/erechnung", {
      method: "POST",
      headers: { "X-CSRF-Token": await csrfToken() },
      credentials: "same-origin",
      body: daten,
    });
    const inhalt = await antwort.json().catch(() => null);
    if (antwort.status === 401) zurAnmeldung(new URL(antwort.url).pathname);
    if (!antwort.ok) {
      const d = inhalt as { detail?: string } | null;
      throw new ApiFehler(antwort.status, d?.detail ?? "Einlesen fehlgeschlagen.");
    }
    return inhalt as ERechnungVorschlag;
  },

  offeneERechnungen: () => anfrage<OffeneERechnung[]>("/api/erechnungen", "GET"),

  saldenliste: (jahr?: number) =>
    anfrage<Saldenliste>(
      `/api/saldenliste${jahr ? `?jahr=${jahr}` : ""}`,
      "GET",
    ),

  ustva: (jahr: number, monat?: number, quartal?: number) => {
    const p = new URLSearchParams({ jahr: String(jahr) });
    if (monat) p.set("monat", String(monat));
    if (quartal) p.set("quartal", String(quartal));
    return anfrage<UStVA>(`/api/ustva?${p}`, "GET");
  },

  dashboard: () => anfrage<Dashboard>("/api/dashboard", "GET"),

  anlageEur: (jahr: number) => anfrage<AnlageEUR>(`/api/eur?jahr=${jahr}`, "GET"),

  estZiele: () => anfrage<EstZiel[]>("/api/einkommensteuer/ziele", "GET"),

  /** Die private Belegsammlung eines Jahres — unabhängig von der Aufstellung. */
  estSammlung: (jahr: number) =>
    anfrage<{
      jahr: number;
      sammlung: EstSammlung[];
      posten: EstPosten[];
      nachweise_ohne_posten: EstNachweis[];
    }>(`/api/einkommensteuer/posten?jahr=${jahr}`, "GET"),

  /** Legt einen Beleg ohne Betrag als Nachweis ab, wahlweise an einer Ausgabe. */
  estNachweisAnlegen: (daten: {
    jahr: number;
    ziel: string;
    bezeichnung: string;
    beleg_id: string;
    posten_id: string | null;
  }) => anfrage<{ id: string }>("/api/einkommensteuer/nachweis", "POST", daten),

  estNachweisZuruecknehmen: (id: string) =>
    anfrage<{ status: string }>(
      `/api/einkommensteuer/nachweis/${id}/zuruecknehmen`,
      "POST",
      {},
    ),

  /** Ordnet einen privaten Beleg der Einkommensteuer zu, statt ihn zu buchen. */
  estPostenZuordnen: (daten: {
    jahr: number;
    ziel: string;
    bezeichnung: string;
    betrag: string;
    beleg_id: string | null;
  }) => anfrage<{ id: string }>("/api/einkommensteuer/posten", "POST", daten),

  /** Nimmt die Zuordnung zurück; ein Beleg steht danach wieder im Eingang. */
  estPostenZuruecknehmen: (id: string) =>
    anfrage<{ status: string }>(
      `/api/einkommensteuer/posten/${id}/zuruecknehmen`,
      "POST",
      {},
    ),

  /** Rechnet nur, speichert nichts. Beträge gehen als getippter Text an den Server. */
  einkommensteuerErmitteln: (
    jahr: number,
    gewinn_einkunftsart: Gewinneinkunftsart,
    veranlagung: Veranlagung,
    eingaben: Record<string, string>,
    arbeitslohn?: ArbeitslohnEingabe[],
  ) =>
    anfrage<Einkommensteuer>("/api/einkommensteuer/ermitteln", "POST", {
      jahr,
      gewinn_einkunftsart,
      veranlagung,
      eingaben,
      ...(arbeitslohn ? { arbeitslohn } : {}),
    }),

  afaMethode: (netto: string, datum: string) =>
    anfrage<Methodenvorschlag>(
      `/api/anlage/methode?netto=${encodeURIComponent(netto)}&datum=${datum}`,
      "GET",
    ),

  nutzungsdauern: (suche: string) =>
    anfrage<Nutzungsdauer[]>(
      `/api/anlage/nutzungsdauer?suche=${encodeURIComponent(suche)}`,
      "GET",
    ),

  anlageAnlegen: (daten: {
    bezeichnung: string;
    anschaffungsdatum: string;
    ak_netto: string;
    methode: string;
    nutzungsdauer_jahre: number | null;
    anlagekonto: string | null;
    aufwandskonto: string | null;
    notiz: string | null;
  }) => anfrage<{ anlagegut_id: string }>("/api/anlage", "POST", daten),

  anlagen: () => anfrage<Anlagegut[]>("/api/anlagen", "GET"),

  afaPlan: (id: string) => anfrage<AfAPlan>(`/api/anlage/${id}/plan`, "GET"),

  /** Anlagenabgang: bucht zeitanteilige AfA und Restbuchwert (Zeile 38). */
  anlageAbgang: (id: string, daten: { datum: string; grund: AbgangGrund }) =>
    anfrage<AbgangErgebnis>(`/api/anlage/${id}/abgang`, "POST", daten),
  anlageAbgangZuruecknehmen: (id: string, grund: string, passwort?: string) =>
    anfrage<{ anlagegut_id: string; stornobuchungen: string[] }>(
      `/api/anlage/${id}/abgang/zuruecknehmen`,
      "POST",
      { grund, passwort: passwort ?? null },
    ),

  offeneAfa: (jahr: number) =>
    anfrage<OffeneAfA[]>(`/api/afa/offen?jahr=${jahr}`, "GET"),

  afaLauf: (jahr: number) =>
    anfrage<{
      jahr: number;
      anzahl: number;
      summe: string;
      hinweis: string;
      hinweise: string[];
    }>(
      `/api/afa/lauf?jahr=${jahr}`,
      "POST",
    ),

  bwa: (jahr: number, monat: number) =>
    anfrage<BWA>(`/api/bwa?jahr=${jahr}&monat=${monat}`, "GET"),

  einblick: (jahr: number) => anfrage<Einblick>(`/api/einblick?jahr=${jahr}`, "GET"),

  kontenblatt: (nummer: string, jahr?: number) =>
    anfrage<Kontenblatt>(
      `/api/kontenblatt/${encodeURIComponent(nummer)}${jahr ? `?jahr=${jahr}` : ""}`,
      "GET",
    ),

  stornieren: (buchung_id: string, grund: string, passwort?: string) =>
    anfrage<{ storno_id: string }>("/api/buchung/storno", "POST", {
      buchung_id,
      grund,
      passwort: passwort ?? null,
    }),

  /** Bewirtung und Geschenke (S6.14): Vorschau rechnet, Buchen bucht. */
  abzugRegeln: (jahr: number) =>
    anfrage<{ jahr: number; regeln: AbzugsRegel[] }>(`/api/abzug/regeln?jahr=${jahr}`, "GET"),
  bewirtungen: (jahr: number) =>
    anfrage<{ jahr: number; bewirtungen: Bewirtung[] }>(`/api/bewirtung?jahr=${jahr}`, "GET"),
  bewirtungVorschau: (daten: BewirtungEingabe) =>
    anfrage<BewirtungVorschau>("/api/bewirtung/vorschau", "POST", daten),
  bewirtungBuchen: (daten: BewirtungEingabe) =>
    anfrage<BewirtungErgebnis>("/api/bewirtung", "POST", daten),
  geschenke: (jahr: number) =>
    anfrage<GeschenkeUebersicht>(`/api/geschenke?jahr=${jahr}`, "GET"),
  geschenkVorschau: (daten: GeschenkEingabe) =>
    anfrage<GeschenkVorschau>("/api/geschenke/vorschau", "POST", daten),
  geschenkBuchen: (daten: GeschenkEingabe) =>
    anfrage<GeschenkErgebnis>("/api/geschenke", "POST", daten),

  abschlussUebersicht: (jahr: number) =>
    anfrage<AbschlussUebersicht>(`/api/abschluss?jahr=${jahr}`, "GET"),

  abschlussBuchen: (art: string, jahr: number, tage: number | null) =>
    anfrage<AbschlussErgebnis>("/api/abschluss/buchen", "POST", {
      art,
      jahr,
      tage,
    }),

  wertabgabeUebersicht: (jahr: number) =>
    anfrage<WertabgabeUebersicht>(`/api/wertabgabe?jahr=${jahr}`, "GET"),

  wertabgabeBuchen: (daten: WertabgabeEingabe) =>
    anfrage<WertabgabeErgebnis>("/api/wertabgabe/buchen", "POST", daten),
};

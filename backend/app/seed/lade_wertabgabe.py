"""Laedt die Konfiguration der unentgeltlichen Wertabgaben (S6.11).

Der Lader prueft drei Dinge, bevor er schreibt. Jede Pruefung steht fuer einen
Fehler, der sonst erst beim Nutzer auffaellt:

1. **Gibt es die Konten?** Erloeskonto und Privatkonto muessen im Kontenrahmen
   stehen. Sonst scheitert erst der, der gerade seine Warenentnahme bucht.

2. **Gibt es den Steuerschluessel — und stimmt seine Art?** Eine Wertabgabe ist
   ein Umsatz. Ein Vorsteuerschluessel an dieser Stelle wuerde die Entnahme in
   der Voranmeldung auf die falsche Seite bringen. Erlaubt sind deshalb nur
   `UST` (mit Satz) und `OHNE`.

3. **Sagt die Maske dieselbe Formularzeile wie die EUeR sie rechnet?** Das ist
   die eigentliche Lueckenpruefung. `wertabgabe_art.eur_zeile` wird in der
   Maske angezeigt und auf den Eigenbeleg gedruckt; gerechnet wird die Anlage
   EUeR aber aus `eur_mapping`. Gehen beide auseinander, verspricht die App
   Zeile 21 und traegt in Zeile 20 ein — ohne dass jemand etwas bemerkt. Genau
   dieses Muster hat die Erhebung vom 20.09.2026 bei den gekuerzten
   Bewirtungsbetraegen gefunden.

   Geprueft wird gegen JEDEN Formularjahrgang, der in `eur_zeile` steht und in
   den Gueltigkeitszeitraum der Art faellt. Ein Jahrgang ohne Zuordnung fuer
   das Erloeskonto ist ebenfalls ein Befund: Dann liefe die Entnahme in den
   Block der nicht zugeordneten Konten und fehlte im Formular.

Geladen wird ausnahmslos mit `verifiziert = FALSE` — Konten, Schluessel und
Formularzeilen sind nicht gegen DATEV und die amtliche Anleitung geprueft.

Aufruf:  python app/seed/lade_wertabgabe.py
"""
import csv
import os
import sys
from pathlib import Path

import psycopg

CSV_DATEI = Path(__file__).parent / "wertabgabe_art.csv"

# Eine Wertabgabe ist ein Umsatz. Alles andere waere auf der falschen Seite der
# Voranmeldung.
ERLAUBTE_STEUERARTEN = {"UST", "OHNE"}


def _lade_env() -> str:
    pfad = Path(__file__).resolve().parents[2] / ".env"
    if pfad.exists():
        for zeile in pfad.read_text(encoding="utf-8").splitlines():
            zeile = zeile.strip()
            if zeile and not zeile.startswith("#") and "=" in zeile:
                k, v = zeile.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL fehlt.", file=sys.stderr)
        raise SystemExit(1)
    return url.replace("postgresql+psycopg://", "postgresql://")


def _leer(wert: str) -> str | None:
    wert = wert.strip()
    return wert or None


def arten_lesen(pfad: Path = CSV_DATEI) -> list[dict]:
    """Die Arten aus der CSV — ohne Datenbank, damit Tests sie lesen koennen."""
    arten: list[dict] = []
    with pfad.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] != "ART":
                continue
            if len(z) < 15:
                raise ValueError(
                    f"Zeile für „{z[1] if len(z) > 1 else '?'}“ hat {len(z)} statt 15 "
                    "Felder. Enthält ein Textfeld ein Semikolon?"
                )
            arten.append(
                {
                    "art": z[1],
                    "bezeichnung": z[2],
                    "gruppe": z[3],
                    "gueltig_ab": z[4],
                    "gueltig_bis": _leer(z[5]),
                    "ertragskonto": z[6],
                    "privatkonto": z[7],
                    "steuerschluessel": z[8],
                    "eur_zeile": z[9],
                    "paragraph": z[10],
                    "rechtsgrundlage": z[11],
                    "fundstelle": z[12],
                    "erlaeuterung": _leer(z[13]),
                    "reihenfolge": int(z[14]),
                }
            )
    return arten


def _konten_pruefen(cur, arten: list[dict]) -> None:
    genannt: set[str] = set()
    for a in arten:
        genannt |= {a["ertragskonto"], a["privatkonto"]}
    cur.execute(
        "SELECT nummer FROM konto WHERE mandant_id IS NULL AND nummer = ANY(%s)",
        (sorted(genannt),),
    )
    fehlend = sorted(genannt - {r[0] for r in cur.fetchall()})
    if fehlend:
        raise SystemExit(
            "Diese Konten stehen in wertabgabe_art.csv, gibt es im Kontenrahmen "
            f"aber nicht: {', '.join(fehlend)}"
        )


def _steuerschluessel_pruefen(cur, arten: list[dict]) -> None:
    genannt = sorted({a["steuerschluessel"] for a in arten})
    cur.execute(
        "SELECT schluessel, art, steuersatz FROM steuerschluessel "
        " WHERE schluessel = ANY(%s)",
        (genannt,),
    )
    bekannt = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    fehler: list[str] = []
    for schluessel in genannt:
        if schluessel not in bekannt:
            fehler.append(f"Steuerschlüssel „{schluessel}“ ist nicht hinterlegt.")
            continue
        steuerart, satz = bekannt[schluessel]
        if steuerart not in ERLAUBTE_STEUERARTEN:
            fehler.append(
                f"Steuerschlüssel „{schluessel}“ hat die Art {steuerart}. Eine "
                "unentgeltliche Wertabgabe ist ein Umsatz — zulässig sind nur "
                f"{' und '.join(sorted(ERLAUBTE_STEUERARTEN))}."
            )
        elif steuerart == "UST" and not satz:
            fehler.append(
                f"Steuerschlüssel „{schluessel}“ ist als UST geführt, hat aber "
                "keinen Steuersatz."
            )
    if fehler:
        raise SystemExit("\n".join(fehler))


def _formularzeilen_pruefen(cur, arten: list[dict]) -> None:
    """Die Lueckenpruefung: verspricht die Maske, was die EUeR rechnet?"""
    cur.execute("SELECT DISTINCT veranlagungszeitraum FROM eur_zeile ORDER BY 1")
    jahrgaenge = [r[0] for r in cur.fetchall()]
    if not jahrgaenge:
        print(
            "Hinweis: In eur_zeile steht kein Formularjahrgang — die Prüfung der "
            "Formularzeilen wird übersprungen. Bitte zuerst lade_eur.py laufen "
            "lassen und danach diesen Lader erneut.",
            file=sys.stderr,
        )
        return

    fehler: list[str] = []
    for vz in jahrgaenge:
        for a in arten:
            # Nur Jahrgaenge pruefen, in denen die Art ueberhaupt gilt.
            if int(a["gueltig_ab"][:4]) > vz:
                continue
            if a["gueltig_bis"] and int(a["gueltig_bis"][:4]) < vz:
                continue
            cur.execute(
                "SELECT DISTINCT zeile FROM eur_mapping"
                " WHERE veranlagungszeitraum = %s AND quelle = 'SALDO'"
                "   AND length(von_konto) = length(%s)"
                "   AND von_konto <= %s AND bis_konto >= %s"
                " ORDER BY 1",
                (vz, a["ertragskonto"], a["ertragskonto"], a["ertragskonto"]),
            )
            zeilen = [r[0] for r in cur.fetchall()]
            if not zeilen:
                fehler.append(
                    f"{a['art']}: Konto {a['ertragskonto']} ist im Jahrgang {vz} "
                    "keiner Zeile der Anlage EÜR zugeordnet. Die Entnahme liefe "
                    "in den Block der nicht zugeordneten Konten und fehlte im "
                    "Formular."
                )
            elif zeilen != [a["eur_zeile"]]:
                fehler.append(
                    f"{a['art']}: Die Maske verspricht Zeile {a['eur_zeile']}, "
                    f"eur_mapping ordnet Konto {a['ertragskonto']} im Jahrgang "
                    f"{vz} aber Zeile {', '.join(zeilen)} zu. Eine der beiden "
                    "Angaben ist falsch — und der Nutzer würde es nicht merken."
                )
    if fehler:
        raise SystemExit(
            "Die Formularzeilen widersprechen eur_2025.csv:\n  - "
            + "\n  - ".join(fehler)
        )


def main() -> None:
    url = _lade_env()
    arten = arten_lesen()

    doppelt = sorted({a["art"] for a in arten if [x["art"] for x in arten].count(a["art"]) > 1})
    if doppelt:
        raise SystemExit(f"Diese Arten stehen mehrfach in der CSV: {', '.join(doppelt)}")

    with psycopg.connect(url) as verbindung:
        with verbindung.cursor() as cur:
            # Erst pruefen, dann schreiben.
            _konten_pruefen(cur, arten)
            _steuerschluessel_pruefen(cur, arten)
            _formularzeilen_pruefen(cur, arten)

            cur.execute("DELETE FROM wertabgabe_art")
            for a in arten:
                cur.execute(
                    """
                    INSERT INTO wertabgabe_art
                        (art, bezeichnung, gruppe, gueltig_ab, gueltig_bis,
                         ertragskonto, privatkonto, steuerschluessel, eur_zeile,
                         paragraph, rechtsgrundlage, fundstelle, erlaeuterung,
                         reihenfolge, verifiziert)
                    VALUES (%(art)s, %(bezeichnung)s, %(gruppe)s, %(gueltig_ab)s,
                            %(gueltig_bis)s, %(ertragskonto)s, %(privatkonto)s,
                            %(steuerschluessel)s, %(eur_zeile)s, %(paragraph)s,
                            %(rechtsgrundlage)s, %(fundstelle)s, %(erlaeuterung)s,
                            %(reihenfolge)s, FALSE)
                    """,
                    a,
                )
        verbindung.commit()

    print(f"{len(arten)} Wertabgabe-Arten geladen — alle unverifiziert.")


if __name__ == "__main__":
    main()

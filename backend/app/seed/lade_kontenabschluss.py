"""Laedt den Abschlussweg je Kontenbereich (KONTEN-02).

Vor dem Schreiben wird geprueft:
- jedes `ziel_konto` gibt es im Kontenrahmen — ein Uebertrag auf ein
  erfundenes Konto soll hier scheitern, nicht beim Lesen der Uebersicht;
- jede Zeile mit Weg AUSGLEICHEN nennt ein Konto, das es gibt — sonst warnt
  die Uebersicht nie, und niemand merkt, dass die Zeile ins Leere zeigt;
- gleich enge Bereiche ueberschneiden sich nicht. Sonst haengt der Weg eines
  Kontos davon ab, welche Zeile die Datenbank zuerst liefert.

Geladen wird, was in der Spalte `verifiziert` steht. In der ausgelieferten
Datei ist das ueberall `false`.

Aufruf:  python app/seed/lade_kontenabschluss.py
"""
import csv
import os
import sys
from pathlib import Path

import psycopg

CSV_DATEI = Path(__file__).parent / "kontenabschluss.csv"
WEGE = {"AUSGLEICHEN", "UEBERTRAG", "UMSATZSTEUER", "ERFOLG", "VORTRAG", "STATISTIK"}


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


def zeilen_lesen(datei: Path = CSV_DATEI) -> list[dict]:
    zeilen: list[dict] = []
    with datei.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if len(z) != 7:
                raise SystemExit(f"kontenabschluss.csv: 7 Spalten erwartet, nicht {len(z)}: {z}")
            von, bis, weg, ziel, erlaeuterung, fundstelle, verifiziert = (s.strip() for s in z)
            if weg not in WEGE:
                raise SystemExit(f"kontenabschluss.csv: unbekannter Weg {weg!r}")
            if verifiziert not in {"true", "false"}:
                raise SystemExit(f"kontenabschluss.csv: verifiziert muss true/false sein: {z}")
            zeilen.append(
                {
                    "konto_von": von,
                    "konto_bis": bis,
                    "weg": weg,
                    "ziel_konto": ziel or None,
                    "erlaeuterung": erlaeuterung,
                    "fundstelle": fundstelle,
                    "verifiziert": verifiziert == "true",
                }
            )
    return zeilen


def ueberschneidungen(zeilen: list[dict]) -> list[str]:
    """Paare gleich enger Bereiche, die sich ueberschneiden."""
    funde = []
    for i, a in enumerate(zeilen):
        for b in zeilen[i + 1:]:
            breite_a = int(a["konto_bis"]) - int(a["konto_von"])
            breite_b = int(b["konto_bis"]) - int(b["konto_von"])
            if breite_a == breite_b and a["konto_von"] <= b["konto_bis"] and b["konto_von"] <= a["konto_bis"]:
                funde.append(f"{a['konto_von']}-{a['konto_bis']} / {b['konto_von']}-{b['konto_bis']}")
    return funde


def laden(verbindung: psycopg.Connection, zeilen: list[dict]) -> None:
    doppelt = ueberschneidungen(zeilen)
    if doppelt:
        raise SystemExit("Gleich enge Bereiche ueberschneiden sich: " + ", ".join(doppelt))

    with verbindung.cursor() as cur:
        genannt = {z["ziel_konto"] for z in zeilen if z["ziel_konto"]}
        genannt |= {z["konto_von"] for z in zeilen if z["weg"] == "AUSGLEICHEN"}
        cur.execute(
            "SELECT nummer FROM konto WHERE mandant_id IS NULL AND nummer = ANY(%s)",
            (sorted(genannt),),
        )
        fehlend = sorted(genannt - {r[0] for r in cur.fetchall()})
        if fehlend:
            raise SystemExit(
                "Diese Konten stehen in kontenabschluss.csv, gibt es im "
                f"Kontenrahmen aber nicht: {', '.join(fehlend)}"
            )

        cur.execute("DELETE FROM konto_abschlussweg")
        for z in zeilen:
            cur.execute(
                """
                INSERT INTO konto_abschlussweg
                    (konto_von, konto_bis, weg, ziel_konto, erlaeuterung,
                     fundstelle, verifiziert)
                VALUES (%(konto_von)s, %(konto_bis)s, %(weg)s, %(ziel_konto)s,
                        %(erlaeuterung)s, %(fundstelle)s, %(verifiziert)s)
                """,
                z,
            )


def main() -> None:
    url = _lade_env()
    zeilen = zeilen_lesen()
    with psycopg.connect(url) as verbindung:
        laden(verbindung, zeilen)
        verbindung.commit()
    geprueft = sum(z["verifiziert"] for z in zeilen)
    print(f"{len(zeilen)} Abschlusswege geladen, davon {geprueft} geprüft.")


if __name__ == "__main__":
    main()

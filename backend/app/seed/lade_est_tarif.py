"""Laedt Einkommensteuertarif (§ 32a Abs. 1 EStG) und Solidaritaetszuschlag
(§§ 3, 4 SolzG) je Veranlagungszeitraum.

Jede Zeile in `est_tarif.csv` ist aus dem Gesetzestext abgeschrieben. Der
Lader prueft trotzdem, bevor er schreibt: Der Tarif darf an keiner Zonengrenze
springen (`est_tarif.pruefen`). Ein Zahlendreher beim Abschreiben faellt so
hier auf — und nicht bei jemandem, der seine Steuer ausrechnet.

Verstoesst EINE Zeile gegen die Pruefung, wird NICHTS geladen.

`verifiziert` wird TRUE, wenn die Zeile ein Pruefdatum traegt (Spalte
`geprueft_am`), sonst FALSE.

Aufruf:  python app/seed/lade_est_tarif.py
"""
import csv
import os
import sys
from decimal import Decimal
from pathlib import Path

import psycopg

# Die Formel steht an EINER Stelle (app/services/est_tarif.py). Als Skript
# gestartet liegt nur app/seed auf dem Suchpfad — das Backend-Verzeichnis
# kommt deshalb dazu.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services.est_tarif import (  # noqa: E402
    AnPauschbetrag,
    Solz,
    Tarif,
    pruefen,
    pruefen_an_pauschbetrag,
    pruefen_solz,
)

CSV_DATEI = Path(__file__).parent / "est_tarif.csv"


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


def tarife_lesen(pfad: Path = CSV_DATEI) -> list[Tarif]:
    tarife: list[Tarif] = []
    with pfad.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] != "TARIF":
                continue
            tarife.append(
                Tarif(
                    veranlagungszeitraum=int(z[1]),
                    grundfreibetrag=int(z[2]),
                    zone2_bis=int(z[3]),
                    zone2_faktor=Decimal(z[4]),
                    zone2_summand=Decimal(z[5]),
                    zone3_bis=int(z[6]),
                    zone3_faktor=Decimal(z[7]),
                    zone3_summand=Decimal(z[8]),
                    zone3_sockel=Decimal(z[9]),
                    zone4_bis=int(z[10]),
                    zone4_satz=Decimal(z[11]),
                    zone4_abzug=Decimal(z[12]),
                    zone5_satz=Decimal(z[13]),
                    zone5_abzug=Decimal(z[14]),
                    rechtsgrundlage=z[15].strip(),
                    fundstelle=z[16].strip(),
                    verifiziert=bool(z[17].strip()) if len(z) > 17 else False,
                )
            )
    return tarife


def solz_lesen(pfad: Path = CSV_DATEI) -> list[Solz]:
    zeilen: list[Solz] = []
    with pfad.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] != "SOLZ":
                continue
            zeilen.append(
                Solz(
                    veranlagungszeitraum=int(z[1]),
                    freigrenze_einzel=int(z[2]),
                    freigrenze_splitting=int(z[3]),
                    zuschlagsatz=Decimal(z[4]),
                    milderungssatz=Decimal(z[5]),
                    rechtsgrundlage=z[6].strip(),
                    fundstelle=z[7].strip(),
                    verifiziert=bool(z[8].strip()) if len(z) > 8 else False,
                )
            )
    return zeilen


def an_pauschbetraege_lesen(pfad: Path = CSV_DATEI) -> list[AnPauschbetrag]:
    zeilen: list[AnPauschbetrag] = []
    with pfad.open(encoding="utf-8") as f:
        for z in csv.reader(
            (r for r in f if r.strip() and not r.startswith("#")), delimiter=";"
        ):
            if z[0] != "ANPB":
                continue
            if z[3].strip() not in ("ja", "nein"):
                raise SystemExit(f"ANPB {z[1]}: gewerkschaft_daneben ist ja oder nein.")
            zeilen.append(
                AnPauschbetrag(
                    veranlagungszeitraum=int(z[1]),
                    betrag=int(z[2]),
                    gewerkschaft_daneben=z[3].strip() == "ja",
                    rechtsgrundlage=z[4].strip(),
                    fundstelle=z[5].strip(),
                    verifiziert=bool(z[6].strip()) if len(z) > 6 else False,
                )
            )
    return zeilen


def alle_pruefen(
    tarife: list[Tarif],
    solz: list[Solz] | None = None,
    an_pauschbetraege: list[AnPauschbetrag] | None = None,
) -> None:
    """Bricht ab, wenn ein Jahr doppelt vorkommt, ein Tarif springt oder eine
    Zuschlagszeile nicht plausibel ist."""
    solz = solz or []
    an_pauschbetraege = an_pauschbetraege or []
    fehler: list[str] = []
    for art, zeilen in (("TARIF", tarife), ("SOLZ", solz), ("ANPB", an_pauschbetraege)):
        jahre = [z.veranlagungszeitraum for z in zeilen]
        doppelt = sorted({j for j in jahre if jahre.count(j) > 1})
        fehler += [f"{j}: steht als {art} mehrfach in est_tarif.csv." for j in doppelt]
    for t in tarife:
        fehler += pruefen(t)
    for s in solz:
        fehler += pruefen_solz(s)
    for p in an_pauschbetraege:
        fehler += pruefen_an_pauschbetrag(p)
    for z in [*tarife, *solz, *an_pauschbetraege]:
        if not z.rechtsgrundlage or not z.fundstelle:
            fehler.append(
                f"{z.veranlagungszeitraum}: Rechtsgrundlage oder Fundstelle fehlt."
            )
    if fehler:
        raise SystemExit(
            "est_tarif.csv wird nicht geladen:\n  " + "\n  ".join(fehler)
        )


def main() -> None:
    url = _lade_env()
    tarife = tarife_lesen()
    solz = solz_lesen()
    an_pauschbetraege = an_pauschbetraege_lesen()
    # Erst pruefen, dann schreiben.
    alle_pruefen(tarife, solz, an_pauschbetraege)

    with psycopg.connect(url) as verbindung:
        with verbindung.cursor() as cur:
            cur.execute("DELETE FROM est_tarif")
            for t in tarife:
                cur.execute(
                    """
                    INSERT INTO est_tarif
                        (veranlagungszeitraum, grundfreibetrag,
                         zone2_bis, zone2_faktor, zone2_summand,
                         zone3_bis, zone3_faktor, zone3_summand, zone3_sockel,
                         zone4_bis, zone4_satz, zone4_abzug,
                         zone5_satz, zone5_abzug,
                         rechtsgrundlage, fundstelle, verifiziert)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s)
                    """,
                    (
                        t.veranlagungszeitraum, t.grundfreibetrag,
                        t.zone2_bis, t.zone2_faktor, t.zone2_summand,
                        t.zone3_bis, t.zone3_faktor, t.zone3_summand, t.zone3_sockel,
                        t.zone4_bis, t.zone4_satz, t.zone4_abzug,
                        t.zone5_satz, t.zone5_abzug,
                        t.rechtsgrundlage, t.fundstelle, t.verifiziert,
                    ),
                )
            cur.execute("DELETE FROM est_solz")
            for s in solz:
                cur.execute(
                    """
                    INSERT INTO est_solz
                        (veranlagungszeitraum, freigrenze_einzel,
                         freigrenze_splitting, zuschlagsatz, milderungssatz,
                         rechtsgrundlage, fundstelle, verifiziert)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        s.veranlagungszeitraum, s.freigrenze_einzel,
                        s.freigrenze_splitting, s.zuschlagsatz, s.milderungssatz,
                        s.rechtsgrundlage, s.fundstelle, s.verifiziert,
                    ),
                )
            cur.execute("DELETE FROM est_an_pauschbetrag")
            for p in an_pauschbetraege:
                cur.execute(
                    """
                    INSERT INTO est_an_pauschbetrag
                        (veranlagungszeitraum, betrag, gewerkschaft_daneben,
                         rechtsgrundlage, fundstelle, verifiziert)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        p.veranlagungszeitraum, p.betrag, p.gewerkschaft_daneben,
                        p.rechtsgrundlage, p.fundstelle, p.verifiziert,
                    ),
                )
        verbindung.commit()

    print(
        f"{len(an_pauschbetraege)} Arbeitnehmer-Pauschbeträge geladen "
        f"({', '.join(str(p.veranlagungszeitraum) for p in an_pauschbetraege)}) — "
        f"{sum(1 for p in an_pauschbetraege if p.verifiziert)} davon gegen den Gesetzestext geprüft."
    )
    print(
        f"{len(solz)} Jahrgänge Solidaritätszuschlag geladen "
        f"({', '.join(str(s.veranlagungszeitraum) for s in solz)}) — "
        f"{sum(1 for s in solz if s.verifiziert)} davon gegen den Gesetzestext geprüft."
    )
    geprueft = sum(1 for t in tarife if t.verifiziert)
    print(
        f"{len(tarife)} Einkommensteuertarife geladen "
        f"({', '.join(str(t.veranlagungszeitraum) for t in tarife)}) — "
        f"{geprueft} davon gegen den Gesetzestext geprüft."
    )


if __name__ == "__main__":
    main()

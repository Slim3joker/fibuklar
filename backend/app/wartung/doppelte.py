"""Doppelte Belege im Eingang auflisten — Inhalt, nicht Dateiname.

Liest nur. Ausgegeben wird je Gruppe, welche Belege denselben Vorgang zeigen,
welcher bleiben soll und was der Grund ist. Aussortiert wird ueber die App
(``POST /api/beleg/{id}/verwerfen``) oder ueber ``--aussortieren`` mit
``--ja`` — dann mit dem festen Grund „Doppelt (Inhalt)".

Aufruf auf dem Server:
    docker exec fibuklar-backend python app/wartung/doppelte.py
    docker exec fibuklar-backend python app/wartung/doppelte.py --json
    docker exec fibuklar-backend python app/wartung/doppelte.py --aussortieren --ja
    docker exec fibuklar-backend python app/wartung/doppelte.py --automatisch [--ja]

``--automatisch`` wendet die Regel an, die seit DOPPEL-02 jeden neu gelesenen
Beleg prueft, auf alle Belege im Eingang — fuer Belege, die vor dieser Regel
kamen. Ohne ``--ja`` zeigt es nur, was es taete.

Ohne ``--ja`` wird nichts geschrieben. Verworfen heisst: aus dem Eingang
genommen, Datei bleibt im Archiv (Migration 0029).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services import belege as belege_dienst  # noqa: E402
from app.services import doppelte as doppelte_dienst  # noqa: E402


def _mandant(db, kennung: str | None) -> UUID:
    if kennung:
        return UUID(kennung)
    zeilen = db.execute(text("SELECT id, name FROM mandant ORDER BY name")).all()
    if len(zeilen) != 1:
        namen = ", ".join(f"{z.id} ({z.name})" for z in zeilen)
        raise SystemExit(
            "Mehrere Mandanten — bitte --mandant <id> angeben. Vorhanden: " + namen
        )
    return zeilen[0].id


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mandant", help="Mandanten-Kennung (UUID)")
    parser.add_argument("--json", action="store_true", help="Maschinenlesbar ausgeben")
    parser.add_argument(
        "--aussortieren",
        action="store_true",
        help="die vorgeschlagenen Doppelten wirklich verwerfen (braucht --ja)",
    )
    parser.add_argument(
        "--automatisch",
        action="store_true",
        help="die automatische Regel (DOPPEL-02) auf alle offenen Belege anwenden",
    )
    parser.add_argument("--ja", action="store_true", help="Bestaetigung fuer --aussortieren/--automatisch")
    args = parser.parse_args(argv)

    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL fehlt.")
    db = sessionmaker(bind=create_engine(url), autoflush=False)()
    mandant_id = _mandant(db, args.mandant)

    if args.automatisch:
        offen = [
            b for b in doppelte_dienst._lies(db, mandant_id)
            if doppelte_dienst._offen(b) and b["nummer"]
        ]
        offen.sort(key=lambda b: b["erfasst_am"])
        gesehen: set[str] = set()
        for b in offen:
            ergebnis = doppelte_dienst.automatisch_aussortieren(
                db, mandant_id, b["id"], ausfuehren=args.ja
            )
            if args.ja:
                db.commit()
            for e in ergebnis:
                if e["beleg_id"] in gesehen:
                    continue
                gesehen.add(e["beleg_id"])
                print(f"{'aussortiert' if args.ja else 'wuerde aussortieren'}: "
                      f"{e['beleg_id'][:8]}  {(e['dateiname'] or '')[:50]}")
                print(f"           {e['grund']}")
        print()
        print(f"{len(offen)} offene Belege mit Nummer geprueft, "
              f"{len(gesehen)} {'aussortiert' if args.ja else 'wuerden aussortiert'}.")
        if not args.ja and gesehen:
            print("Nichts geschrieben. Zum Ausfuehren --ja ergaenzen.")
        return

    gruppen = doppelte_dienst.finde_doppelte(db, mandant_id)

    if args.json:
        print(json.dumps({"mandant": str(mandant_id), "gruppen": gruppen}, indent=2, ensure_ascii=False))
    else:
        doppelte = [g for g in gruppen if g["art"] == "DOPPELT"]
        paare = [g for g in gruppen if g["art"] == "PAAR"]
        print(f"Mandant {mandant_id}")
        print(f"Gruppen: {len(gruppen)} ({len(doppelte)} doppelt, {len(paare)} Rechnung+Beleg)")
        for g in gruppen:
            print(f"\n[{g['art']}] {g['sicherheit']} — {g['grund']}")
            for b in g["belege"]:
                marke = "BEHALTEN" if b["id"] == g["behalten"] else "        "
                print(
                    f"  {marke} {b['id'][:8]}  {b['datum'] or '  -  '}  "
                    f"{(b['betrag'] or '   -  '):>8}  "
                    f"{(b['nummer'] or '-')[:24]:24}  {b['dokumentart']:12}  "
                    f"{'gebucht' if b['gebucht'] else 'offen'}"
                )
                print(f"           {b['dateiname'][:70]}")
        print(f"\nAussortierbar: {sum(len(g['aussortieren']) for g in gruppen)}")

    if not args.aussortieren:
        return

    if not args.ja:
        print("\nNichts geschrieben. Zum Ausfuehren --ja ergaenzen.")
        return

    grund = "Doppelt (Inhalt)"
    anzahl = 0
    for g in gruppen:
        for beleg_id in g["aussortieren"]:
            try:
                belege_dienst.verwerfen(
                    db,
                    mandant_id=mandant_id,
                    beleg_id=UUID(beleg_id),
                    grund=grund,
                )
                anzahl += 1
                print(f"verworfen: {beleg_id}")
            except belege_dienst.BelegFehler as fehler:
                print(f"nicht verworfen: {beleg_id} — {fehler}")
    print(f"\n{anzahl} Belege aussortiert.")


if __name__ == "__main__":
    main()

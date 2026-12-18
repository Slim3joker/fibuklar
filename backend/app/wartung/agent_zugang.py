"""Agent-Zugaenge anlegen, auflisten, widerrufen (Migration 0041).

Es gibt dafuer bewusst keine Seite in der Oberflaeche und keine Route: Ein
Token stellt aus, wer an der Maschine sitzt, auf der fibuklar laeuft.

DER ABLAUF

    Anlegen — das Token geht GENAU EINMAL auf stdout, sonst nichts:
        python app/wartung/agent_zugang.py anlegen \\
            --benutzer <E-Mail des Benutzers mit Mandant> \\
            --bezeichnung "Beleg-Bot" \\
            --rechte BELEG_ANLEGEN,VORSCHLAG_SCHREIBEN --tage 90

    Kennung, Mandant und Ablauf stehen auf stderr. So laesst sich stdout
    direkt in eine Datei umleiten, und das Token erscheint weder auf der
    Konsole noch im Verlauf der Shell:
        docker exec fibuklar-backend python app/wartung/agent_zugang.py \\
            anlegen ... > /etc/fibuklar/fibuklar-agent-token
        chmod 600 /etc/fibuklar/fibuklar-agent-token

    Auflisten — ohne Token und ohne Hash:
        python app/wartung/agent_zugang.py liste

    Widerrufen — endgueltig; fuer denselben Bot danach neu anlegen:
        python app/wartung/agent_zugang.py widerrufen --id <Kennung> \\
            --grund "Token verloren"

Wie `schluessel_rotieren.py` verbindet das Werkzeug als Eigentuemerin
(`DATABASE_URL_EIGENTUEMER`, sonst `DATABASE_URL`) und liest die Umgebung,
nicht eine Datei.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Aufruf als Skript: das Wurzelverzeichnis muss in den Suchpfad, sonst findet
# Python das Paket app nicht (wie in schluessel_rotieren.py).
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services import agent_zugang as dienst  # noqa: E402


def _url() -> str:
    url = os.environ.get("DATABASE_URL_EIGENTUEMER") or os.environ.get("DATABASE_URL")
    if not url:
        raise dienst.AgentZugangFehler("DATABASE_URL_EIGENTUEMER oder DATABASE_URL fehlt.")
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def _zerleger() -> argparse.ArgumentParser:
    zerleger = argparse.ArgumentParser(
        description="Agent-Zugaenge fuer fibuklar verwalten (Token je Bot)."
    )
    befehle = zerleger.add_subparsers(dest="befehl", required=True)

    anlegen = befehle.add_parser(
        "anlegen", help="Neuen Zugang ausstellen. Das Token geht nur auf stdout."
    )
    anlegen.add_argument("--benutzer", required=True, help="E-Mail des ausstellenden Benutzers")
    anlegen.add_argument("--bezeichnung", required=True, help='z. B. "Beleg-Bot"')
    anlegen.add_argument(
        "--rechte",
        required=True,
        help="Kommagetrennt: " + ",".join(dienst.RECHTE),
    )
    anlegen.add_argument(
        "--tage",
        type=int,
        default=dienst.TAGE_VORGABE,
        help=f"Laufzeit in Tagen (Vorgabe {dienst.TAGE_VORGABE}, "
        f"hoechstens {dienst.TAGE_HOECHSTENS})",
    )

    befehle.add_parser("liste", help="Alle Zugaenge mit Stand, ohne Token.")

    widerrufen = befehle.add_parser("widerrufen", help="Zugang endgueltig widerrufen.")
    widerrufen.add_argument("--id", required=True, help="Kennung aus `liste`")
    widerrufen.add_argument("--grund", required=True, help="Warum")
    return zerleger


def main(argv: list[str] | None = None) -> None:
    args = _zerleger().parse_args(argv)
    try:
        motor = create_engine(_url(), future=True)
    except dienst.AgentZugangFehler as fehler:
        print(f"Abgebrochen: {fehler}", file=sys.stderr)
        raise SystemExit(1) from fehler

    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    try:
        with Sitzung() as db:
            if args.befehl == "anlegen":
                zugang_id, roh = dienst.anlegen(
                    db,
                    benutzer_email=args.benutzer,
                    bezeichnung=args.bezeichnung,
                    rechte=args.rechte.split(","),
                    tage=args.tage,
                )
                db.commit()
                stand = next(z for z in dienst.liste(db) if z["id"] == str(zugang_id))
                # Erst stderr, dann das Token: Wer stdout umleitet, sieht auf
                # der Konsole, WAS angelegt wurde — aber nicht das Token.
                print(
                    f"Angelegt: {zugang_id} fuer Mandant {stand['mandant_id']}, "
                    f"Rechte {','.join(stand['rechte'])}, gueltig bis "
                    f"{stand['laeuft_ab_am']}. Das Token steht nur in der "
                    "Standardausgabe und nirgends sonst.",
                    file=sys.stderr,
                )
                print(roh)
            elif args.befehl == "liste":
                for z in dienst.liste(db):
                    print(
                        f"{z['id']}  {z['stand']:<10}  {z['bezeichnung']}  "
                        f"Mandant {z['mandant']} ({z['mandant_id']})  "
                        f"Rechte {','.join(z['rechte'])}  bis {z['laeuft_ab_am'][:10]}  "
                        f"zuletzt {(z['zuletzt_benutzt_am'] or '-')[:19]}"
                    )
            elif args.befehl == "widerrufen":
                try:
                    kennung = UUID(args.id)
                except ValueError as fehler:
                    raise dienst.AgentZugangFehler("Das ist keine gueltige Kennung.") from fehler
                dienst.widerrufen(db, kennung, args.grund)
                db.commit()
                print(f"Widerrufen: {kennung}", file=sys.stderr)
    except dienst.AgentZugangFehler as fehler:
        print(f"Abgebrochen: {fehler}", file=sys.stderr)
        raise SystemExit(1) from fehler
    finally:
        motor.dispose()


if __name__ == "__main__":
    main()

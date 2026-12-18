"""Sperren fuer Vorgaenge, die es nur einmal geben darf (AUDIT-01).

Eine Pruefung „gibt es das schon?" mit anschliessendem Schreiben ist nur dann
eine Pruefung, wenn niemand dazwischenkommt. Bei unveraenderbaren Buchungen
(§ 146 Abs. 4 AO) laesst sich das Ergebnis eines Wettlaufs hinterher nicht
mehr loeschen.

WARUM KEIN `SELECT ... FOR UPDATE`

PostgreSQL verlangt fuer jede Zeilensperre das UPDATE-Recht. Die
Anwendungsrolle hat es auf `buchung` und `beleg` absichtlich nicht (Migration
0013). Eine Transaktionssperre braucht kein Tabellenrecht und faellt mit dem
Ende der Transaktion von selbst — auch beim Absturz.

REIHENFOLGE

Wer mehrere Sperren braucht, nimmt sie in dieser Reihenfolge, sonst koennen
zwei Vorgaenge aufeinander warten: `jahresvorgang`, dann `storno`, dann
`beleg`, danach erst Zeilen (Nummernkreis, Kette).

Die Pruefung gehoert HINTER die Sperre, in eine eigene Anweisung: Bei
READ COMMITTED sieht erst sie, was der andere inzwischen festgeschrieben hat.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


def _sperren(db: Session, schluessel: str, *, geteilt: bool = False) -> None:
    funktion = "pg_advisory_xact_lock_shared" if geteilt else "pg_advisory_xact_lock"
    db.execute(text(f"SELECT {funktion}(hashtextextended(:k, 0))"), {"k": schluessel})


def jahresvorgang(db: Session, mandant_id: UUID) -> None:
    """AfA, Anlagenabgang und Abschlusspauschalen eines Mandanten nacheinander.

    Je Mandant und nicht je Jahr: Ein Abgang beruehrt auch die Folgejahre.
    """
    _sperren(db, f"jahresvorgang:{mandant_id}")


def storno(db: Session, buchung_id: UUID) -> None:
    """Je Buchung laeuft nur ein Storno zur Zeit."""
    _sperren(db, f"storno:{buchung_id}")


def beleg_benutzen(db: Session, beleg_id: UUID) -> None:
    """Haelt einen Beleg fest, waehrend eine Buchung auf ihn verweist.

    Geteilt: Mehrere Buchungen zu einem Beleg sind erlaubt und warten nicht
    aufeinander. Nur das Loeschen wartet.
    """
    _sperren(db, f"beleg:{beleg_id}", geteilt=True)


def beleg_loeschen(db: Session, beleg_id: UUID) -> None:
    """Das Gegenstueck: wartet auf laufende Buchungen und haelt neue auf."""
    _sperren(db, f"beleg:{beleg_id}")

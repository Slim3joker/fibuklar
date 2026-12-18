"""Wechselkurse — EZB-Referenzkurs je Tag, Umsatzsteuer-Umrechnungskurs je Monat.

DER ANLASS

Rechnungen in Dollar, bezahlt von einem Euro-Konto: In der Maske steht ein
Euro-Betrag, und woher der kommt, wusste bisher nur, wer ihn ausgerechnet hat.
Hakan am 14.10.2026: ein Rechner wie bei Wise, Euro zu Dollar zu einem Datum,
so genau wie möglich.

ZWEI KURSE, WEIL DAS GESETZ ZWEI KENNT

§ 16 Abs. 6 UStG: Für die Umsatzsteuer und die Vorsteuer wird mit dem
Durchschnittskurs umgerechnet, den das BMF für den Monat bekanntgibt. Den
Tageskurs darf man nur nehmen, wenn das Finanzamt es gestattet. Das BMF
veröffentlicht die Monatskurse als „Euro-Referenzkurse", offen als CSV im
Datenportal; die EZB veröffentlicht den Referenzkurs je Arbeitstag. Beide
landen hier, mit ihrer Fundstelle.

WARUM GESPEICHERT UND NICHT JEDES MAL GEFRAGT

Eine Umrechnung soll sich später nachvollziehen lassen, auch wenn die Quelle
gerade nicht erreichbar ist. Ein einmal abgerufener Kurs bleibt stehen.

Kein Mandant, keine Fremdschlüssel: Kurse gelten für alle.

Revision ID: 0040
Revises: 0039
"""
from __future__ import annotations

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE wechselkurs (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            quelle        TEXT NOT NULL CHECK (quelle IN ('EZB_TAG', 'BMF_UST_MONAT')),
            waehrung      CHAR(3) NOT NULL CHECK (waehrung ~ '^[A-Z]{3}$' AND waehrung <> 'EUR'),
            -- EZB: der Tag des Kurses. BMF: der Erste des Monats.
            stichtag      DATE NOT NULL,
            -- Einheiten der Fremdwährung für einen Euro, wie EZB und BMF notieren.
            kurs          NUMERIC(18,6) NOT NULL CHECK (kurs > 0),
            fundstelle    TEXT NOT NULL,
            abgerufen_am  TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (quelle, waehrung, stichtag),
            CHECK (quelle <> 'BMF_UST_MONAT' OR EXTRACT(DAY FROM stichtag) = 1)
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE wechselkurs IS "
        "'Wechselkurse mit Fundstelle: EZB-Referenzkurs je Arbeitstag (EZB_TAG) "
        "und Umsatzsteuer-Umrechnungskurs des BMF je Monat nach § 16 Abs. 6 UStG "
        "(BMF_UST_MONAT). Kurs = Fremdwaehrung je 1 Euro. Geladen von "
        "app/services/wechselkurse.py.'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS wechselkurs")

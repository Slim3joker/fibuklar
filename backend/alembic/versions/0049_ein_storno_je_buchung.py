"""Je Buchung hoechstens ein Storno — AUDIT-01.

DER ANLASS

`storno.stornieren` prueft „schon storniert?" und schreibt danach. Zwei
gleichzeitige Anfragen kamen beide an der Pruefung vorbei, und es entstanden
zwei Gegenbuchungen. Eine Stornobuchung laesst sich nicht stornieren: Der
zweite Satz waere auf dem vorgesehenen Weg nicht mehr zu korrigieren gewesen.

Der Dienst sperrt jetzt vor der Pruefung (`app/core/sperre.py`). Der Index hier
ist der Rueckhalt darunter, nach derselben Ueberlegung wie bei der
Unveraenderbarkeit: erzwungen von der Datenbank, nicht nur im Code.

WAS ERSETZT WIRD

`ix_buchung_storno` aus Migration 0001 war derselbe Teilindex ohne UNIQUE. Der
neue bedient dieselben Abfragen, der alte waere doppelt.

WENN ES SCHON DOPPELTE GIBT

Dann bricht die Migration mit einer lesbaren Meldung ab und aendert nichts.
Doppelte Stornos bereinigt niemand automatisch: Beide Saetze sind Teil der
Buchfuehrung.

Revision ID: 0049
Revises: 0048
"""
from __future__ import annotations

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE anzahl INTEGER;
        BEGIN
            SELECT count(*) INTO anzahl FROM (
                SELECT 1 FROM buchung WHERE stornobuchung_von_id IS NOT NULL
                 GROUP BY stornobuchung_von_id HAVING count(*) > 1
            ) doppelt;
            IF anzahl > 0 THEN
                RAISE EXCEPTION
                    'Migration 0049 abgebrochen: % Buchung(en) sind mehrfach '
                    'storniert. Das muss zuerst fachlich geklaert werden.', anzahl;
            END IF;
        END $$;
        """
    )
    op.execute("DROP INDEX ix_buchung_storno;")
    op.execute(
        "CREATE UNIQUE INDEX ux_buchung_storno ON buchung (stornobuchung_von_id)"
        " WHERE stornobuchung_von_id IS NOT NULL;"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ux_buchung_storno;")
    op.execute(
        "CREATE INDEX ix_buchung_storno ON buchung (stornobuchung_von_id)"
        " WHERE stornobuchung_von_id IS NOT NULL;"
    )

"""Konto: Herkunftsnachweis und Pruefkennzeichen

Revision ID: 0002
Revises: 0001
Create Date: 2026-08-24

Warum:
Der SKR03-Seed stammt aus der DATEV-PDF (Art.-Nr. 11174, gueltig 2026) und wird
maschinell extrahiert. Ein 40-seitiges, mehrspaltiges PDF laesst sich nicht zu
100 % fehlerfrei auslesen — bei einem Teil der Konten haengt Text der folgenden
Gruppenueberschrift an der Bezeichnung.

Statt diese Unsicherheit zu verschweigen, steht sie in den Daten:
`verifiziert = false` heisst, die Bezeichnung ist maschinell gelesen und noch
nicht von einem Menschen bestaetigt. Die Anwendung kennzeichnet solche Konten
sichtbar. Dasselbe Prinzip wie bei `steuerschluessel.verifiziert`.
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE konto
            ADD COLUMN verifiziert  BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN quelle       TEXT,
            ADD COLUMN bereich_bis  VARCHAR(10);

        COMMENT ON COLUMN konto.verifiziert IS
            'FALSE = Bezeichnung maschinell aus der DATEV-PDF gelesen, noch nicht '
            'von einem Menschen bestaetigt. Anwendung kennzeichnet das sichtbar.';
        COMMENT ON COLUMN konto.quelle IS
            'Herkunft des Eintrags, z. B. "DATEV Art.-Nr. 11174, SKR03 BilRUG, 2026".';
        COMMENT ON COLUMN konto.bereich_bis IS
            'Obergrenze eines Nummernbereichs, falls das Konto einen Bereich eroeffnet '
            '(z. B. 8400 bis 8409). NULL bei Einzelkonten.';

        -- Konten, deren Bezeichnung auffaellig lang ist, tragen mit hoher
        -- Wahrscheinlichkeit angehaengten Text aus der Layout-Extraktion.
        -- Sie sollen beim Buchen zuerst geprueft werden.
        CREATE INDEX ix_konto_unverifiziert ON konto (nummer) WHERE NOT verifiziert;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS ix_konto_unverifiziert;
        ALTER TABLE konto
            DROP COLUMN IF EXISTS bereich_bis,
            DROP COLUMN IF EXISTS quelle,
            DROP COLUMN IF EXISTS verifiziert;
        """
    )

"""Standardkonten wirklich eindeutig machen

Revision ID: 0006
Revises: 0005
Create Date: 2026-08-25

Beim zweiten Ausrollen standen 3162 statt 1581 Konten in der Datenbank — der
SKR03-Seed war vollstaendig doppelt drin.

Ursache: Die Tabelle hatte `UNIQUE (mandant_id, nummer)`. Bei den Konten aus
dem Standard-Kontenrahmen ist `mandant_id` aber NULL, und in SQL ist NULL nie
gleich NULL. Ein UNIQUE-Constraint laesst deshalb beliebig viele Zeilen mit
demselben `nummer` zu, solange `mandant_id` NULL ist — und das
`ON CONFLICT DO NOTHING` des Laders lief ins Leere, weil es nie einen Konflikt
gab.

Das ist genau die Sorte Fehler, die still bleibt: Nichts bricht, es wird nur
alles doppelt. Beim Buchen haette die Kontensuche jeden Eintrag mehrfach
angezeigt, und eine spaetere Auswertung ueber Konten haette Betraege doppelt
gezaehlt.

Behoben mit zwei getrennten partiellen Indizes: einer fuer die Standardkonten
(nummer allein muss eindeutig sein), einer fuer mandantenspezifische Konten.
Beide sind partiell, damit sie sich nicht in die Quere kommen.
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- Doppelte Standardkonten entfernen, je Nummer bleibt der aelteste Eintrag.
        DELETE FROM konto a
              USING konto b
              WHERE a.mandant_id IS NULL
                AND b.mandant_id IS NULL
                AND a.nummer = b.nummer
                AND a.ctid > b.ctid;
        """
    )
    op.execute(
        """
        ALTER TABLE konto DROP CONSTRAINT IF EXISTS konto_mandant_id_nummer_key;

        -- Standardkonten: die Nummer allein ist der Schluessel.
        CREATE UNIQUE INDEX ux_konto_standard ON konto (nummer)
            WHERE mandant_id IS NULL;

        -- Mandantenspezifische Konten: eindeutig je Mandant.
        CREATE UNIQUE INDEX ux_konto_mandant ON konto (mandant_id, nummer)
            WHERE mandant_id IS NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS ux_konto_mandant;
        DROP INDEX IF EXISTS ux_konto_standard;
        ALTER TABLE konto ADD CONSTRAINT konto_mandant_id_nummer_key
            UNIQUE (mandant_id, nummer);
        """
    )

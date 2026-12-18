"""Erklaer-Hints als Regeltabelle

Revision ID: 0005
Revises: 0004
Create Date: 2026-08-25

Der Erklaer-Hint ist laut SPEC § 1 der Hauptunterschied zu DATEV und Lexoffice:
"DATEV setzt Fachwissen voraus, Lexoffice versteckt es. FibuKlar zeigt es und
erklaert es." Der Spec-Review hat festgestellt, dass dieses Feature im gesamten
Sprint-Plan keine einzige Aufgabe hatte (Befund ARCH-04) — es waere eine App
entstanden, die ihren eigenen Kaufgrund nicht liefert.

Zwei Entscheidungen aus dem Review sind hier umgesetzt:

Der Hint ist eine REGEL, kein Freitext an der Buchung. Die urspruengliche
Spezifikation sah ein Feld `buchung.erklaer_hint TEXT` vor. Ein pro Buchung
kopierter Text ist weder pflegbar noch versionierbar: Eine Korrektur an der
Erklaerung erreicht die bereits gebuchten Vorgaenge nie, und Buchungen sind
unveraenderbar. Die Regel wird stattdessen zum Anzeigezeitpunkt aufgeloest.

Die Aufloesung ist DETERMINISTISCH und hat einen Pflicht-Fallback. Es darf nie
ein leerer Hint erscheinen — sonst wirkt genau das Feature unfertig, mit dem
das Produkt wirbt.

Rechtlicher Rahmen (SPEC § 2, StBerG § 2): Die Texte erklaeren abstrakt, wie
ein Sachverhalt zu behandeln ist. Sie sind keine Beratung im Einzelfall. Kein
Hint darf Mandantendaten als Eingabe verwenden oder eine Empfehlung zu einer
konkreten steuerlichen Gestaltung aussprechen.
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hint_regel (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),

            -- Alle match_-Spalten sind optional. NULL heisst "trifft immer zu".
            -- Je mehr Spalten gesetzt sind, desto genauer passt die Regel.
            match_steuerschluessel TEXT,
            match_konto_nr         VARCHAR(10),
            match_konto_praefix    VARCHAR(10),
            match_kontext          TEXT,

            -- Hoehere Zahl gewinnt. Damit ist die Aufloesung eindeutig, auch
            -- wenn mehrere Regeln passen.
            prioritaet          SMALLINT NOT NULL DEFAULT 100,

            hint_kurz           TEXT NOT NULL,
            hint_lang_md        TEXT,
            paragraph_referenz  TEXT,
            weiterlesen_slug    TEXT,

            gueltig_ab          DATE NOT NULL DEFAULT '2020-01-01',
            gueltig_bis         DATE,

            -- Wie bei Konten und Steuerschluesseln: Ein Text, der fachlich noch
            -- nicht gegengelesen ist, wird gekennzeichnet und nicht als
            -- gesicherte Auskunft dargestellt.
            verifiziert         BOOLEAN NOT NULL DEFAULT FALSE,
            quelle              TEXT,

            created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab)
        );

        CREATE INDEX ix_hint_schluessel ON hint_regel (match_steuerschluessel)
            WHERE match_steuerschluessel IS NOT NULL;
        CREATE INDEX ix_hint_konto ON hint_regel (match_konto_nr)
            WHERE match_konto_nr IS NOT NULL;

        COMMENT ON TABLE hint_regel IS
            'Erklaerungen zu Buchungssaetzen. Abstrakt formuliert, keine '
            'Einzelfallberatung (StBerG § 2).';
        COMMENT ON COLUMN hint_regel.prioritaet IS
            'Hoehere Zahl gewinnt. Sorgt dafuer, dass bei mehreren passenden '
            'Regeln immer genau eine ausgewaehlt wird.';
        """
    )

    # Verweis von der Position auf die tatsaechlich angezeigte Regel — fuer die
    # Nachvollziehbarkeit: Welche Erklaerung hat der Nutzer damals gesehen?
    op.execute(
        """
        ALTER TABLE buchungsposition
            ADD CONSTRAINT fk_position_hint
            FOREIGN KEY (hint_regel_id) REFERENCES hint_regel(id) ON DELETE SET NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE buchungsposition DROP CONSTRAINT IF EXISTS fk_position_hint;
        DROP TABLE IF EXISTS hint_regel;
        """
    )

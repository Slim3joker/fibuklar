"""afa_lauf wird ein Protokoll: append-only, storno-bewusst.

Aus der adversarialen Prüfung von 0010. Zwei Befunde hingen zusammen:

**Ein Storno lief ins Leere.** Wer die AfA-Buchung eines Jahres stornierte —
etwa weil das falsche Aufwandskonto gewählt war —, hatte danach einen
Widerspruch: Die BWA zeigte 0 € Abschreibung, das Anlagenverzeichnis
unverändert 400 €. Und weil `UNIQUE (anlagegut_id, jahr)` das Jahr belegt
hielt, ließ sich die korrigierte Abschreibung nicht mehr buchen. Der einzige
erlaubte Korrekturweg war damit versperrt.

**afa_lauf war die schwächere Wahrheit.** Die Buchung, die es absichert, ist
unveränderbar; die Zeile daneben ließ sich per UPDATE beliebig ändern. Damit
war die Idempotenzsicherung schwächer als das, was sie sichert.

Beides wird hier gelöst, indem afa_lauf zu dem wird, was es der Sache nach
ist: ein Protokoll dessen, was gebucht wurde. Mehrere Zeilen je Jahr sind
erlaubt — nach einem Storno kommt eine neue dazu. Was davon zählt, ergibt
sich aus dem Stornostatus der zugehörigen Buchung, genau wie überall sonst
im Projekt. Die Eindeutigkeit wandert damit aus dem Schema in die Abfrage;
das ist der Preis dafür, dass eine Korrektur überhaupt möglich bleibt.

Revision ID: 0011
Revises: 0010
"""
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Die Eindeutigkeit je Jahr faellt weg. Sie hat einen Storno unmoeglich
    # gemacht — und ein blockiertes Jahr ist schlimmer als eine doppelte
    # Zeile, die als storniert erkennbar ist.
    op.execute(
        """
        ALTER TABLE afa_lauf DROP CONSTRAINT IF EXISTS afa_lauf_anlagegut_id_jahr_key;
        CREATE INDEX IF NOT EXISTS ix_afa_lauf_anlagegut_jahr
            ON afa_lauf (anlagegut_id, jahr);
        """
    )

    # Eine Buchung darf nur einmal protokolliert werden. Das faengt den
    # Fall ab, dass derselbe Lauf zweimal dieselbe Buchung einträgt.
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_afa_lauf_buchung
            ON afa_lauf (buchung_id);
        """
    )

    # Append-only, wie die Buchung selbst. Der Trigger aus 0001 wird
    # wiederverwendet — er meldet dieselbe Begruendung und dieselbe
    # Fundstelle, was fuer den Leser der Fehlermeldung wichtiger ist als
    # eine eigene, fast gleichlautende Funktion.
    op.execute(
        """
        CREATE TRIGGER trg_afa_lauf_unveraenderbar
            BEFORE UPDATE OR DELETE ON afa_lauf
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar();
        """
    )

    op.execute(
        """
        COMMENT ON TABLE afa_lauf IS
            'Protokoll der gebuchten Abschreibungen. Append-only. Mehrere '
            'Zeilen je (Anlagegut, Jahr) sind zulaessig; wirksam ist nur, '
            'was nicht storniert ist. Die Abfrage entscheidet, nicht das '
            'Schema — siehe Migration 0011.';
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_afa_lauf_unveraenderbar ON afa_lauf;")
    op.execute("DROP INDEX IF EXISTS ux_afa_lauf_buchung;")
    op.execute("DROP INDEX IF EXISTS ix_afa_lauf_anlagegut_jahr;")

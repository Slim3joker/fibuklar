"""Verwendete Erklaerungen duerfen nicht geloescht werden

Revision ID: 0007
Revises: 0006
Create Date: 2026-08-25

Beim Ausrollen scheiterte der Hint-Lader mit:

    GoBD-Verstoss abgewehrt: buchungsposition ist unveraenderbar
    SQL statement "UPDATE ONLY buchungsposition SET hint_regel_id = NULL ..."

Der Fremdschluessel stand auf ON DELETE SET NULL. Beim Loeschen einer
Hint-Regel versucht PostgreSQL daraufhin ein UPDATE auf buchungsposition — und
der Unveraenderbarkeits-Trigger weist es ab. Voellig zu Recht: Eine Buchung
darf sich nicht aendern, auch nicht als Nebenwirkung einer Kaskade.

Der Fehler lag nicht am Trigger, sondern am Fremdschluessel. Fachlich ist die
Sache eindeutig: Die Regel-ID steht an der Position, damit spaeter
nachvollziehbar ist, WELCHE Erklaerung der Nutzer beim Buchen gesehen hat. Wird
sie geloescht, ist genau diese Nachvollziehbarkeit weg.

Deshalb ON DELETE RESTRICT: Der Versuch scheitert mit einer klaren Meldung,
statt still Buchungsdaten anzutasten. Nicht mehr gueltige Erklaerungen werden
ueber gueltig_bis beendet, nicht geloescht — wie Steuersaetze und
Kontenbezeichnungen auch.
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE buchungsposition DROP CONSTRAINT IF EXISTS fk_position_hint;
        ALTER TABLE buchungsposition
            ADD CONSTRAINT fk_position_hint
            FOREIGN KEY (hint_regel_id) REFERENCES hint_regel(id) ON DELETE RESTRICT;

        COMMENT ON COLUMN buchungsposition.hint_regel_id IS
            'Welche Erklaerung der Nutzer beim Buchen gesehen hat. ON DELETE '
            'RESTRICT: verwendete Regeln werden ueber gueltig_bis beendet, nie '
            'geloescht — sonst geht die Nachvollziehbarkeit verloren.';
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE buchungsposition DROP CONSTRAINT IF EXISTS fk_position_hint;
        ALTER TABLE buchungsposition
            ADD CONSTRAINT fk_position_hint
            FOREIGN KEY (hint_regel_id) REFERENCES hint_regel(id) ON DELETE SET NULL;
        """
    )

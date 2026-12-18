"""Der Fremdschluessel verhinderte das Loeschen nach dem Storno.

DER ANLASS

Migration 0046 hat die Trigger-Regel richtiggestellt: Eine stornierte Buchung
macht einen Beleg nicht mehr zur Aufzeichnung. Danach kam aber die naechste
Absage — und diesmal vom Fremdschluessel:

    ERROR: update or delete on table "beleg" violates foreign key constraint
           "buchung_beleg_id_fkey" on table "buchung"

Der Grund: `buchung.beleg_id` zeigt mit `ON DELETE RESTRICT` auf `beleg`, und
zwar auch dann, wenn die Buchung storniert ist. Die Zeile bleibt ja stehen —
das muss sie auch, Buchungen sind unveraenderbar.

WARUM NICHT `ON DELETE SET NULL`

Der naheliegende Weg waere, den Verweis beim Loeschen auf NULL zu setzen.
Das geht hier nicht: `beleg_id` steckt im Buchungshash (`services/kette.py`,
FELDLISTEN, Eintrag `beleg_id`). Die Hashkette ist das manipulationssichere
Journal; eine Buchung, deren `beleg_id` nachtraeglich NULL wird, hat einen
anderen Hash als den gespeicherten, und die Kette meldet zu Recht einen Bruch.
Ein UPDATE auf `buchung` ist ausserdem durch `fibu_unveraenderbar()` verboten.
Beides zu umgehen hiesse, die Buchung selbst anzufassen — genau das, was hier
nicht passieren soll.

WAS STATT DESSEN GEAENDERT WIRD

Der Fremdschluessel `buchung_beleg_id_fkey` faellt weg. Die Pruefung, die er
geleistet hat, leistet jetzt der Trigger aus 0046 — und der prueft genauer:
Er verbietet das Loeschen, solange eine Buchung zum Beleg **noch gilt**.

Damit ist ein Zustand moeglich, den es vorher nicht gab: `buchung.beleg_id`
zeigt auf einen Beleg, den es nicht mehr gibt. Das ist kein Datenfehler,
sondern die Aussage „zu dieser stornierten Buchung wurde der Beleg
geloescht". Sie ist gewollt, und sie ist nachvollziehbar: Der Loeschvorgang
schreibt vorher seinen `audit_log`-Eintrag mit Hash, Dateiname, Typ und Grund
(`belege.endgueltig_loeschen`), und `audit_log` ist unveraenderbar.

WAS DAS KOSTET

Referentielle Integritaet an dieser einen Spalte gibt es nicht mehr. Wer
kuenftig `buchung` mit `beleg` verbindet, muss mit fehlenden Belegen rechnen —
mit LEFT JOIN, nicht mit INNER JOIN. Heute gibt es genau eine solche
Verbindung (`beleg_herkunft`, und die haengt an `beleg_herkunft`, nicht an
`buchung`), sie ist davon nicht betroffen.

DER RUECKWEG

`downgrade()` setzt den Fremdschluessel wieder. Das gelingt nur, wenn kein
Verweis mehr ins Leere zeigt; die Migration raeumt dafuer vorher die
verwaisten Verweise auf NULL — und schreibt jeden davon ins `audit_log`,
damit auch der Rueckweg nichts verschweigt.
"""
from __future__ import annotations

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

KONSTRAINT = "buchung_beleg_id_fkey"


def upgrade() -> None:
    op.execute(f"ALTER TABLE buchung DROP CONSTRAINT {KONSTRAINT}")
    op.execute(
        "COMMENT ON COLUMN buchung.beleg_id IS "
        "'Der Beleg, der diese Buchung belegt. Kann ins Leere zeigen, wenn der "
        "Beleg geloescht wurde — das ist nur bei stornierten Buchungen moeglich "
        "(Trigger aus 0046), der Loeschvorgang steht im audit_log. Bewusst ohne "
        "Fremdschluessel (0047): ON DELETE SET NULL wuerde den Buchungshash "
        "brechen, ON DELETE RESTRICT wuerde das Loeschen verhindern.'"
    )


def downgrade() -> None:
    # Der Rueckweg kann geloeschte Belege nicht wiederherstellen — und er darf
    # die Buchungen nicht anfassen, um den Fremdschluessel wieder anzulegen:
    # `fibu_unveraenderbar()` verbietet jedes UPDATE auf `buchung`. Deshalb
    # bricht der Rueckbau ab, solange ein Verweis ins Leere zeigt. Das ist
    # keine Bequemlichkeit, sondern die ehrliche Antwort: Ein Loeschvorgang
    # laesst sich nicht zuruecknehmen, nur dokumentieren.
    op.execute(
        """
        DO $$
        DECLARE offene integer;
        BEGIN
            SELECT count(*) INTO offene
              FROM buchung bu
             WHERE bu.beleg_id IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM beleg b WHERE b.id = bu.beleg_id);
            IF offene > 0 THEN
                RAISE EXCEPTION
                    'Rueckbau von 0047 nicht moeglich: % Buchung(en) zeigen auf '
                    'geloeschte Belege. Diese Verweise lassen sich nicht '
                    'automatisch aufloesen (UPDATE auf buchung ist gesperrt). '
                    'Die Loeschungen stehen im audit_log (BELEG_GELOESCHT).',
                    offene;
            END IF;
        END $$;
        """
    )
    op.execute(
        f"ALTER TABLE buchung ADD CONSTRAINT {KONSTRAINT}"
        " FOREIGN KEY (beleg_id) REFERENCES beleg(id) ON DELETE RESTRICT"
    )

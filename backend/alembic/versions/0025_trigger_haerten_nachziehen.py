"""Drei Trigger standen auf ORIGIN — die Haertung aus 0013 war lueckenhaft.

DER BEFUND

Migration 0013 hat die Unveraenderbarkeit gegen ihren gefaehrlichsten
Umgehungsweg abgesichert: Ein Trigger steht standardmaessig auf ORIGIN und
feuert dann nur in gewoehnlichen Sitzungen. Ein

    SET session_replication_role = replica;

hebt ihn auf — ein Einzeiler, kein Eingriff ins Schema, nichts, was in einem
Audit-Log auffiele. `ENABLE ALWAYS` schliesst das.

Nachgesehen im laufenden Betrieb standen drei Trigger trotzdem auf ORIGIN:

    abschlussbuchung   trg_abschlussbuchung_unveraenderbar   (0022)
    bewirtung          trg_bewirtung_unveraenderbar          (0024)
    geschenk           trg_geschenk_unveraenderbar           (0024)

Alle drei tragen Aufzeichnungen, die § 146 Abs. 4 AO unveraenderbar verlangt.
Bei `bewirtung` und `geschenk` kommt § 4 Abs. 7 EStG hinzu: Die getrennte
Aufzeichnung ist die Voraussetzung des Abzugs. Eine nachtraeglich aenderbare
Aufzeichnung ist keine.

Der Rechteentzug greift bei allen dreien (nur INSERT und SELECT fuer die
Anwendungsrolle, nachgesehen in `information_schema.table_privileges`). Es
fehlte also nicht der Riegel, sondern der zweite Riegel — der gegen den, der
die Tabelle besitzt oder sich die Replikationsrolle setzen kann.

WARUM ES DREIMAL PASSIEREN KONNTE

0021 macht es vor und begruendet es im Kommentar. 0022, 0023 und 0024 haben
den Schritt weggelassen. Der Test, der das haette fangen muessen,
`tests/test_unveraenderbarkeit.py`, fuehrt seine Erwartung als handgepflegte
Liste auf dem Stand von 0013 — er hat die neuen Tabellen nie angesehen.

Das ist dasselbe Muster, das dieses Projekt schon viermal protokolliert hat:
zwei Kopien derselben Sache laufen auseinander. Die Antwort war jedes Mal,
nicht die Kopien anzugleichen, sondern die zweite Kopie abzuschaffen. Hier
heisst das: Der Test liest den Katalog, statt eine Liste zu pflegen. Das
geschieht in derselben Aenderung wie diese Migration; ohne den Test waere sie
eine Reparatur, die beim naechsten Mal wieder noetig wird.

WARUM DIE NACHPRUEFUNG AM ENDE STEHT

Die drei Namen oben sind der Stand bei Abfassung. Die Nachpruefung nennt
stattdessen JEDEN Trigger auf `fibu_unveraenderbar()`, der danach noch auf
ORIGIN steht, und bricht ab. Damit heilt diese Migration auch einen Fall, den
sie nicht kennt — und faellt auf, statt still das Falsche zu tun.
"""
from __future__ import annotations

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


# Die drei Trigger, die beim Schreiben dieser Migration auf ORIGIN standen.
# Explizit genannt, damit nachlesbar bleibt, was sie repariert hat.
NACHZUZIEHEN = [
    ("abschlussbuchung", "trg_abschlussbuchung_unveraenderbar"),
    ("bewirtung", "trg_bewirtung_unveraenderbar"),
    ("geschenk", "trg_geschenk_unveraenderbar"),
]


def upgrade() -> None:
    # Jede Tabelle einzeln und nur, wenn es sie gibt: Eine Installation, die
    # 0024 uebersprungen haette, soll hier nicht scheitern.
    for tabelle, trigger in NACHZUZIEHEN:
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_trigger t
                      JOIN pg_class c ON c.oid = t.tgrelid
                     WHERE c.relname = '{tabelle}' AND t.tgname = '{trigger}'
                ) THEN
                    ALTER TABLE {tabelle} ENABLE ALWAYS TRIGGER {trigger};
                END IF;
            END
            $$;
            """
        )

    # Nachpruefung: Kein Trigger auf fibu_unveraenderbar() darf danach noch
    # auf ORIGIN stehen — auch keiner, den die Liste oben nicht kennt.
    op.execute(
        """
        DO $$
        DECLARE offen text;
        BEGIN
            SELECT string_agg(c.relname || '.' || t.tgname, ', ' ORDER BY c.relname)
              INTO offen
              FROM pg_trigger t
              JOIN pg_class c ON c.oid = t.tgrelid
              JOIN pg_proc p ON p.oid = t.tgfoid
             WHERE NOT t.tgisinternal
               AND p.proname = 'fibu_unveraenderbar'
               AND t.tgenabled <> 'A';
            IF offen IS NOT NULL THEN
                RAISE EXCEPTION
                    'Diese Unveraenderbarkeits-Trigger stehen weiterhin nicht '
                    'auf ALWAYS und waeren mit SET session_replication_role = '
                    'replica zu umgehen: %', offen;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    # Zurueck auf ORIGIN, symmetrisch zum Aufwaertsweg. Der Rueckweg stellt
    # den schwaecheren Zustand wieder her — das ist der Sinn eines Downgrades
    # und ausdruecklich nicht die empfohlene Betriebsart.
    for tabelle, trigger in NACHZUZIEHEN:
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_trigger t
                      JOIN pg_class c ON c.oid = t.tgrelid
                     WHERE c.relname = '{tabelle}' AND t.tgname = '{trigger}'
                ) THEN
                    ALTER TABLE {tabelle} ENABLE TRIGGER {trigger};
                END IF;
            END
            $$;
            """
        )

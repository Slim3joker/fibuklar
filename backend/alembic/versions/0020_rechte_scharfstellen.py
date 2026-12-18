"""B-08: die Rolle `fibuklar_app` scharfstellen.

WAS BISHER FEHLTE

Migration 0013 hat die Gruppenrolle `fibuklar_app` angelegt und richtig belegt:
SELECT und INSERT ueberall, UPDATE und DELETE ueberall ausser auf den fuenf
Tabellen mit Unveraenderbarkeits-Trigger. Nachgezaehlt am 06.09.2026 gegen die
Entwicklungsdatenbank — alle 33 Tabellen tragen die Rechte, auch die, die erst
in 0014 bis 0019 entstanden sind; die `ALTER DEFAULT PRIVILEGES` aus 0013 haben
gegriffen.

Nur: Die Rolle hatte **kein einziges Mitglied**. Die Anwendung verband als
`fibuklar`, und der ist auf diesem Cluster Superuser. Ein Superuser uebergeht
jede Rechtepruefung — `has_table_privilege('fibuklar','buchung','UPDATE')` gibt
`true` zurueck, obwohl kein GRANT existiert. Die Rolle war vorhanden, richtig
belegt und wirkungslos. 0013 hat genau das vorhergesehen und in den Docstring
geschrieben.

WAS DIESE MIGRATION TUT — UND WAS NICHT

Sie legt **keinen** Login-Benutzer an. Ein Passwort in einer Migration landet
im Git-Verlauf, und dort bekommt man es nicht wieder heraus. Das Anlegen bleibt
ein Betriebsschritt und steht in `backend/.env.example`.

Sie schliesst zwei Luecken, die beim Nachzaehlen aufgefallen sind:

1. `alembic_version` trug SELECT, INSERT, UPDATE und DELETE fuer die
   Anwendungsrolle. Das ist das Verzeichnis der ausgefuehrten Migrationen. Die
   Anwendung liest es nicht und schreibt es nicht; nur Alembic tut das, und
   Alembic laeuft als Eigentuemer. Eine Anwendung, die ihren eigenen
   Schemastand umschreiben kann, kann eine Migration als ausgefuehrt
   markieren, die nie lief — der Rechteentzug kostet nichts und nimmt das weg.

2. Die REVOKEs auf den fuenf unveraenderbaren Tabellen werden wiederholt. Sie
   stehen heute richtig. Aber `ALTER DEFAULT PRIVILEGES` aus 0013 vergibt auf
   *jeder* kuenftigen Tabelle UPDATE und DELETE, und die Vorgabe kennt den
   Unterschied zwischen einer gewoehnlichen und einer unveraenderbaren Tabelle
   nicht. Wer die Rechte irgendwann per `GRANT ... ON ALL TABLES` auffrischt,
   hebt die Ausnahme versehentlich auf. Die Wiederholung ist billig; der
   eigentliche Waechter dagegen ist `tests/test_rechte.py`, der jede Tabelle
   mit Unveraenderbarkeits-Trigger daraufhin prueft.

WARUM DAS ZAEHLT

Die Unveraenderbarkeit (§ 146 Abs. 4 AO) ruht bisher allein auf den Triggern.
Die sind gut — `ENABLE ALWAYS` seit 0013, also auch im Replikationsmodus und
auch fuer einen Superuser. Aber wer eine Tabelle besitzt, darf ihren Trigger
loeschen. Solange die Anwendung als Eigentuemerin verbindet, ist die Sperre
eine Vereinbarung mit sich selbst. Erst ein Verbindungsbenutzer ohne Eigentum
macht daraus einen Riegel, den die Anwendung selbst dann nicht oeffnen kann,
wenn ihr Code es versucht.

Revision ID: 0020
Revises: 0019
"""
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"

# Dieselbe Liste wie in 0013. Bewusst als Aufzaehlung und nicht aus
# `pg_trigger` erzeugt: Eine Migration soll bei jedem Lauf dasselbe tun, auch
# wenn sich der Datenbestand unterscheidet.
UNVERAENDERBAR = ["buchung", "buchungsposition", "beleg", "audit_log", "afa_lauf"]


def upgrade() -> None:
    # Ohne die Rolle laeuft die Migration durch, statt zu scheitern: Auf einem
    # frisch aufgesetzten Cluster hat 0013 sie eben erst angelegt, auf einem
    # fremden koennte sie fehlen. Ein REVOKE gegen eine nicht existierende
    # Rolle ist ein harter Fehler, deshalb die Abfrage.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                RAISE NOTICE 'Rolle {ROLLE} fehlt — 0020 uebersprungen.';
                RETURN;
            END IF;

            REVOKE ALL ON alembic_version FROM {ROLLE};

            REVOKE UPDATE, DELETE ON buchung FROM {ROLLE};
            REVOKE UPDATE, DELETE ON buchungsposition FROM {ROLLE};
            REVOKE UPDATE, DELETE ON beleg FROM {ROLLE};
            REVOKE UPDATE, DELETE ON audit_log FROM {ROLLE};
            REVOKE UPDATE, DELETE ON afa_lauf FROM {ROLLE};
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                RETURN;
            END IF;
            GRANT SELECT, INSERT, UPDATE, DELETE ON alembic_version TO {ROLLE};
            -- Die REVOKEs auf den unveraenderbaren Tabellen werden NICHT
            -- zurueckgenommen: Sie stammen aus 0013, nicht aus dieser
            -- Migration. Wer sie loswerden will, geht auf 0012 zurueck.
        END
        $$;
        """
    )

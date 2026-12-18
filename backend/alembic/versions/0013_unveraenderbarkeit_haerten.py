"""Unveraenderbarkeit haerten: ENABLE ALWAYS und eine eingeschraenkte Rolle.

Die Trigger aus 0001 greifen im Normalbetrieb, und die Tests belegen das. Sie
waren aber abschaltbar, ohne sie anzufassen:

    SET session_replication_role = replica;
    UPDATE buchung SET buchungstext = '...' WHERE id = ...;

ging durch. Grund: Ein Trigger steht standardmaessig auf ORIGIN (`tgenabled =
'O'`) und feuert dann nur bei gewoehnlichen Sitzungen, nicht im
Replikationsmodus. Das Compliance-Versprechen gegenueber einer Pruefer:in
lautet aber „unveraenderbar" (§ 146 Abs. 4 AO, GoBD Rz. 107 ff.) und nicht
„unveraenderbar, solange sich niemand Muehe gibt". `ENABLE ALWAYS` laesst den
Trigger in jedem Modus feuern — auch fuer einen Superuser.

Der zweite Teil ist die Rolle. Die Anwendung verbindet bisher als
Eigentuemerin der Tabellen, und die ist auf diesem Cluster zugleich Superuser;
ein `REVOKE` laeuft damit vollstaendig ins Leere, weil ein Superuser jede
Rechtepruefung uebergeht. Diese Migration legt deshalb die Rolle `fibuklar_app`
an: eine reine Gruppenrolle ohne Anmeldung, die genau die Rechte traegt, die
die Anwendung braucht — und auf den unveraenderbaren Tabellen kein UPDATE und
kein DELETE.

**Wirksam wird der zweite Teil erst, wenn die Anwendung als Mitglied dieser
Rolle verbindet statt als Eigentuemerin.** Das ist ein Betriebsschritt und
steht in `backend/.env.example`. Bis dahin ist die Rolle vorhanden und richtig
belegt, aber unbenutzt — was hier ausdruecklich festgehalten wird, damit die
naechste Leserin sie nicht fuer aktiv haelt. Genau dieses Muster (Struktur da,
Wirkung nicht) hat der Stand-Bericht im Projekt schon zweimal gefunden.

Warum die Rolle trotzdem jetzt entsteht: Sie ist der Ort, an dem steht, was
die Anwendung darf. Ohne sie muesste man das beim Umstellen erst herleiten —
und dann rateweise, unter Zeitdruck, im Betrieb.

Der Rechteentzug umfasst alle fuenf Tabellen mit Unveraenderbarkeits-Trigger,
nicht nur `buchung` und `buchungsposition`. Der Anwendungscode fasst keine
davon je mit UPDATE oder DELETE an — das ist geprueft, nicht angenommen.

Revision ID: 0013
Revises: 0012
"""
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


# Tabelle und Trigger. Auch `trg_buchung_ausgeglichen` gehoert dazu: Soll
# gleich Haben (§ 238 HGB) ist keine Formalie, die im Replikationsmodus
# entfallen darf.
TRIGGER = [
    ("afa_lauf", "trg_afa_lauf_unveraenderbar"),
    ("audit_log", "trg_audit_unveraenderbar"),
    ("beleg", "trg_beleg_unveraenderbar"),
    ("buchung", "trg_buchung_unveraenderbar"),
    ("buchungsposition", "trg_position_unveraenderbar"),
    ("buchungsposition", "trg_buchung_ausgeglichen"),
]

# Tabellen, auf denen die Anwendungsrolle nicht aendern und nicht loeschen darf.
UNVERAENDERBAR = ["buchung", "buchungsposition", "beleg", "audit_log", "afa_lauf"]

ROLLE = "fibuklar_app"


def upgrade() -> None:
    for tabelle, trigger in TRIGGER:
        op.execute(f"ALTER TABLE {tabelle} ENABLE ALWAYS TRIGGER {trigger};")

    # Idempotent, weil Rollen clusterweit sind: Auf einem Cluster mit mehreren
    # Datenbanken kann die Rolle schon existieren.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                CREATE ROLE {ROLLE} NOLOGIN;
            END IF;
        END
        $$;
        """
    )
    op.execute(f"COMMENT ON ROLE {ROLLE} IS "
               "'Rechte der Anwendung. Kein UPDATE/DELETE auf den unveraenderbaren "
               "Tabellen. Anmeldung erfolgt ueber einen eigenen Login-Benutzer, der "
               "Mitglied dieser Rolle ist.';")

    op.execute(f"GRANT USAGE ON SCHEMA public TO {ROLLE};")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {ROLLE};"
    )
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {ROLLE};")

    # Kuenftige Tabellen bekommen dieselben Rechte automatisch. Wichtig dabei:
    # Eine neue Tabelle mit Unveraenderbarkeits-Trigger braucht ihren eigenen
    # REVOKE — die Vorgabe hier kennt den Unterschied nicht.
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {ROLLE};"
    )

    for tabelle in UNVERAENDERBAR:
        op.execute(f"REVOKE UPDATE, DELETE ON {tabelle} FROM {ROLLE};")


def downgrade() -> None:
    # Schlaegt fehl, solange ein Login-Benutzer Mitglied der Rolle ist — und
    # das ist richtig so: Die Rolle zu entfernen, waehrend die Anwendung ueber
    # sie verbindet, wuerde den Betrieb anhalten. Erst die Mitgliedschaft
    # aufloesen und die Verbindung umstellen, dann herabstufen.
    for tabelle in UNVERAENDERBAR:
        op.execute(f"GRANT UPDATE, DELETE ON {tabelle} TO {ROLLE};")
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {ROLLE};"
    )
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {ROLLE};")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {ROLLE};")
    op.execute(f"REVOKE ALL ON SCHEMA public FROM {ROLLE};")
    op.execute(f"DROP ROLE IF EXISTS {ROLLE};")

    for tabelle, trigger in TRIGGER:
        op.execute(f"ALTER TABLE {tabelle} ENABLE TRIGGER {trigger};")

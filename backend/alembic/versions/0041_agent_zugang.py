"""Agent-Zugang und Belegherkunft — fibuklar fuer einen Beleg-Bot oeffnen.

DER ANLASS

Belege sollen ohne Handarbeit hereinkommen: Gmail und Scans landen in
Paperless, ein Transport-Job holt sie dort ab und liefert sie an fibuklar
(Plan Block C/D). Bis hierher kannte fibuklar nur die Anmeldung per Sitzung
mit Pflicht-2FA — fuer ein Programm ohne Mensch davor ist das kein Weg.

WAS DIESE MIGRATION ANLEGT

`agent_zugang` — ein Token je Bot, gebunden an genau einen Mandanten.

    Gespeichert wird nur der SHA-256 des Tokens (wie `sitzung.token_hash`,
    SECURITY.md § 2). Ein Datenbankleck ergibt damit keinen nutzbaren
    Zugang. Rechte sind eine abschliessende Liste: BELEG_ANLEGEN und
    VORSCHLAG_SCHREIBEN. Buchen, Freigeben, Stornieren und Loeschen gibt es
    als Recht nicht — ein Bot-Zugang soll das strukturell nicht koennen,
    nicht nur nach Vereinbarung.

    Widerrufen statt loeschen. Der `audit_log` verweist auf den Zugang;
    ein geloeschter Zugang waere von einem nie ausgestellten nicht mehr zu
    unterscheiden. Der Trigger `fibu_agent_zugang_schuetzen()` verbietet
    deshalb DELETE ganz und laesst beim UPDATE nur zwei Dinge zu: die letzte
    Benutzung fortschreiben und einmal widerrufen. Ein widerrufener Zugang
    bleibt widerrufen. Die Rechte der Anwendungsrolle sagen dasselbe
    (kein DELETE, UPDATE nur auf den drei Spalten) — zwei Riegel, weil die
    Produktivinstanz heute als Superuser verbindet und dort nur der Trigger
    greift.

`beleg_herkunft` — woher ein Beleg kam: Quelle, Kennung bei der Quelle,
Paperless-ID, Eingangszeitpunkt. Grundlage § 145 Abs. 1 S. 2 AO: Die
Geschaeftsvorfaelle muessen sich in ihrer Entstehung und Abwicklung
verfolgen lassen — fuer einen Beleg, den kein Mensch hochgeladen hat, ist
der Weg herein ein Teil davon.

    `beleg` selbst ist unveraenderbar (0001, 0029) und hat keine Spalten
    dafuer; ein Beleg kann zudem auf mehreren Wegen kommen (dieselbe PDF als
    Mail-Anhang und als Scan). Deshalb eine eigene Tabelle, eine Zeile je
    Weg. Kein UPDATE (fibu_kein_update aus 0029), aber ON DELETE CASCADE:
    Das Loeschen eines Fehluploads (0029) muss weiter gehen. Dass er da war
    und woher, steht danach im `audit_log`.

WARUM DIE NAMEN DEUTSCH SIND

Der Plan sprach von `source`, `source_ref`, `received_at` und einem eigenen
`source_hash`. fibuklar/CLAUDE.md verlangt deutsche Fachbegriffe, und den
Datei-Hash gibt es schon: `beleg.datei_hash` (SHA-256, eindeutig je
Mandant). Ein zweiter Hash waere eine zweite Wahrheit. Protokolliert in
docs/KORREKTUREN.md (AGENT-01).

Ein Statement je op.execute — siehe Migration 0022.

Revision ID: 0041
Revises: 0040
"""
from __future__ import annotations

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"

# Was sich an einem Agent-Zugang aendern darf. Alles andere ist seine
# Identitaet und bleibt, wie es beim Anlegen war.
_SCHUTZ_FUNKTION = """
    CREATE OR REPLACE FUNCTION fibu_agent_zugang_schuetzen() RETURNS TRIGGER AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION
                'Ein Agent-Zugang wird widerrufen, nicht geloescht. Das '
                'Protokoll verweist auf ihn; ohne ihn waere nicht mehr zu '
                'erkennen, wer einen Beleg eingeliefert hat.'
            USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF OLD.widerrufen_am IS NOT NULL THEN
            RAISE EXCEPTION
                'Dieser Agent-Zugang ist widerrufen und bleibt es. Fuer einen '
                'neuen Bot einen neuen Zugang anlegen.'
            USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF (NEW.id, NEW.mandant_id, NEW.angelegt_von, NEW.bezeichnung,
            NEW.token_hash, NEW.rechte, NEW.erstellt_am, NEW.laeuft_ab_am)
           IS DISTINCT FROM
           (OLD.id, OLD.mandant_id, OLD.angelegt_von, OLD.bezeichnung,
            OLD.token_hash, OLD.rechte, OLD.erstellt_am, OLD.laeuft_ab_am) THEN
            RAISE EXCEPTION
                'An einem Agent-Zugang aendern sich nur die letzte Benutzung '
                'und der Widerruf. Andere Rechte, ein anderer Mandant oder '
                'eine laengere Laufzeit brauchen einen neuen Zugang.'
            USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    # ------------------------------------------------------------------
    # agent_zugang
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE agent_zugang (
            id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id         UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            -- Wer den Zugang ausgestellt hat. Von ihm kommt der Mandant, und
            -- seine Kennung steht an den Belegen, die der Bot einliefert
            -- (beleg.created_by).
            angelegt_von       UUID NOT NULL REFERENCES benutzer(id) ON DELETE RESTRICT,
            bezeichnung        TEXT NOT NULL CHECK (length(btrim(bezeichnung)) > 0),
            -- Nur der Hash. Der Rohtoken erscheint genau einmal, beim Anlegen.
            token_hash         CHAR(64) NOT NULL UNIQUE,
            rechte             TEXT[] NOT NULL CHECK (
                                   cardinality(rechte) > 0
                                   AND rechte <@ ARRAY['BELEG_ANLEGEN',
                                                       'VORSCHLAG_SCHREIBEN']::text[]
                               ),
            erstellt_am        TIMESTAMPTZ NOT NULL DEFAULT now(),
            laeuft_ab_am       TIMESTAMPTZ NOT NULL,
            zuletzt_benutzt_am TIMESTAMPTZ,
            widerrufen_am      TIMESTAMPTZ,
            widerrufen_grund   TEXT,
            CHECK (laeuft_ab_am > erstellt_am),
            -- Ein Widerruf ohne Grund ist in drei Monaten nicht mehr erklaerbar.
            CHECK (widerrufen_am IS NULL
                   OR length(btrim(coalesce(widerrufen_grund, ''))) > 0)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_agent_zugang_mandant ON agent_zugang (mandant_id)"
    )
    op.execute(
        "COMMENT ON TABLE agent_zugang IS "
        "'Token fuer einen Bot (Beleg-Transport, Vorschlaege), je Mandant. Nur "
        "der SHA-256 des Tokens steht hier (SECURITY.md § 2). Rechte "
        "abschliessend: BELEG_ANLEGEN, VORSCHLAG_SCHREIBEN — nie buchen, "
        "freigeben, stornieren, loeschen. Widerrufen statt loeschen; das "
        "audit_log verweist auf die Zeile.'"
    )
    op.execute(_SCHUTZ_FUNKTION)
    op.execute(
        "CREATE TRIGGER trg_agent_zugang_schuetzen"
        " BEFORE UPDATE OR DELETE ON agent_zugang"
        " FOR EACH ROW EXECUTE FUNCTION fibu_agent_zugang_schuetzen()"
    )
    # ENABLE ALWAYS — der Fallstrick aus S0.3: ENABLE setzt auf ORIGIN zurueck
    # und macht den Trigger per `session_replication_role = replica` umgehbar.
    op.execute(
        "ALTER TABLE agent_zugang ENABLE ALWAYS TRIGGER trg_agent_zugang_schuetzen"
    )

    # ------------------------------------------------------------------
    # beleg_herkunft
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE beleg_herkunft (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id      UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            -- CASCADE: Ein Fehlupload bleibt loeschbar (0029). Die Herkunft
            -- belegt nichts mehr, wenn der Beleg fort ist.
            beleg_id        UUID NOT NULL REFERENCES beleg(id) ON DELETE CASCADE,
            quelle          TEXT NOT NULL CHECK (quelle IN
                                ('GMAIL', 'SCAN', 'TELEGRAM', 'MIGRATION')),
            -- Kennung bei der Quelle: Message-ID, Dateiname im Scan-Ordner,
            -- `sb:<id>` beim Umzug aus dem Altweg. Kein Dokumentschluessel —
            -- dieselbe PDF kam im Altweg mit zwei Message-IDs (Befund A, 5.3).
            quelle_ref      TEXT NOT NULL CHECK (length(quelle_ref) BETWEEN 1 AND 300),
            paperless_id    INTEGER CHECK (paperless_id > 0),
            empfangen_am    TIMESTAMPTZ,
            agent_zugang_id UUID REFERENCES agent_zugang(id) ON DELETE RESTRICT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (beleg_id, quelle, quelle_ref)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_beleg_herkunft_paperless"
        " ON beleg_herkunft (mandant_id, paperless_id)"
        " WHERE paperless_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX ix_beleg_herkunft_ref"
        " ON beleg_herkunft (mandant_id, quelle, quelle_ref)"
    )
    op.execute(
        "COMMENT ON TABLE beleg_herkunft IS "
        "'Woher ein Beleg kam — eine Zeile je Weg (§ 145 Abs. 1 S. 2 AO). Kein UPDATE; "
        "faellt mit dem Beleg (Fehlupload, Migration 0029), die Spur bleibt im "
        "audit_log.'"
    )
    op.execute(
        "CREATE TRIGGER trg_beleg_herkunft_kein_update"
        " BEFORE UPDATE ON beleg_herkunft"
        " FOR EACH ROW EXECUTE FUNCTION fibu_kein_update()"
    )
    op.execute(
        "ALTER TABLE beleg_herkunft ENABLE ALWAYS TRIGGER trg_beleg_herkunft_kein_update"
    )

    # ------------------------------------------------------------------
    # Rechte der Anwendungsrolle
    #
    # `ALTER DEFAULT PRIVILEGES` aus 0013 vergibt auf jeder neuen Tabelle
    # SELECT, INSERT, UPDATE und DELETE. Hier passt das zweimal nicht:
    #   agent_zugang    kein DELETE; UPDATE nur auf die Spalten, die sich
    #                   aendern duerfen
    #   beleg_herkunft  kein UPDATE; DELETE bleibt (wie beleg, 0029)
    # Der DO-Block, weil die Rolle auf einer Installation ohne getrennte
    # Benutzer nicht existieren muss (wie in 0022 und 0030).
    # ------------------------------------------------------------------
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                RAISE NOTICE 'Rolle {ROLLE} fehlt — Rechteschritt uebersprungen.';
                RETURN;
            END IF;
            REVOKE UPDATE, DELETE ON agent_zugang FROM {ROLLE};
            GRANT UPDATE (zuletzt_benutzt_am, widerrufen_am, widerrufen_grund)
                ON agent_zugang TO {ROLLE};
            REVOKE UPDATE ON beleg_herkunft FROM {ROLLE};
        END
        $$
        """
    )


def downgrade() -> None:
    # Bewusst destruktiv und nur fuer die Entwicklung (wie 0001): Herkunft
    # und Zugaenge gehen verloren, die Belege selbst bleiben.
    op.execute("DROP TABLE IF EXISTS beleg_herkunft")
    op.execute("DROP TABLE IF EXISTS agent_zugang")
    op.execute("DROP FUNCTION IF EXISTS fibu_agent_zugang_schuetzen()")

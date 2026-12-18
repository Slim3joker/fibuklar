"""Agent-Zugang darf lesen, buchen und stornieren — wenn der Zugang es hat.

DER ANLASS

Hakan will die Buchhaltung von einem Agenten fuehren lassen: Kontoauszug
abgleichen, Privateinlagen und -entnahmen buchen, Dubletten stornieren —
ueber die Schnittstelle, ohne jede Zeile in der Oberflaeche anzuklicken
(Entscheidung des Inhabers vom 22.10.2026, docs/KORREKTUREN.md AGENT-02).
Bis hierher konnte ein Agent nur Belege einliefern und Vorschlaege ablegen
(0041, AGENT-01).

WAS SICH AENDERT

Die abschliessende Liste der Rechte in `agent_zugang.rechte` bekommt drei
Eintraege:

    LESEN       Journal, Saldenliste, Kontenblatt, offene Belege
    BUCHEN      Buchungssatz aus n Zeilen schreiben (wie die Maske)
    STORNIEREN  Gegenbuchung zu einer Buchung des eigenen Mandanten

Ein Zugang bekommt sie nur, wenn sie beim Ausstellen ausdruecklich genannt
werden. Bestehende Zugaenge behalten ihre Rechte — der Trigger aus 0041
verbietet ohnehin jede Aenderung daran.

WAS BLEIBT

Loeschen, Verwerfen, Freigeben und Abschluss gibt es weiterhin nicht. Eine
Buchung bleibt unveraenderbar (Trigger aus 0001); auch ein Agent korrigiert
nur per Storno. Jede Agent-Buchung und jedes Agent-Storno steht zusaetzlich
im `audit_log` mit der Kennung des Zugangs (§ 145 Abs. 1 S. 2 AO: Entstehung
und Abwicklung verfolgbar — dazu gehoert, wer gebucht hat).

DER INDEX

`ix_audit_agent_idempotenz` macht die Wiederholungssperre billig: Ein Agent,
der nach einem Zeitueberlauf dieselbe Buchung noch einmal schickt, bekommt
die erste zurueck statt einer zweiten (api/agent.py, `idempotenz_schluessel`).

Ein Statement je op.execute — siehe Migration 0022.

Revision ID: 0044
Revises: 0043
"""
from __future__ import annotations

from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

_ALT = "ARRAY['BELEG_ANLEGEN', 'VORSCHLAG_SCHREIBEN']::text[]"
_NEU = (
    "ARRAY['BELEG_ANLEGEN', 'VORSCHLAG_SCHREIBEN', 'LESEN', 'BUCHEN',"
    " 'STORNIEREN']::text[]"
)


def upgrade() -> None:
    op.execute("ALTER TABLE agent_zugang DROP CONSTRAINT agent_zugang_rechte_check")
    op.execute(
        "ALTER TABLE agent_zugang ADD CONSTRAINT agent_zugang_rechte_check"
        f" CHECK (cardinality(rechte) > 0 AND rechte <@ {_NEU})"
    )
    op.execute(
        "COMMENT ON TABLE agent_zugang IS "
        "'Token fuer einen Bot, je Mandant. Nur der SHA-256 des Tokens steht "
        "hier (SECURITY.md § 2). Rechte abschliessend: BELEG_ANLEGEN, "
        "VORSCHLAG_SCHREIBEN, LESEN, BUCHEN, STORNIEREN (0044, AGENT-02) — nie "
        "loeschen, verwerfen, freigeben, Abschluss. Widerrufen statt loeschen; "
        "das audit_log verweist auf die Zeile.'"
    )
    op.execute(
        "CREATE INDEX ix_audit_agent_idempotenz ON audit_log"
        " ((payload->>'agent_zugang_id'), (payload->>'idempotenz'))"
        " WHERE aktion = 'AGENT_BUCHUNG'"
    )


def downgrade() -> None:
    # Scheitert, solange ein Zugang eines der neuen Rechte traegt — mit
    # Absicht: Ein Zurueck darf einem ausgestellten Token nicht still ein
    # Recht nehmen, das in seinem Protokoll steht. Erst widerrufen reicht
    # nicht (die Zeile bleibt); solche Zugaenge muessen bewusst behandelt
    # werden.
    op.execute("DROP INDEX IF EXISTS ix_audit_agent_idempotenz")
    op.execute("ALTER TABLE agent_zugang DROP CONSTRAINT agent_zugang_rechte_check")
    op.execute(
        "ALTER TABLE agent_zugang ADD CONSTRAINT agent_zugang_rechte_check"
        f" CHECK (cardinality(rechte) > 0 AND rechte <@ {_ALT})"
    )

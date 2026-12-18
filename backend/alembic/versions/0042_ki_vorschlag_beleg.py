"""KI-Vorschlaege mit Beleg — der Vorschlagsweg fuer den Beleg-Bot.

DER ANLASS

`ki_vorschlag` (0023) kannte nur Vorschlaege aus einem Gespraech: Ein Mensch
sagt seiner KI, was er gekauft hat, die KI schlaegt einen Satz vor. Ein
Beleg-Bot schlaegt dagegen zu einem BELEG vor, der schon in fibuklar liegt.
Drei Dinge gingen dabei verloren (Befund Block A, fibuklar-konten.md § 5):

  1. Der Beleg. `beleg_id` kam erst bei der Freigabe im Rumpf mit; fehlte
     sie, entstand eine Buchung ohne Beleg — unveraenderbar und nicht mehr
     nachtraeglich zu verknuepfen (`belege.mit_buchung_verknuepfen`).
  2. Beleg- und Leistungsdatum. Die Buchung bekam `belegdatum = datum` und
     kein Leistungsdatum; bei Soll-Versteuerung zaehlt aber das
     Leistungsdatum fuer die Umsatzsteuer.
  3. Warum der Bot so buchen will: Konfidenz, Begruendung, Fundstellen.
     Ohne sie sieht der Mensch bei der Freigabe einen Satz, aber nicht,
     worauf er beruht.

WAS DIESE MIGRATION AENDERT

- `quelle` kennt zusaetzlich `AGENT`. Ein Agent-Vorschlag traegt immer
  Beleg und Zugang (CHECK) — ein Bot-Vorschlag ohne Beleg ist genau der
  Fall, den diese Migration verhindern soll.
- `beleg_id` mit ON DELETE CASCADE: Ein Fehlupload bleibt loeschbar (0029).
  Ein gebuchter Vorschlag haengt an einer Buchung, und die haelt den Beleg
  ohnehin fest.
- `konfidenz` 0 bis 100, wie `beleg_extraktion.ocr_confidence`.
- `begruendung_enc` verschluesselt: freier Text eines Modells ueber einen
  Beleg, im Zweifel personenbezogen (Art. 32 DSGVO) — dieselbe Abwaegung
  wie bei `eingabe_text_enc` (0026). `app/wartung/schluessel_rotieren.py`
  findet die Spalte ueber ihren Namen.
- `fundstellen` im Klartext: Auszuege aus dem Beleg selbst, und der steht
  als Lesart ohnehin im Klartext in `beleg_extraktion` (0021).
- Hoechstens EIN offener Vorschlag je Beleg (Teilindex). Ein zweiter Lauf
  des Bots legt keinen zweiten an.

Abweichung vom Plan: `begruendung_enc` statt `begruendung TEXT`
(docs/KORREKTUREN.md, AGENT-01; SECURITY.md § 1).

Ein Statement je op.execute — siehe Migration 0022.

Revision ID: 0042
Revises: 0041
"""
from __future__ import annotations

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE ki_vorschlag DROP CONSTRAINT ki_vorschlag_quelle_check")
    op.execute(
        "ALTER TABLE ki_vorschlag ADD CONSTRAINT ki_vorschlag_quelle_check"
        " CHECK (quelle IN ('MCP', 'OBERFLAECHE', 'AGENT'))"
    )
    op.execute(
        "ALTER TABLE ki_vorschlag ADD COLUMN beleg_id UUID"
        " REFERENCES beleg(id) ON DELETE CASCADE"
    )
    op.execute("ALTER TABLE ki_vorschlag ADD COLUMN belegdatum DATE")
    op.execute("ALTER TABLE ki_vorschlag ADD COLUMN leistungsdatum DATE")
    op.execute(
        "ALTER TABLE ki_vorschlag ADD COLUMN konfidenz SMALLINT"
        " CHECK (konfidenz BETWEEN 0 AND 100)"
    )
    op.execute("ALTER TABLE ki_vorschlag ADD COLUMN begruendung_enc BYTEA")
    op.execute(
        "ALTER TABLE ki_vorschlag ADD COLUMN fundstellen JSONB NOT NULL DEFAULT '[]'::jsonb"
        " CHECK (jsonb_typeof(fundstellen) = 'array')"
    )
    op.execute(
        "ALTER TABLE ki_vorschlag ADD COLUMN agent_zugang_id UUID"
        " REFERENCES agent_zugang(id) ON DELETE RESTRICT"
    )
    op.execute(
        "ALTER TABLE ki_vorschlag ADD CONSTRAINT ki_vorschlag_agent_mit_beleg"
        " CHECK (quelle <> 'AGENT'"
        " OR (beleg_id IS NOT NULL AND agent_zugang_id IS NOT NULL))"
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_ki_vorschlag_beleg_offen ON ki_vorschlag (beleg_id)"
        " WHERE status = 'OFFEN' AND beleg_id IS NOT NULL"
    )
    op.execute(
        "COMMENT ON COLUMN ki_vorschlag.begruendung_enc IS "
        "'Warum der Agent so buchen will, Fernet-verschluesselt (Art. 32 DSGVO, "
        "wie eingabe_text_enc).'"
    )
    op.execute(
        "COMMENT ON COLUMN ki_vorschlag.fundstellen IS "
        "'Wo auf dem Beleg der Agent seine Werte gefunden hat: "
        "[{feld, fundstelle}]. Auszuege aus dem Beleg, wie in beleg_extraktion.'"
    )


def downgrade() -> None:
    # Bewusst destruktiv und nur fuer die Entwicklung (wie 0001): Die
    # Agent-Vorschlaege passen nicht in den alten CHECK und haetten ohne ihren
    # Beleg keine Aussage mehr. Ein schon gebuchter Vorschlag verliert nur
    # seine Vorschlagszeile, die Buchung bleibt.
    op.execute("DROP INDEX IF EXISTS ux_ki_vorschlag_beleg_offen")
    op.execute("DELETE FROM ki_vorschlag WHERE quelle = 'AGENT'")
    op.execute("ALTER TABLE ki_vorschlag DROP CONSTRAINT ki_vorschlag_agent_mit_beleg")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN agent_zugang_id")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN fundstellen")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN begruendung_enc")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN konfidenz")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN leistungsdatum")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN belegdatum")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN beleg_id")
    op.execute("ALTER TABLE ki_vorschlag DROP CONSTRAINT ki_vorschlag_quelle_check")
    op.execute(
        "ALTER TABLE ki_vorschlag ADD CONSTRAINT ki_vorschlag_quelle_check"
        " CHECK (quelle IN ('MCP', 'OBERFLAECHE'))"
    )

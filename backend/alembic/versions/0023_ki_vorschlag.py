"""KI-Vorschlaege zur Freigabe (Modul ki, Slice 1).

Ein angebundenes Sprachmodell (ueber MCP, docs/KI_MCP.md) darf Buchungssaetze
vorschlagen, aber nicht buchen. Der Vorschlag wird hier abgelegt und erscheint
in der Oberflaeche unter „KI-Vorschlaege zur Freigabe". Erst wenn ein Mensch
freigibt, entsteht ueber `buchen.buchen_zeilen` eine Buchung — dieselbe Stelle
wie bei jeder anderen Buchung, kein zweiter Buchungsweg.

**Staging, keine Buchung.** Wie `bank_umsatz` (Migration 0016): Der Vorschlag
ist kein Geschaeftsvorfall, sondern eine Absicht. Er darf veraendert und
verworfen werden. Eine Buchung ist unveraenderbar (§ 146 Abs. 4 AO); haette
das Modell direkt gebucht, waere jeder Irrtum nur per Storno korrigierbar.

**Was gespeichert wird:** die Zeilen, wie sie das Modell geliefert hat (Konto,
Seite, Bruttobetrag, Steuerschluessel), der vorgerechnete Satz, die Vorbehalte
und Warnungen zum Zeitpunkt des Vorschlags, und — als Herkunft — der Text des
Nutzers, aus dem der Vorschlag entstand. Letzteres ist die einzige Stelle, an
der spaeter nachvollziehbar ist, WARUM ein Modell so gebucht sehen wollte.

**Bei der Freigabe wird neu gerechnet.** Die gespeicherte Vorschau ist eine
Momentaufnahme fuer die Anzeige; gebucht wird gegen die Stammdaten des
Freigabetags. Ein Steuerschluessel, der inzwischen abgelaufen ist, faellt so
auf statt durchzurutschen.

Ein Statement je op.execute — siehe Migration 0022.

Revision ID: 0023
Revises: 0022
"""
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE ki_vorschlag (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id      UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,

            -- Woher der Vorschlag kam. Slice 1 kennt nur MCP; ein spaeteres
            -- Chat-Fenster oder ein Beleg-Leser traegt seinen eigenen Wert.
            quelle          TEXT NOT NULL DEFAULT 'MCP'
                                CHECK (quelle IN ('MCP', 'OBERFLAECHE')),
            -- Der Text des Nutzers, aus dem das Modell den Satz gebildet hat.
            -- Optional, weil MCP-Clients ihn nicht immer mitgeben.
            eingabe_text    TEXT,

            datum           DATE NOT NULL,
            buchungstext    TEXT NOT NULL,
            -- Die Zeilen, wie sie vorgeschlagen wurden:
            -- [{konto, soll_haben, betrag, steuerschluessel}]
            zeilen          JSONB NOT NULL,
            -- Der vorgerechnete Satz (Positionen, Hint, Summen) — Momentaufnahme
            -- fuer die Anzeige, nicht die Grundlage der Buchung.
            vorschau        JSONB NOT NULL,
            vorbehalte      JSONB NOT NULL DEFAULT '[]'::jsonb,
            warnungen       JSONB NOT NULL DEFAULT '[]'::jsonb,
            ausgeglichen    BOOLEAN NOT NULL,

            status          TEXT NOT NULL DEFAULT 'OFFEN'
                                CHECK (status IN ('OFFEN', 'GEBUCHT', 'VERWORFEN')),
            buchung_id      UUID REFERENCES buchung(id) ON DELETE RESTRICT,
            verworfen_grund TEXT,
            entschieden_am  TIMESTAMPTZ,
            entschieden_von UUID,

            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),

            -- Ein gebuchter Vorschlag braucht die Buchung, jeder andere darf
            -- keine haben (wie bank_umsatz).
            CHECK (
                (status = 'GEBUCHT' AND buchung_id IS NOT NULL)
                OR (status <> 'GEBUCHT' AND buchung_id IS NULL)
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_ki_vorschlag_offen"
        " ON ki_vorschlag (mandant_id, status, created_at DESC)"
    )
    op.execute(
        """
        COMMENT ON TABLE ki_vorschlag IS
            'Von einer KI vorgeschlagener Buchungssatz — eine Absicht, kein '
            'Geschaeftsvorfall. Wird erst durch menschliche Freigabe zur '
            'Buchung (buchen.buchen_zeilen). Deshalb aenderbar, anders als '
            'buchung (§ 146 Abs. 4 AO).'
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ki_vorschlag")

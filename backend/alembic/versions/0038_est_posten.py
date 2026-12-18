"""Private Posten der Einkommensteuer — Belege, die nicht in die Buchhaltung gehoeren.

DER ANLASS

Im Belegeingang landet nicht nur Betriebliches. Das Fachbuch fuer die
Ausbildung, die Spendenquittung, die Arztrechnung: Sie sind keine
Betriebsausgaben und duerfen nicht gebucht werden — aber sie zaehlen in der
Einkommensteuererklaerung, als Werbungskosten, Sonderausgaben oder
aussergewoehnliche Belastungen. Bisher blieb fuer sie nur „Aussortieren", und
damit waren sie aus dem Blick, wenn im Januar die Erklaerung ansteht.

WAS DIESE TABELLE IST

Eine Sammlung: Posten je Veranlagungszeitraum und Ziel, wahlweise mit dem
Beleg dahinter. Sie beantwortet die Frage „wie viel Werbungskosten habe ich
2026 gesammelt, und mit welchen Belegen?".

WAS SIE AUSDRUECKLICH NICHT IST

Keine Buchung. Ein Posten beruehrt weder Konten noch Gewinn, steht nicht im
Journal und nicht in der Hashkette. Die Unveraenderbarkeit nach § 146 Abs. 4
AO gilt fuer Buchungen und Aufzeichnungen des Betriebs, nicht fuer die private
Belegsammlung. Deshalb traegt die Tabelle KEINEN Unveraenderbarkeits-Trigger:
Eine Zuordnung laesst sich zuruecknehmen.

Zurueckgenommen wird trotzdem nicht geloescht, sondern markiert
(`zurueckgenommen_am`). So bleibt nachvollziehbar, dass ein Beleg einmal
zugeordnet war, und der Beleg faellt nicht still in den Eingang zurueck, ohne
dass jemand weiss warum.

DER BELEG WIRD DADURCH ZUR AUFZEICHNUNG

`beleg_id` ist ein Fremdschluessel mit ON DELETE RESTRICT, wie die sechs
anderen Verweise auf `beleg` (Migration 0029). Solange ein Posten — auch ein
zurueckgenommener — auf einen Beleg zeigt, laesst er sich nicht loeschen.

`ziel` ist TEXT und wird im Dienst geprueft (`est_posten.ZIELE`), nicht per
CHECK: Die Liste waechst mit dem Formular, und eine Migration je neuem Ziel
waere Aufwand ohne Schutzwirkung.

Revision ID: 0038
Revises: 0037
"""
from __future__ import annotations

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE est_posten (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id           UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            veranlagungszeitraum INTEGER NOT NULL,
            ziel                 TEXT NOT NULL,
            bezeichnung          TEXT NOT NULL CHECK (length(btrim(bezeichnung)) > 0),
            betrag               NUMERIC(15,2) NOT NULL CHECK (betrag > 0),
            beleg_id             UUID REFERENCES beleg(id) ON DELETE RESTRICT,
            erfasst_am           TIMESTAMPTZ NOT NULL DEFAULT now(),
            erfasst_von          UUID REFERENCES benutzer(id),
            zurueckgenommen_am   TIMESTAMPTZ,
            zurueckgenommen_von  UUID REFERENCES benutzer(id),
            CHECK (veranlagungszeitraum BETWEEN 2000 AND 2100)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_est_posten_mandant_jahr"
        " ON est_posten (mandant_id, veranlagungszeitraum)"
        " WHERE zurueckgenommen_am IS NULL"
    )
    op.execute("CREATE INDEX ix_est_posten_beleg ON est_posten (beleg_id)")
    op.execute(
        "COMMENT ON TABLE est_posten IS "
        "'Private Posten der Einkommensteuererklaerung je Veranlagungszeitraum: "
        "Werbungskosten (§ 9 EStG), Sonderausgaben (§§ 10 ff. EStG), "
        "aussergewoehnliche Belastungen (§§ 33 ff. EStG), wahlweise mit Beleg. "
        "Keine Buchung, nicht im Journal, nicht in der Hashkette. Zuruecknehmen "
        "markiert die Zeile (zurueckgenommen_am), geloescht wird nicht.'"
    )
    op.execute(
        "COMMENT ON COLUMN est_posten.veranlagungszeitraum IS "
        "'Das Kalenderjahr, in dem die Ausgabe geleistet wurde (§ 11 Abs. 2 "
        "Satz 1 EStG) — nicht das Rechnungsjahr.'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS est_posten")

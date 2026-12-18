"""Nachweise zur Einkommensteuer — Belege ohne Betrag.

DER ANLASS

Fuer Krankheitskosten verlangt § 64 Abs. 1 EStDV einen Nachweis der
Zwangslaeufigkeit, bei Arznei-, Heil- und Hilfsmitteln die Verordnung eines
Arztes oder Heilpraktikers. Die Apothekenquittung allein reicht nicht; das
Rezept gehoert dazu. Ein Rezept hat aber keinen Betrag — und `est_posten`
(0038) verlangt einen. Es blieb nur „Aussortieren", und dann fehlt es im
Januar.

WAS DIESE TABELLE IST

Ein Nachweis gehoert zu einem Veranlagungszeitraum und einem Ziel der
Sammlung (Werbungskosten, Sonderausgaben, aussergewoehnliche Belastungen) und
haengt wahlweise an einem Posten — dem Rezept an der Apothekenquittung. Ohne
Posten steht er fuer sich, zum Beispiel wenn die Quittung erst spaeter kommt.

Wie bei `est_posten`: keine Buchung, kein Unveraenderbarkeits-Trigger,
zuruecknehmen markiert statt zu loeschen, und der Beleg wird zur Aufzeichnung
(Fremdschluessel mit ON DELETE RESTRICT).

Revision ID: 0039
Revises: 0038
"""
from __future__ import annotations

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE est_nachweis (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id           UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            veranlagungszeitraum INTEGER NOT NULL,
            ziel                 TEXT NOT NULL,
            bezeichnung          TEXT NOT NULL CHECK (length(btrim(bezeichnung)) > 0),
            beleg_id             UUID NOT NULL REFERENCES beleg(id) ON DELETE RESTRICT,
            posten_id            UUID REFERENCES est_posten(id) ON DELETE RESTRICT,
            erfasst_am           TIMESTAMPTZ NOT NULL DEFAULT now(),
            erfasst_von          UUID REFERENCES benutzer(id),
            zurueckgenommen_am   TIMESTAMPTZ,
            zurueckgenommen_von  UUID REFERENCES benutzer(id),
            CHECK (veranlagungszeitraum BETWEEN 2000 AND 2100)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_est_nachweis_mandant_jahr"
        " ON est_nachweis (mandant_id, veranlagungszeitraum)"
        " WHERE zurueckgenommen_am IS NULL"
    )
    op.execute("CREATE INDEX ix_est_nachweis_beleg ON est_nachweis (beleg_id)")
    op.execute("CREATE INDEX ix_est_nachweis_posten ON est_nachweis (posten_id)")
    op.execute(
        "COMMENT ON TABLE est_nachweis IS "
        "'Nachweise zur Einkommensteuererklaerung ohne eigenen Betrag (etwa die "
        "aerztliche Verordnung nach § 64 Abs. 1 EStDV), je Veranlagungszeitraum "
        "und Ziel, wahlweise an einem Posten aus est_posten. Keine Buchung. "
        "Zuruecknehmen markiert die Zeile, geloescht wird nicht.'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS est_nachweis")

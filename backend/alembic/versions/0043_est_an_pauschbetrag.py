"""Arbeitnehmer-Pauschbetrag je Jahr — § 9a EStG.

DER ANLASS

Die Einkommensteuer-Aufstellung nahm die Einkünfte aus nichtselbständiger
Arbeit als fertigen Betrag an. Wer dort den Bruttolohn eintrug, rechnete zu
hoch: Werbungskosten oder Arbeitnehmer-Pauschbetrag fehlten (EST-04,
„Risiken"). Gebraucht wird der Abzug in jeder Erklärung mit Arbeitslohn.

WAS IN DER ZEILE STEHT

Der Pauschbetrag nach § 9a Satz 1 Nr. 1 Buchst. a EStG und ob
Gewerkschaftsbeiträge daneben zählen (§ 9a Satz 3 EStG, erstmals für den
Veranlagungszeitraum 2026 nach § 52 Abs. 1 EStG). Wie `est_tarif` und
`est_solz`: eine Zeile je Jahr, mit Fundstelle und `verifiziert`, geladen von
lade_est_tarif.py. Kein Mandant, keine Fremdschlüssel.

Revision ID: 0043
Revises: 0042
"""
from __future__ import annotations

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE est_an_pauschbetrag (
            veranlagungszeitraum INTEGER PRIMARY KEY,
            betrag               INTEGER NOT NULL,
            gewerkschaft_daneben BOOLEAN NOT NULL,
            rechtsgrundlage      TEXT NOT NULL,
            fundstelle           TEXT NOT NULL,
            verifiziert          BOOLEAN NOT NULL DEFAULT FALSE,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (veranlagungszeitraum BETWEEN 2000 AND 2100),
            CHECK (betrag > 0)
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE est_an_pauschbetrag IS "
        "'Arbeitnehmer-Pauschbetrag je Veranlagungszeitraum (§ 9a Satz 1 Nr. 1 "
        "Buchst. a EStG) und ob Gewerkschaftsbeitraege daneben zaehlen (§ 9a "
        "Satz 3 EStG). verifiziert=true nur, wenn die Zeile gegen den "
        "Gesetzestext der genannten Fundstelle geprueft ist. Geladen von "
        "lade_est_tarif.py.'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS est_an_pauschbetrag")

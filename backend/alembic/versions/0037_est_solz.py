"""Solidaritaetszuschlag — Freigrenzen und Saetze je Jahr.

Auf die Einkommensteuer wird ein Solidaritaetszuschlag erhoben (§ 1 SolzG).
Fuer die meisten faellt er nicht mehr an: Bis zu einer Freigrenze der
Einkommensteuer ist er null (§ 3 Abs. 3 SolzG), darueber waechst er in einer
Milderungszone an, bis der volle Satz erreicht ist (§ 4 SolzG).

Die Freigrenze aendert sich fast jedes Jahr, und es gibt zwei: eine fuer das
Splitting-Verfahren (§ 3 Abs. 3 Satz 1 Nr. 1 SolzG) und eine „in anderen
Faellen" (Nr. 2). Beide stehen deshalb als jahresbezogene Werte in einer
Tabelle (SPEC § 2, „Betragsgrenzen"), mit Fundstelle und `verifiziert` wie
`est_tarif` (0036).

Zuschlagsatz und Milderungssatz stehen mit in der Zeile, obwohl sie sich
selten aendern: Sie gehoeren zur selben Rechnung, und eine Konstante im Code
waere genau die Zahl aus dem Gedaechtnis, die CLAUDE.md verbietet.

Revision ID: 0037
Revises: 0036
"""
from __future__ import annotations

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE est_solz (
            veranlagungszeitraum INTEGER PRIMARY KEY,
            freigrenze_einzel    INTEGER NOT NULL,
            freigrenze_splitting INTEGER NOT NULL,
            zuschlagsatz         NUMERIC(5,2) NOT NULL,
            milderungssatz       NUMERIC(5,2) NOT NULL,
            rechtsgrundlage      TEXT NOT NULL,
            fundstelle           TEXT NOT NULL,
            verifiziert          BOOLEAN NOT NULL DEFAULT FALSE,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (veranlagungszeitraum BETWEEN 2000 AND 2100),
            CHECK (0 < freigrenze_einzel AND freigrenze_einzel < freigrenze_splitting),
            CHECK (0 < zuschlagsatz AND zuschlagsatz < milderungssatz
                   AND milderungssatz < 100)
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE est_solz IS "
        "'Solidaritaetszuschlag je Veranlagungszeitraum: Freigrenzen nach "
        "§ 3 Abs. 3 Satz 1 Nr. 1 (Splitting-Verfahren) und Nr. 2 SolzG, "
        "Zuschlagsatz und Milderungssatz nach § 4 SolzG, beide in Prozent. "
        "Eine Zeile je Jahr. verifiziert=true nur, wenn die Zeile gegen den "
        "Gesetzestext der genannten Fundstelle geprueft ist. Geladen von "
        "lade_est_tarif.py.'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS est_solz")

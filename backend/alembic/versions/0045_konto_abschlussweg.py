"""Abschlussweg je Konto — KONTEN-02.

DER ANLASS

Hakan wollte in der Kontenübersicht sehen, was am Jahresende mit einem Konto
geschieht: Manche Konten müssen ausgeglichen sein (Geldtransit, Durchlaufende
Posten), Privatkonten werden auf das Kapitalkonto übertragen, Aufwand und
Ertrag gehen in den Gewinn ein, Bestandskonten werden vorgetragen. Vor allem
soll auffallen, wenn ein Verrechnungskonto zum Jahresende nicht auf null
steht.

WAS IN DER ZEILE STEHT

Ein Kontenbereich `konto_von` bis `konto_bis` (je einschließlich, vierstellig
nach SKR03) und sein Weg. Für ein Konto gilt der ENGSTE Bereich, der es
enthält — so kann eine Zeile für die Klasse 1 „vortragen" sagen und eine
einzelne Zeile für 1360 „ausgleichen". Gleich enge Bereiche dürfen sich nicht
überschneiden; das prüft der Lader.

Wie die übrigen Steuerdaten: mit Fundstelle und `verifiziert`, geladen von
lade_kontenabschluss.py. Kein Mandant, keine Fremdschlüssel — `ziel_konto`
prüft der Lader gegen den Kontenrahmen.

Revision ID: 0045
Revises: 0044
"""
from __future__ import annotations

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE konto_abschlussweg (
            id           SERIAL PRIMARY KEY,
            konto_von    TEXT NOT NULL,
            konto_bis    TEXT NOT NULL,
            weg          TEXT NOT NULL,
            ziel_konto   TEXT,
            erlaeuterung TEXT NOT NULL,
            fundstelle   TEXT NOT NULL,
            verifiziert  BOOLEAN NOT NULL DEFAULT FALSE,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (konto_von ~ '^[0-9]{4}$' AND konto_bis ~ '^[0-9]{4}$'),
            CHECK (konto_von <= konto_bis),
            CHECK (weg IN ('AUSGLEICHEN', 'UEBERTRAG', 'UMSATZSTEUER',
                           'ERFOLG', 'VORTRAG', 'STATISTIK')),
            CHECK ((weg = 'UEBERTRAG') = (ziel_konto IS NOT NULL))
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE konto_abschlussweg IS "
        "'Was zum Jahresende mit einem Konto geschieht, je Kontenbereich (SKR03). "
        "Es gilt der engste Bereich, der ein Konto enthaelt. AUSGLEICHEN heisst: "
        "Saldo muss zum Jahresende 0 sein. verifiziert=true nur, wenn die Zeile "
        "gegen DATEV geprueft ist. Geladen von lade_kontenabschluss.py.'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS konto_abschlussweg")

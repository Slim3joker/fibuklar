"""Die Anlage EÜR kannte die Spalte „nicht abziehbar" nicht.

DER BEFUND

Der amtliche Vordruck 2025 (BMF-Schreiben vom 29.08.2025) fuehrt die
beschraenkt abziehbaren Betriebsausgaben in den Zeilen 62 bis 67 mit ZWEI
Spalten: „nicht abziehbar" und „abziehbar". In die Summe der Betriebsausgaben
(Zeile 75) geht nur die Spalte „abziehbar"; die nicht abziehbaren Betraege
werden trotzdem erklaert — die Anleitung verlangt, die Aufwendungen „auch dann
dort einzutragen, wenn diese letztlich vollstaendig … nicht abziehbar sind".

`eur_mapping` kannte nur eine Spalte je Zeile. Die nicht abziehbaren Konten
(4654 Bewirtung, 4635-4637 Geschenke, 4289 Arbeitszimmer, 4652 sonstige)
standen deshalb seit d5432d5 in keiner Zeile, sondern im Block der nicht
zugeordneten Konten. Das war fuer den Gewinn richtig und fuers Formular
unvollstaendig: Beim Uebertragen nach ELSTER musste man sie von Hand
einsortieren.

WAS DIESE MIGRATION ANLEGT

`eur_mapping.spalte` — ABZIEHBAR (Vorgabe, alle bisherigen Zuordnungen) oder
NICHT_ABZIEHBAR. Die Auswertung summiert nur ABZIEHBAR.

NICHT_ABZIEHBAR nur mit Quelle SALDO: Die Zahlungsstrom-Zeilen (Umsatzsteuer
17/18/57/58) haben keine solche Spalte, und eine Zuordnung, die dort still
nichts bewirkt, waere ein Fehler, der nicht auffaellt.
"""
from __future__ import annotations

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE eur_mapping ADD COLUMN spalte TEXT NOT NULL DEFAULT 'ABZIEHBAR'"
    )
    op.execute(
        "ALTER TABLE eur_mapping ADD CONSTRAINT ck_eur_mapping_spalte"
        " CHECK (spalte IN ('ABZIEHBAR', 'NICHT_ABZIEHBAR'))"
    )
    op.execute(
        "ALTER TABLE eur_mapping ADD CONSTRAINT ck_eur_mapping_spalte_saldo"
        " CHECK (spalte = 'ABZIEHBAR' OR quelle = 'SALDO')"
    )
    op.execute(
        "COMMENT ON COLUMN eur_mapping.spalte IS "
        "'Spalte der Formularzeile. NICHT_ABZIEHBAR fuer den nicht abziehbaren "
        "Teil beschraenkt abziehbarer Betriebsausgaben (Anlage EÜR 2025, Zeilen "
        "62 bis 67, § 4 Abs. 5 EStG) — wird erklaert, geht aber nicht in die "
        "Summe der Betriebsausgaben.'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE eur_mapping DROP CONSTRAINT ck_eur_mapping_spalte_saldo")
    op.execute("ALTER TABLE eur_mapping DROP CONSTRAINT ck_eur_mapping_spalte")
    op.execute("ALTER TABLE eur_mapping DROP COLUMN spalte")

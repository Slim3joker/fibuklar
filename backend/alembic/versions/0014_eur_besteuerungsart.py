"""Anlage EÜR: Zuordnung abhaengig von der Besteuerungsart.

Der Fehler, den diese Migration ermoeglicht zu beheben, war unsichtbar und
teuer:

Zeile 12 des Formulars heisst „Betriebseinnahmen als umsatzsteuerlicher
Kleinunternehmer (§ 19 UStG)". Sie hatte **keine einzige Zuordnung**. Die
Erloeskonten 8000-8099 zeigten fest auf Zeile 15
(„Umsatzsteuerpflichtige Betriebseinnahmen"). Fuer eine Kleinunternehmerin
stand ihr gesamter Umsatz damit in der Zeile fuer umsatzsteuerpflichtige
Einnahmen, waehrend die fuer sie richtige Zeile leer blieb — und das Formular
sah vollstaendig aus. Die Kontrollrechnung ging auf, der Gewinn stimmte, nur
die Aufteilung war falsch.

Warum ein Filter und nicht zwei Mappingtabellen: Die Zuordnung ist bereits
jahrgangsbezogen. Eine zweite Achse als eigene Tabelle waere ein Kreuzprodukt
zu pflegen; als Spalte ist sie eine Angabe an der Zeile, die sie betrifft.

NULL heisst „gilt fuer beide". Das ist der Normalfall — die Betriebsausgaben
unterscheiden sich nicht danach, ob jemand § 19 UStG anwendet.

Was diese Migration ausdruecklich NICHT anlegt: die Spalte `kennzahl` aus der
Planvorgabe zu S6.7. Begruendung in `docs/KORREKTUREN.md`, Eintrag EUER-01 —
kurz: Es gibt keine Quelle fuer die amtlichen Kennzahlen, die Spalte bliebe
in jeder Zeile leer, und genau dieses Muster (Struktur da, Wert nie gesetzt)
hat das Projekt bereits dreimal in die Irre gefuehrt.

Revision ID: 0014
Revises: 0013
"""
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE eur_mapping
            ADD COLUMN besteuerungsart_filter TEXT
                CHECK (besteuerungsart_filter IN
                       ('KLEINUNTERNEHMER', 'REGELBESTEUERUNG'));

        COMMENT ON COLUMN eur_mapping.besteuerungsart_filter IS
            'Fuer welche Besteuerungsart diese Zuordnung gilt. NULL = fuer beide. '
            'KLEINUNTERNEHMER nur bei § 19 UStG, REGELBESTEUERUNG nur ohne. '
            'Ohne diese Spalte landeten die Erloese einer Kleinunternehmerin in '
            'Zeile 15 statt in Zeile 12.';

        -- Die Auswertung filtert je Mandant und Jahrgang. Ohne den Filter im
        -- Index muesste sie die Zuordnungen des Jahrgangs jedes Mal ganz lesen.
        CREATE INDEX ix_eur_mapping_besteuerungsart
            ON eur_mapping (veranlagungszeitraum, besteuerungsart_filter);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS ix_eur_mapping_besteuerungsart;
        ALTER TABLE eur_mapping DROP COLUMN IF EXISTS besteuerungsart_filter;
        """
    )

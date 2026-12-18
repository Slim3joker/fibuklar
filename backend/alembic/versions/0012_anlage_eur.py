"""Anlage EÜR: Formularzeilen und jahrgangsbezogenes Mapping.

Die Anlage EÜR ist das Formular, mit dem der Gewinn ans Finanzamt geht. Sie
besteht aus nummerierten Zeilen, und in jede gehört eine Summe bestimmter
Konten. Zwei Dinge daran sind heikel:

**Die Zeilennummern ändern sich jährlich.** Was 2025 Zeile 15 ist, kann 2026
Zeile 16 sein. Ein einzelnes Feld `eur_anlage_zeile` am Konto — wie ursprünglich
vorgesehen — erzeugt deshalb spätestens beim zweiten Formularjahrgang
stillschweigend falsche Formulare: Die alten Jahre werden rückwirkend nach dem
neuen Schema ausgewertet. Das Mapping trägt hier deshalb den
Veranlagungszeitraum als Teil des Schlüssels.

**Die EÜR rechnet brutto, die Buchhaltung netto.** Nach § 4 Abs. 3 EStG ist die
vereinnahmte Umsatzsteuer eine Betriebseinnahme und die gezahlte Vorsteuer eine
Betriebsausgabe — die Umsatzsteuer ist hier *kein* durchlaufender Posten. Diese
Beträge stehen aber nicht auf Ertrags- oder Aufwandskonten, sondern auf
Bestandskonten, und gebraucht wird der Zahlungsstrom **getrennt nach Richtung**:
An das Finanzamt gezahlte Umsatzsteuer und vom Finanzamt erstattete Umsatzsteuer
gehören in zwei verschiedene Zeilen. Wer sie saldiert, füllt beide falsch. Ein
Konto lässt sich mit einer einzigen Zeilenangabe nicht richtungsabhängig auf zwei
Zeilen aufteilen — deshalb kennt das Mapping eine Quelle `ZAHLUNGSSTROM` mit
Richtung neben der gewöhnlichen `SALDO`.

Alles Inhaltliche steht als Daten in einer CSV und trägt `verifiziert = false`.
Die Zeilennummern hier stammen aus der Projektspezifikation für den
Veranlagungszeitraum 2025 und sind **nicht gegen das amtliche Formular
geprüft**.

Revision ID: 0012
Revises: 0011
"""
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Die Zeilen eines Formularjahrgangs
    # ------------------------------------------------------------------
    # `zeile` ist TEXT und nicht INTEGER: Das Formular kennt Zeilen wie "15"
    # aber auch Unterpunkte. Eine Zahl waere die engere Annahme ohne Gewinn.
    op.execute(
        """
        CREATE TABLE eur_zeile (
            veranlagungszeitraum SMALLINT NOT NULL,
            zeile                TEXT NOT NULL,
            bezeichnung          TEXT NOT NULL,
            block                TEXT NOT NULL CHECK (block IN (
                                     'BETRIEBSEINNAHMEN',
                                     'BETRIEBSAUSGABEN',
                                     'ERGEBNIS')),
            reihenfolge          INTEGER NOT NULL,
            erlaeuterung         TEXT,
            fundstelle           TEXT NOT NULL,
            verifiziert          BOOLEAN NOT NULL DEFAULT FALSE,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (veranlagungszeitraum, zeile)
        );
        CREATE INDEX ix_eur_zeile_jahr ON eur_zeile (veranlagungszeitraum, reihenfolge);
        """
    )

    # ------------------------------------------------------------------
    # Welche Konten in welche Zeile fliessen
    # ------------------------------------------------------------------
    # quelle = 'SALDO'         der Saldo des Kontenbereichs im Jahr, mit dem
    #                          Vorzeichen seiner Kontenart (Ertrag im Haben,
    #                          Aufwand im Soll)
    # quelle = 'ZAHLUNGSSTROM' nur die Bewegungen einer Richtung. Fuer die
    #                          Umsatzsteuerzeilen: Zahlung ans Finanzamt und
    #                          Erstattung vom Finanzamt stehen auf demselben
    #                          Konto und muessen in zwei verschiedene Zeilen.
    op.execute(
        """
        CREATE TABLE eur_mapping (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            veranlagungszeitraum SMALLINT NOT NULL,
            zeile                TEXT NOT NULL,
            von_konto            VARCHAR(10) NOT NULL,
            bis_konto            VARCHAR(10) NOT NULL,
            quelle               TEXT NOT NULL DEFAULT 'SALDO'
                                     CHECK (quelle IN ('SALDO', 'ZAHLUNGSSTROM')),
            richtung             CHAR(1) CHECK (richtung IN ('S', 'H')),
            vorzeichen           SMALLINT NOT NULL DEFAULT 1
                                     CHECK (vorzeichen IN (-1, 1)),
            fundstelle           TEXT,
            verifiziert          BOOLEAN NOT NULL DEFAULT FALSE,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            FOREIGN KEY (veranlagungszeitraum, zeile)
                REFERENCES eur_zeile (veranlagungszeitraum, zeile) ON DELETE CASCADE,
            CHECK (von_konto ~ '^[0-9]{4,10}$' AND bis_konto ~ '^[0-9]{4,10}$'),
            CHECK (length(von_konto) = length(bis_konto)),
            CHECK (bis_konto >= von_konto),
            -- Ein Zahlungsstrom ohne Richtung waere derselbe Saldo, nur
            -- umstaendlicher aufgeschrieben; ein Saldo mit Richtung eine
            -- halbe Angabe. Beides waere still falsch.
            CHECK (
                (quelle = 'ZAHLUNGSSTROM' AND richtung IS NOT NULL)
                OR (quelle = 'SALDO' AND richtung IS NULL)
            )
        );
        CREATE INDEX ix_eur_mapping_jahr ON eur_mapping (veranlagungszeitraum);
        CREATE INDEX ix_eur_mapping_konto ON eur_mapping (von_konto, bis_konto);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS eur_mapping;")
    op.execute("DROP TABLE IF EXISTS eur_zeile;")

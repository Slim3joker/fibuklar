"""Ein Anlagenabgang liess sich nicht erfassen.

DER BEFUND

`anlagegut.abgang_datum` und `abgang_grund` gibt es seit Migration 0010. Der
Abschreibungsplan, das Anlagenverzeichnis und die Anlage AVEÜR lesen sie — aber
keine einzige Codezeile schreibt sie. Gemessen am 25.09.2026: 0 von 5
Anlageguetern in der Entwicklungs- und 0 von 215 in der Testdatenbank tragen
einen Abgang. Wer seinen Laptop verkauft oder verschrottet, konnte das nirgends
eintragen:

- die AfA lief weiter, als waere das Gut noch da;
- der Restbuchwert wurde nie Betriebsausgabe — obwohl die Anlage EÜR dafuer
  Zeile 38 hat („Restbuchwerte der ausgeschiedenen Anlagegueter", § 4 Abs. 3
  Satz 4 EStG);
- das Verzeichnis nach § 4 Abs. 3 Satz 5 EStG fuehrte das Gut weiter.

WAS DIESE MIGRATION ANLEGT

`abgang_buchung_id` — die Buchung, die den Restbuchwert als Betriebsausgabe
ausweist (Soll 2310/2311, Haben Anlagekonto). Ohne sie waere nicht
nachvollziehbar, womit der Buchwert auf null gegangen ist, und das Verzeichnis
wuesste nicht, dass er es ist.

`abgang_eigenbeleg_id` — der selbst erzeugte Beleg dazu (§ 146 AO). Aus
demselben Grund wie bei `afa_lauf.eigenbeleg_id` (0028) eine eigene Spalte
neben `buchung.beleg_id`.

Beide duerfen NULL sein, auch bei gesetztem Abgang: Ein Wirtschaftsgut des
Sammelpostens scheidet aus, ohne dass der Posten vermindert wird (§ 6 Abs. 2a
Satz 3 EStG) — es gibt keinen Restbuchwert zu buchen. Ebenso ein GWG, das im
Anschaffungsjahr voll abgeschrieben wurde. Umgekehrt gilt: keine
Abgangsbuchung ohne Abgang.

`abgang_grund` bekommt die drei Faelle der Anleitung zu Zeile 38: Verkauf,
Entnahme, Verschrottung (bei Zerstoerung). Die Pruefung ist sofort gueltig
und nicht NOT VALID, weil es keine einzige Altzeile mit Grund gibt.
"""
from __future__ import annotations

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE anlagegut ADD COLUMN abgang_buchung_id UUID"
        " REFERENCES buchung(id) ON DELETE RESTRICT"
    )
    op.execute(
        "ALTER TABLE anlagegut ADD COLUMN abgang_eigenbeleg_id UUID"
        " REFERENCES beleg(id) ON DELETE RESTRICT"
    )
    op.execute(
        "ALTER TABLE anlagegut ADD CONSTRAINT ck_anlagegut_abgang_grund"
        " CHECK (abgang_grund IS NULL"
        "        OR abgang_grund IN ('VERKAUF', 'ENTNAHME', 'VERSCHROTTUNG'))"
    )
    op.execute(
        "ALTER TABLE anlagegut ADD CONSTRAINT ck_anlagegut_abgang_vollstaendig"
        " CHECK ((abgang_datum IS NULL) = (abgang_grund IS NULL))"
    )
    op.execute(
        "ALTER TABLE anlagegut ADD CONSTRAINT ck_anlagegut_abgangsbuchung"
        " CHECK (abgang_buchung_id IS NULL OR abgang_datum IS NOT NULL)"
    )
    op.execute(
        "COMMENT ON COLUMN anlagegut.abgang_buchung_id IS "
        "'Buchung des Restbuchwerts beim Ausscheiden als Betriebsausgabe "
        "(§ 4 Abs. 3 Satz 4 EStG, Anlage EÜR Zeile 38). NULL bei Abgang ohne "
        "Restbuchwert: Sammelposten (§ 6 Abs. 2a Satz 3 EStG) oder voll "
        "abgeschriebenes Gut.'"
    )
    op.execute(
        "COMMENT ON COLUMN anlagegut.abgang_eigenbeleg_id IS "
        "'Der selbst erzeugte Beleg zur Abgangsbuchung (§ 146 AO) — das "
        "Ausscheiden hat keine Fremdrechnung, die den Restbuchwert belegt.'"
    )
    op.execute(
        "COMMENT ON COLUMN anlagegut.abgang_grund IS "
        "'VERKAUF, ENTNAHME oder VERSCHROTTUNG — die Faelle der Anleitung zur "
        "Anlage EÜR, Zeile 38. Der Erloes bzw. Entnahmewert gehoert in Zeile 19 "
        "und wird gesondert gebucht.'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE anlagegut DROP CONSTRAINT ck_anlagegut_abgangsbuchung")
    op.execute("ALTER TABLE anlagegut DROP CONSTRAINT ck_anlagegut_abgang_vollstaendig")
    op.execute("ALTER TABLE anlagegut DROP CONSTRAINT ck_anlagegut_abgang_grund")
    op.execute("ALTER TABLE anlagegut DROP COLUMN abgang_eigenbeleg_id")
    op.execute("ALTER TABLE anlagegut DROP COLUMN abgang_buchung_id")

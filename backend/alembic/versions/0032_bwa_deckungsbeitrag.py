"""Die BWA-Kaskade bekommt eine Deckungsbeitragsstufe (S5.4).

DER PLAN

EUR_MVP0.md S5.4 verlangt die Kaskade „Erlöse → Rohertrag → Deckungsbeitrag →
Betriebsergebnis". Bis hierher endete die Kaskade nach dem betrieblichen
Rohertrag direkt beim Betriebsergebnis — der Deckungsbeitrag als eigene Stufe
fehlte.

WAS DIESE MIGRATION TUT

`bwa_gruppe.stufe` trägt einen CHECK, der die erlaubten Stufennamen aufzählt
(Migration 0009). `DECKUNGSBEITRAG` war darin nicht enthalten, ein Lauf von
`lade_bwa.py` mit der neuen Gliederung scheiterte deshalb am Constraint. Diese
Migration nimmt den Wert in die Aufzählung auf — sie ändert KEINE Zeile, das
Umhängen der variablen Kostengruppen (Warenabgabe, Fahrzeug, Werbe- und
Reisekosten) macht der Seed-Lader.

WELCHE GRUPPEN VARIABEL SIND, IST EINE WAHL, KEIN FAKT

Die DATEV-Standard-BWA 01 kennt keine Deckungsbeitragszeile; die Einordnung
variabel/fest ist betriebswirtschaftlich und steht wie die übrige Gliederung
auf `verifiziert = false`. Diese Migration legt nur fest, DASS es die Stufe
geben darf — nicht, welche Gruppe hineingehört. Das steht in
`app/seed/bwa_gliederung.csv`.

WARUM DER RÜCKWEG ZUERST UMHÄNGT

Der engere CHECK des Downgrades würde jede noch auf `DECKUNGSBEITRAG` stehende
Zeile verletzen. Deshalb hängt der Rückweg die betroffenen Gruppen zuerst auf
`BETRIEBSERGEBNIS` zurück — genau dort standen sie vor dieser Stufe — und
verengt erst dann den Constraint wieder.
"""
from __future__ import annotations

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE bwa_gruppe DROP CONSTRAINT bwa_gruppe_stufe_check")
    op.execute(
        """
        ALTER TABLE bwa_gruppe ADD CONSTRAINT bwa_gruppe_stufe_check
            CHECK (stufe IN (
                'GESAMTLEISTUNG',
                'ROHERTRAG',
                'BETRIEBLICHER_ROHERTRAG',
                'DECKUNGSBEITRAG',
                'BETRIEBSERGEBNIS',
                'VORLAEUFIGES_ERGEBNIS'))
        """
    )


def downgrade() -> None:
    # Erst zurückhängen, sonst verletzt der engere CHECK die bestehenden Zeilen.
    # BETRIEBSERGEBNIS ist der Stand vor dieser Stufe.
    op.execute(
        "UPDATE bwa_gruppe SET stufe = 'BETRIEBSERGEBNIS' "
        "WHERE stufe = 'DECKUNGSBEITRAG'"
    )
    op.execute("ALTER TABLE bwa_gruppe DROP CONSTRAINT bwa_gruppe_stufe_check")
    op.execute(
        """
        ALTER TABLE bwa_gruppe ADD CONSTRAINT bwa_gruppe_stufe_check
            CHECK (stufe IN (
                'GESAMTLEISTUNG',
                'ROHERTRAG',
                'BETRIEBLICHER_ROHERTRAG',
                'BETRIEBSERGEBNIS',
                'VORLAEUFIGES_ERGEBNIS'))
        """
    )

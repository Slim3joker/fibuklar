"""Welche Konten Zahlungsmittel fuehren — die Grundlage der Ist-Besteuerung.

DER BEFUND

Bei Ist-Besteuerung (§ 20 UStG) entsteht die Umsatzsteuer mit Ablauf des
Voranmeldungszeitraums, in dem das Entgelt vereinnahmt wurde (§ 13 Abs. 1
Nr. 1b UStG). Die UStVA ordnete bei `ust_verfahren = IST` nach dem
Buchungsdatum zu und sagte pauschal, sie rechne die Ist-Besteuerung nicht.

FibuKlar bucht nach dem Zuflussprinzip: Bankimport, E-Rechnungsvorschlag und
Erfassungsmaske buchen den Erloes direkt gegen Bank oder Kasse, am Tag der
Zahlung. Fuer eine solche Buchung IST das Buchungsdatum der Tag der
Vereinnahmung — Teilzahlungen, Anzahlungen und Skonto sind je eigene Buchungen
mit eigenem Steueranteil. Falsch wird die Zuordnung nur bei einem Erloes, der
NICHT ueber ein Zahlungsmittelkonto laeuft (etwa „Forderungen an Erloese"):
Dort weiss niemand, wann gezahlt wurde.

Um diese Buchungen zu erkennen, muss die Auswertung wissen, welche Konten
Zahlungsmittel fuehren. Das stand bisher nirgends.

WAS DIESE MIGRATION ANLEGT

`konto.geldkonto` — nur die Spalte. Gesetzt wird sie vom SKR03-Lader
(`app/seed/lade_skr03.py`, Liste `GELDKONTEN`), der nach jeder Migration
laeuft. Eine zweite Liste hier waere eine zweite Wahrheit. Laeuft der Lader
nicht, steht die Spalte ueberall auf FALSE, und die UStVA benennt bei
Ist-Besteuerung JEDE Umsatzbuchung als „ohne Zahlung" — laut, nicht still.

Abweichung von SPEC § 5 / EUR_MVP0 S6.3: Dort ist die Ist-Besteuerung ueber
`OffenerPosten.ausgeglichen_am` vorgesehen. Protokolliert in KORREKTUREN.md
(UST-IST-01).
"""
from __future__ import annotations

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE konto ADD COLUMN geldkonto BOOLEAN NOT NULL DEFAULT FALSE"
    )
    op.execute(
        "COMMENT ON COLUMN konto.geldkonto IS "
        "'Konto fuehrt Zahlungsmittel (Kasse, Bank). Eine Buchung, die ein "
        "solches Konto beruehrt, ist eine Zahlung; ihr Buchungsdatum ist der "
        "Tag der Vereinnahmung (§ 13 Abs. 1 Nr. 1b, § 20 UStG). Gesetzt vom "
        "SKR03-Lader, nicht von Hand.'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE konto DROP COLUMN geldkonto")

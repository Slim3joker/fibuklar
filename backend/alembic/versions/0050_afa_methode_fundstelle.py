"""Fundstellen-Spalte fuer afa_methode — Paket A1a (COMMUNITY_AUSBAU, Kriterium R1).

DER ANLASS

R1 verlangt: Jede Tabelle, die Formularzahlen beeinflusst, traegt `verifiziert`
UND eine Fundstelle. Die Bestandsaufnahme (06.12.2026) ergab: Alle Tabellen
haben `verifiziert` (Default FALSE). Eine Fundstellen-Spalte fehlt nur bei
`afa_methode` — dort steht allein `rechtsgrundlage` (die Norm, nicht der
Fundort der Pruefung). Diese Migration ergaenzt sie.

WAS HIER BEWUSST NICHT PASSIERT

- Keine Spalte `verifiziert` irgendwo gesetzt oder geaendert. Bestehende Werte
  bleiben, neue Spalte ist NULL = „nicht belegt".
- Keine neue Spalte dort, wo schon eine steht (`quelle` bei konto, kategorie,
  afa_grenze, steuerschluessel, eur_mapping; `fundstelle` bei eur_zeile,
  afa_nutzungsdauer, abzugsregel, wertabgabe_art). Doppelte Spalten waeren
  zwei Wahrheiten.
- Kein CHECK „verifiziert verlangt Fundstelle": 1324 Konten stehen auf TRUE.
  Ob das Kriterium bindend wird, entscheidet Hakan (siehe Bericht).

NORM: § 7 Abs. 1, § 6 Abs. 2, § 6 Abs. 2a EStG (Inhalt der Methoden); die
Spalte dokumentiert, WO diese Angaben gegen eine Primaerquelle belegt wurden.

Revision ID: 0050
Revises: 0049
"""
from __future__ import annotations

from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE afa_methode ADD COLUMN fundstelle TEXT")
    op.execute(
        "COMMENT ON COLUMN afa_methode.fundstelle IS "
        "'Fundort der Pruefung gegen eine Primaerquelle (URL und Abschnitt). "
        "NULL = nicht belegt. rechtsgrundlage nennt nur die Norm.'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE afa_methode DROP COLUMN IF EXISTS fundstelle")

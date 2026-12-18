"""Steuerschluessel 1: Kennziffer 43 und Fundstelle ergaenzen — Paket a1b.

DER ANLASS

Schluessel 1 („Umsatzsteuerfrei mit Vorsteuerabzug") trug keine UStVA-
Kennziffer. Laut amtlichem Vordruck USt 1 A 2026 (BMF-Schreiben vom 29.12.2025)
gehoeren diese Umsaetze in Zeile 22, Kz 43 („Weitere steuerfreie Umsaetze mit
Vorsteuerabzug, z. B. Ausfuhrlieferungen, Umsaetze nach § 4 Nr. 2 bis 7 UStG").
Hakan hat die Ergaenzung am 06.12.2026 angewiesen.

ACHTUNG — EIN FACHLICHER WERT AENDERT SICH

Die Zeile ist `verifiziert = TRUE`; der Lader fasst sie deshalb nicht an. Diese
Migration setzt `ustva_kz_bemessung` (Richtung H steht schon) und die Quelle.
Wirkung: Buchungen mit Schluessel 1 erscheinen ab jetzt in der Voranmeldung
unter Kz 43. `verifiziert` bleibt unangetastet.

Nur dort, wo die Kennziffer noch leer ist und die Quelle noch den alten Text
traegt. NORM: § 4 Nr. 1 bis 7 UStG; Kennziffer laut amtlichem Vordruck.

Revision ID: 0052
Revises: 0051
"""
from __future__ import annotations

from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None

ALT = "Spec-Review 2026-08-24"
NEU = (
    "UStVA-Vordruck 2026 (BMF 29.12.2025) Zeile 22 Kz 43 (Weitere steuerfreie Umsaetze "
    "mit Vorsteuerabzug, z. B. Ausfuhrlieferungen, Umsaetze nach § 4 Nr. 2 bis 7 UStG): "
    "https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/"
    "Umsatzsteuer/2025-12-29-vordruckmuster-USt-voranmeldung-2026.pdf. Kz 43 am 06.12.2026 "
    "auf Hakans Anweisung ergaenzt (vorher leer); verifiziert unveraendert. "
    "Spec-Review 2026-08-24"
)


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        "UPDATE steuerschluessel SET ustva_kz_bemessung = '43', quelle = %s"
        " WHERE schluessel = '1' AND ustva_kz_bemessung IS NULL AND quelle = %s",
        (NEU, ALT),
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "UPDATE steuerschluessel SET ustva_kz_bemessung = NULL, quelle = %s"
        " WHERE schluessel = '1' AND ustva_kz_bemessung = '43' AND quelle = %s",
        (ALT, NEU),
    )

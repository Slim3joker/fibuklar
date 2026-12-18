"""Fundstellen fuer die vier verifizierten Steuerschluessel 2, 3, 8, 9 — Paket A1b.

DER ANLASS

Der Lader `lade_steuerschluessel.py` fasst Zeilen mit `verifiziert = TRUE`
bewusst nicht an (Schutz vor einem aelteren CSV-Stand). Die neue Fundstelle
aus `steuerschluessel_verifiziert.csv` kaeme deshalb in keiner bestehenden
Datenbank an. Diese Migration setzt NUR `quelle` — und nur dort, wo noch der
alte Text „Spec-Review 2026-08-24" steht.

WAS HIER BEWUSST NICHT PASSIERT

- `verifiziert` bleibt unangetastet (setzt ausschliesslich Hakan).
- Keine fachlichen Werte (Satz, Konten, Kennziffern) geaendert.

NORM: § 12 Abs. 1 und 2 UStG, § 15 Abs. 1 S. 1 Nr. 1 UStG; Kennziffern laut
amtlichem Vordruck USt 1 A 2026 (BMF-Schreiben vom 29.12.2025).

Revision ID: 0051
Revises: 0050
"""
from __future__ import annotations

from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None

ALT = "Spec-Review 2026-08-24"

FUNDSTELLEN = {
    '2': "UStVA-Vordruck 2026 (BMF 29.12.2025) Zeile 14 Kz 86: https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/Umsatzsteuer/2025-12-29-vordruckmuster-USt-voranmeldung-2026.pdf; https://www.gesetze-im-internet.de/ustg_1980/__12.html (§ 12 Abs. 2); Konten: DATEV Art.-Nr. 11174 Konto 1771 'Umsatzsteuer 7 %'. Belegt 06.12.2026; Spec-Review 2026-08-24",
    '3': "UStVA-Vordruck 2026 (BMF 29.12.2025) Zeile 13 Kz 81: https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/Umsatzsteuer/2025-12-29-vordruckmuster-USt-voranmeldung-2026.pdf; https://www.gesetze-im-internet.de/ustg_1980/__12.html (§ 12 Abs. 1); Konten: DATEV Art.-Nr. 11174 Konto 1776 'Umsatzsteuer 19 %'. Belegt 06.12.2026; Spec-Review 2026-08-24",
    '8': "UStVA-Vordruck 2026 (BMF 29.12.2025) Zeile 38 Kz 66: https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/Umsatzsteuer/2025-12-29-vordruckmuster-USt-voranmeldung-2026.pdf; https://www.gesetze-im-internet.de/ustg_1980/__15.html (§ 15 Abs. 1 S. 1 Nr. 1); Konten: DATEV Art.-Nr. 11174 Konto 1571 'Abziehbare Vorsteuer 7 %'. Belegt 06.12.2026; Spec-Review 2026-08-24",
    '9': "UStVA-Vordruck 2026 (BMF 29.12.2025) Zeile 38 Kz 66: https://www.bundesfinanzministerium.de/Content/DE/Downloads/BMF_Schreiben/Steuerarten/Umsatzsteuer/2025-12-29-vordruckmuster-USt-voranmeldung-2026.pdf; https://www.gesetze-im-internet.de/ustg_1980/__15.html (§ 15 Abs. 1 S. 1 Nr. 1); Konten: DATEV Art.-Nr. 11174 Konto 1576 'Abziehbare Vorsteuer 19 %'. Belegt 06.12.2026; Spec-Review 2026-08-24",
}


def upgrade() -> None:
    for schluessel, quelle in FUNDSTELLEN.items():
        op.get_bind().exec_driver_sql(
            "UPDATE steuerschluessel SET quelle = %s WHERE schluessel = %s AND quelle = %s",
            (quelle, schluessel, ALT),
        )


def downgrade() -> None:
    for schluessel, quelle in FUNDSTELLEN.items():
        op.get_bind().exec_driver_sql(
            "UPDATE steuerschluessel SET quelle = %s WHERE schluessel = %s AND quelle = %s",
            (ALT, schluessel, quelle),
        )

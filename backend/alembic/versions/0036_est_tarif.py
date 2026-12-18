"""Einkommensteuertarif — die Zahlen aus § 32a Abs. 1 EStG je Jahr.

Die Einkommensteuer-Aufstellung (EST-01) endete beim zu versteuernden
Einkommen. Der naechste Schritt ist die Zahl, die jeder eigentlich wissen
will: die Steuer darauf. § 32a Abs. 1 EStG rechnet sie in fuenf Zonen:

    1. bis zum Grundfreibetrag:        0
    2. bis zone2_bis:                  (zone2_faktor * y + zone2_summand) * y
    3. bis zone3_bis:                  (zone3_faktor * z + zone3_summand) * z + zone3_sockel
    4. bis zone4_bis:                  zone4_satz * x - zone4_abzug
    5. darueber:                       zone5_satz * x - zone5_abzug

mit x = zu versteuerndes Einkommen, auf volle Euro abgerundet,
y = (x - Grundfreibetrag) / 10 000 und z = (x - zone2_bis) / 10 000.

WARUM EINE TABELLE UND KEINE KONSTANTEN

Die Zahlen aendern sich jedes Jahr. SPEC § 2 verlangt Betragsgrenzen
ausnahmslos als jahresbezogene Konfigurationswerte; CLAUDE.md verbietet, sie
aus dem Gedaechtnis zu setzen. Jede Zeile traegt deshalb ihre Fundstelle und
`verifiziert` — wie `eur_zeile` und `steuerschluessel`.

WARUM EINE ZEILE JE JAHR UND NICHT JE ZONE

Der Gesetzgeber aendert die Zonen nie einzeln: Verschiebt sich eine Grenze,
verschieben sich Faktoren und Abzugsbetraege mit, damit der Tarif an den
Grenzen nicht springt. Eine Zeile je Jahr haelt zusammen, was nur zusammen
stimmt. Der Lader (`lade_est_tarif.py`) prueft genau das: An jeder Zonengrenze
darf die Steuer um hoechstens einen Euro steigen — ein Zahlendreher faellt
dort auf und nicht erst in einem Bescheid.

Keine Fremdschluessel, keine Mandantenspalte: Der Tarif gilt fuer alle.

Revision ID: 0036
Revises: 0035
"""
from __future__ import annotations

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE est_tarif (
            veranlagungszeitraum INTEGER PRIMARY KEY,
            grundfreibetrag      INTEGER NOT NULL,
            zone2_bis            INTEGER NOT NULL,
            zone2_faktor         NUMERIC(15,2) NOT NULL,
            zone2_summand        NUMERIC(15,2) NOT NULL,
            zone3_bis            INTEGER NOT NULL,
            zone3_faktor         NUMERIC(15,2) NOT NULL,
            zone3_summand        NUMERIC(15,2) NOT NULL,
            zone3_sockel         NUMERIC(15,2) NOT NULL,
            zone4_bis            INTEGER NOT NULL,
            zone4_satz           NUMERIC(5,4) NOT NULL,
            zone4_abzug          NUMERIC(15,2) NOT NULL,
            zone5_satz           NUMERIC(5,4) NOT NULL,
            zone5_abzug          NUMERIC(15,2) NOT NULL,
            rechtsgrundlage      TEXT NOT NULL,
            fundstelle           TEXT NOT NULL,
            verifiziert          BOOLEAN NOT NULL DEFAULT FALSE,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (veranlagungszeitraum BETWEEN 2000 AND 2100),
            CHECK (0 < grundfreibetrag AND grundfreibetrag < zone2_bis
                   AND zone2_bis < zone3_bis AND zone3_bis < zone4_bis),
            CHECK (0 < zone4_satz AND zone4_satz < zone5_satz AND zone5_satz < 1)
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE est_tarif IS "
        "'Einkommensteuertarif je Veranlagungszeitraum: Zonengrenzen, Faktoren "
        "und Abzugsbetraege aus § 32a Abs. 1 EStG. Eine Zeile je Jahr. "
        "verifiziert=true nur, wenn die Zeile gegen den Gesetzestext der "
        "genannten Fundstelle geprueft ist. Geladen von lade_est_tarif.py.'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS est_tarif")

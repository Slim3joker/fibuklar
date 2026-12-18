"""E-Rechnung: empfangene XRechnungen und ZUGFeRD-Dokumente

Revision ID: 0008
Revises: 0007
Create Date: 2026-08-25

Rechtsgrundlage: § 14 Abs. 1 S. 2 UStG. Seit dem 01.01.2025 muss jeder
B2B-Unternehmer E-Rechnungen EMPFANGEN können. Der Versand wird ab 2027
schrittweise Pflicht — der ist hier noch nicht abgebildet (MVP1).

Das Datenmodell folgt docs/E_RECHNUNG.md, weicht aber an drei Stellen bewusst
davon ab. Alle drei Abweichungen gehen auf Befunde des Spec-Reviews zurück:

ERECH-04 — Kein `verkaeufer_leitweg`. Die Leitweg-ID ist eine Referenz des
  KÄUFERS (BT-10, Käuferreferenz) und stammt aus dem Behördenkontext. Ein
  Verkäufer hat keine. Das Feld hätte nie gefüllt werden können.

ERECH-05 — Kein `raw_xml TEXT` in der Datenbank. Das Original gehört in den
  Objektspeicher, wo die Aufbewahrung und die Unveränderbarkeit bereits
  geregelt sind: Es wird als ganz normaler Beleg abgelegt, mit SHA-256 und
  Prüfung beim Abruf. Eine zweite Kopie in einer TEXT-Spalte wäre eine zweite
  Wahrheit ohne Prüfsumme.

ERECH-01 — Das Profil wird gespeichert UND bewertet. Die ZUGFeRD-Profile
  MINIMUM und BASIC WL erfüllen die gesetzliche Definition einer E-Rechnung
  nicht; sie enthalten zu wenige Pflichtangaben. Wer eine solche Datei
  bekommt, hat keine E-Rechnung im Rechtssinne erhalten — und das muss die
  Anwendung sagen, statt es zu verschweigen.
"""
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE erech_rechnung (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id          UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,

            -- Das Original liegt im Belegarchiv, nicht hier. Dort sind
            -- Prüfsumme, Aufbewahrung und Unveränderbarkeit bereits geregelt.
            beleg_id            UUID NOT NULL REFERENCES beleg(id) ON DELETE RESTRICT,

            richtung            TEXT NOT NULL DEFAULT 'EMPFANG'
                                CHECK (richtung IN ('EMPFANG', 'VERSAND')),

            -- Syntax und Profil getrennt: Die Syntax sagt, wie gelesen wird,
            -- das Profil, wie viel drinsteht.
            syntax              TEXT NOT NULL CHECK (syntax IN ('CII', 'UBL')),
            profil_urn          TEXT,
            profil_name         TEXT,

            -- ERECH-01: Erfüllt diese Datei die gesetzliche Definition?
            -- NULL heißt "noch nicht bewertet", nicht "ja".
            ist_erechnung       BOOLEAN,
            erechnung_begruendung TEXT,

            rechnungsnummer     TEXT,
            rechnungsdatum      DATE,
            leistungsdatum      DATE,
            leistung_von        DATE,
            leistung_bis        DATE,
            faellig_am          DATE,

            verkaeufer_name     TEXT,
            -- Verschlüsselt wie alle USt-IdNr (SECURITY.md §1)
            verkaeufer_ustid_enc BYTEA,
            verkaeufer_land     CHAR(2),

            kaeufer_name        TEXT,
            -- Referenz des Käufers (BT-10). Im B2G-Kontext die Leitweg-ID,
            -- im B2B meist eine Bestellnummer oder gar nichts.
            kaeufer_referenz    TEXT,

            betrag_netto        NUMERIC(15,2),
            betrag_ust          NUMERIC(15,2),
            betrag_brutto       NUMERIC(15,2),
            waehrung            CHAR(3) DEFAULT 'EUR',

            -- Was der Parser NICHT lesen konnte. Sichtbar statt still fehlend.
            fehlende_felder     TEXT[],

            gebucht_als         UUID REFERENCES buchung(id) ON DELETE SET NULL,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),

            UNIQUE (mandant_id, beleg_id)
        );
        CREATE INDEX ix_erech_mandant ON erech_rechnung (mandant_id, rechnungsdatum);
        CREATE INDEX ix_erech_ungebucht ON erech_rechnung (mandant_id)
            WHERE gebucht_als IS NULL;

        COMMENT ON TABLE erech_rechnung IS
            'Aus einer E-Rechnung ausgelesene Daten. Das Original liegt als Beleg '
            'im Archiv — § 14 Abs. 1 S. 2 UStG, Empfangspflicht seit 01.01.2025.';
        COMMENT ON COLUMN erech_rechnung.ist_erechnung IS
            'FALSE bei Profilen wie MINIMUM oder BASIC WL: formal eine Datei, aber '
            'keine E-Rechnung im Sinne des § 14 UStG (Befund ERECH-01).';
        COMMENT ON COLUMN erech_rechnung.fehlende_felder IS
            'Felder, die der Parser nicht lesen konnte. Sichtbar zu machen ist '
            'wichtiger, als eine Luecke stillschweigend mit einer Null zu fuellen.';
        """
    )

    op.execute(
        """
        CREATE TABLE erech_steuersatz (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            rechnung_id     UUID NOT NULL REFERENCES erech_rechnung(id) ON DELETE CASCADE,

            -- Kategorie nach EN 16931 (UNTDID 5305): S = Regelsatz,
            -- AE = Reverse Charge, Z = Nullsatz, E = befreit, K = ig. Lieferung
            kategorie       TEXT,
            satz            NUMERIC(5,2),
            bemessung       NUMERIC(15,2),
            steuerbetrag    NUMERIC(15,2),
            befreiungsgrund TEXT
        );
        CREATE INDEX ix_erech_steuer ON erech_steuersatz (rechnung_id);

        COMMENT ON TABLE erech_steuersatz IS
            'Steueraufteilung der Rechnung je Satz. Eine Rechnung kann mehrere '
            'Saetze enthalten — genau deshalb ist die Buchung kopf- und '
            'positionsbasiert aufgebaut.';
        """
    )

    op.execute(
        """
        CREATE TABLE erech_position (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            rechnung_id         UUID NOT NULL REFERENCES erech_rechnung(id) ON DELETE CASCADE,
            position_nr         INTEGER,
            bezeichnung         TEXT,
            menge               NUMERIC(15,4),
            einheit             TEXT,
            einzelpreis         NUMERIC(15,4),
            zeilenbetrag        NUMERIC(15,2),
            steuer_kategorie    TEXT,
            steuersatz          NUMERIC(5,2),
            -- Vorschlag aus einer Regel; der Mensch bestaetigt ihn.
            vorgeschlagenes_konto VARCHAR(10)
        );
        CREATE INDEX ix_erech_position ON erech_position (rechnung_id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS erech_position;
        DROP TABLE IF EXISTS erech_steuersatz;
        DROP TABLE IF EXISTS erech_rechnung;
        """
    )

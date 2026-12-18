"""Bankumsätze einlesen und zuordnen (B1, B3, B5).

Der Punkt, an dem eine Betriebsprüfung wirklich hängt, ist die Kette
**Beleg ↔ Buchung ↔ Zahlung**. Die ersten beiden Glieder gibt es; das dritte
fehlte. Bei der Einnahmen-Überschuss-Rechnung ist es sogar das wichtigste:
Nach § 11 EStG zählt der Zahlungszeitpunkt, und der steht im Kontoauszug.

**Staging, keine Buchungen.** Ein eingelesener Umsatz ist ein Vorschlag, kein
Geschäftsvorfall. Er wird erst zur Buchung, wenn ein Mensch bestätigt hat —
und Buchungen sind unveränderbar, ein automatisch erzeugter Fehler wäre nur
noch per Storno korrigierbar. Deshalb eine eigene Tabelle mit Status, die
verändert und gelöscht werden darf.

**Was NICHT gespeichert wird: die Rohzeile.** Naheliegend wäre, die
ursprüngliche CSV-Zeile mitzuführen. Dagegen sprechen zwei Dinge. Erstens
enthielte sie regelmäßig die IBAN der Gegenseite, und SECURITY.md verlangt für
IBANs Verschlüsselung auf Anwendungsebene — eine unverschlüsselte Kopie in
einem JSONB-Feld wäre ein Widerspruch zur eigenen Regel. Zweitens ist der
CSV-Export nicht der Beleg; der Beleg ist der Kontoauszug, und den hat die
Nutzerin. Gespeichert werden deshalb nur die zugeordneten Felder. Damit ein
Import trotzdem nachvollziehbar bleibt, stehen Dateiname, Prüfsumme und die
verwendete Spaltenzuordnung am Importlauf.

**Doppelte Umsätze.** Zwei Dateien überschneiden sich fast immer — wer im
Februar und im März exportiert, hat den Februar zweimal. Eine Zeile trägt
deshalb einen Vergleichswert aus Datum, Betrag, Verwendungszweck und
Gegenseite. Er ist bewusst **nicht** eindeutig: Zwei gleiche Zahlungen am
selben Tag sind ein zulässiger Vorgang, keine Dublette. Der Abgleich zählt
deshalb, wie oft ein Wert schon vorliegt, und übernimmt nur den Überschuss.

Revision ID: 0016
Revises: 0015
"""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE bank_import (
            id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id     UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,

            dateiname      TEXT NOT NULL,
            -- Prüfsumme der eingelesenen Datei. Derselbe Export ein zweites Mal
            -- ist fast immer ein Versehen und wird abgewiesen.
            datei_hash     CHAR(64) NOT NULL,

            -- Auf welches Sachkonto die Umsätze gehören: 1200 Bank, 1000 Kasse
            -- oder ein zweites Bankkonto. Ohne diese Angabe liesse sich ein
            -- zweites Konto nicht getrennt führen.
            sachkonto_nr   VARCHAR(10) NOT NULL CHECK (sachkonto_nr ~ '^[0-9]{4,10}$'),

            -- Welche Spalte der Datei welches Feld gefüllt hat. Ohne diese
            -- Angabe ist ein Import im Nachhinein nicht mehr erklärbar.
            spaltenzuordnung JSONB NOT NULL,
            trennzeichen   TEXT,
            kodierung      TEXT,

            zeilen_gelesen   INTEGER NOT NULL DEFAULT 0,
            zeilen_neu       INTEGER NOT NULL DEFAULT 0,
            zeilen_dublette  INTEGER NOT NULL DEFAULT 0,
            zeilen_fehler    INTEGER NOT NULL DEFAULT 0,

            importiert_am  TIMESTAMPTZ NOT NULL DEFAULT now(),
            importiert_von UUID,
            UNIQUE (mandant_id, datei_hash)
        );
        CREATE INDEX ix_bank_import_mandant ON bank_import (mandant_id, importiert_am DESC);

        COMMENT ON TABLE bank_import IS
            'Ein Einlesevorgang. Haelt fest, welche Datei mit welcher '
            'Spaltenzuordnung gelesen wurde — sonst ist ein Import spaeter nicht '
            'mehr erklaerbar.';
        """
    )

    op.execute(
        """
        CREATE TABLE bank_umsatz (
            id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id     UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            import_id      UUID NOT NULL REFERENCES bank_import(id) ON DELETE RESTRICT,
            sachkonto_nr   VARCHAR(10) NOT NULL,

            buchungstag    DATE NOT NULL,
            -- Vorzeichenbehaftet wie im Kontoauszug: negativ ist Geld raus.
            -- Ein Betragsfeld ohne Vorzeichen zwaenge dazu, die Richtung
            -- woanders zu fuehren — und genau dort ginge sie verloren.
            betrag         NUMERIC(15,2) NOT NULL,
            waehrung       CHAR(3) NOT NULL DEFAULT 'EUR',

            verwendungszweck TEXT,
            gegenpartei      TEXT,

            -- OFFEN heisst: wartet auf einen Menschen. Das ist der Normalfall
            -- direkt nach dem Import.
            status         TEXT NOT NULL DEFAULT 'OFFEN'
                               CHECK (status IN ('OFFEN', 'GEBUCHT', 'IGNORIERT')),
            buchung_id     UUID REFERENCES buchung(id) ON DELETE RESTRICT,
            ignoriert_grund TEXT,

            -- Vergleichswert fuer den Dublettenabgleich. Bewusst NICHT
            -- eindeutig: zwei gleiche Zahlungen am selben Tag sind ein
            -- zulaessiger Vorgang.
            vergleichswert CHAR(64) NOT NULL,

            created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),

            -- Ein gebuchter Umsatz braucht die Buchung, ein offener darf keine
            -- haben. Sonst entstuende ein Zustand, den keine Ansicht erklaert.
            CHECK (
                (status = 'GEBUCHT' AND buchung_id IS NOT NULL)
                OR (status <> 'GEBUCHT' AND buchung_id IS NULL)
            )
        );
        CREATE INDEX ix_bank_umsatz_offen
            ON bank_umsatz (mandant_id, status, buchungstag);
        CREATE INDEX ix_bank_umsatz_vergleich
            ON bank_umsatz (mandant_id, sachkonto_nr, vergleichswert);

        COMMENT ON TABLE bank_umsatz IS
            'Eingelesener Kontoumsatz — ein Vorschlag, kein Geschaeftsvorfall. '
            'Wird erst zur Buchung, wenn ein Mensch bestaetigt hat. Deshalb '
            'aenderbar, anders als buchung (§ 146 Abs. 4 AO).';
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS bank_umsatz;")
    op.execute("DROP TABLE IF EXISTS bank_import;")

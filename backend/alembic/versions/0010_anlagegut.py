"""Anlagegüter und Abschreibung (§ 6 Abs. 2, § 6 Abs. 2a, § 7 EStG).

Ein Laptop für 1.400 € ist im Jahr des Kaufs nicht in voller Höhe Aufwand.
Er wird über seine Nutzungsdauer verteilt — das ist die Abschreibung. Wie
verteilt wird, hängt am Wert:

    bis 250 €        sofort als Aufwand, kein Verzeichnis nötig
    250,01–800 €     Sofortabschreibung als geringwertiges Wirtschaftsgut,
                     § 6 Abs. 2 EStG — mit Verzeichnispflicht
    250,01–1.000 €   wahlweise Sammelposten über 5 Jahre, § 6 Abs. 2a EStG
    darüber          lineare AfA über die Nutzungsdauer, § 7 EStG,
                     im Anschaffungsjahr monatsgenau

Diese Grenzen ändert der Gesetzgeber. 2018 stieg die GWG-Grenze von 410 auf
800 €. Deshalb stehen sie NICHT im Code, sondern in `afa_grenze` — mit
Gültigkeitszeitraum, Rechtsgrundlage und `verifiziert`-Kennzeichen, wie die
Steuerschlüssel. Wer 2027 eine neue Grenze bekommt, ändert eine CSV-Zeile;
alte Anlagegüter behalten die Grenze ihres Anschaffungsjahres.

Bewusst NICHT gespeichert: kumulierte AfA und Restbuchwert. Die Spezifikation
sah beide als Spalten vor. Gespeicherte Summen laufen aber irgendwann
auseinander — jemand bucht eine AfA per Hand, ein Lauf bricht in der Mitte ab,
und ab da stimmt das Feld nicht mehr mit den Buchungen überein. Beide Werte
ergeben sich exakt aus `afa_lauf`: Restbuchwert = AK minus Summe der
gebuchten AfA. Dasselbe Muster wie beim Stornostatus, der auch abgeleitet
und nicht gespeichert wird.

Revision ID: 0010
Revises: 0009
"""
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Wertgrenzen
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE afa_grenze (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            schluessel      TEXT NOT NULL,
            betrag          NUMERIC(15,2) NOT NULL,
            gueltig_ab      DATE NOT NULL,
            gueltig_bis     DATE,
            rechtsgrundlage TEXT NOT NULL,
            verifiziert     BOOLEAN NOT NULL DEFAULT FALSE,
            quelle          TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (betrag >= 0),
            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab)
        );

        -- Eine Grenze darf sich zeitlich nicht selbst ueberlappen. Sonst
        -- haengt es von der Sortierung ab, welche gilt — und dieselbe
        -- Anschaffung bekaeme je nach Abfrage eine andere AfA-Methode.
        CREATE EXTENSION IF NOT EXISTS btree_gist;
        ALTER TABLE afa_grenze ADD CONSTRAINT ex_afa_grenze_ueberlappung
            EXCLUDE USING gist (
                schluessel WITH =,
                daterange(gueltig_ab, gueltig_bis, '[]') WITH &&
            );
        """
    )

    # ------------------------------------------------------------------
    # Abschreibungsmethoden
    # ------------------------------------------------------------------
    # Die Unterschiede zwischen den Methoden sind Daten, keine if-Kette:
    # ob monatsgenau gerechnet wird, ueber wie viele Jahre, auf welches
    # Konto gebucht wird und ob ein Verzeichnis zu fuehren ist.
    #
    # `pro_rata` ist der Punkt, an dem sich lineare AfA und Sammelposten
    # unterscheiden: Die lineare AfA beginnt im AnschaffungsMONAT
    # (§ 7 Abs. 1 Satz 4 EStG), der Sammelposten wird dagegen im Jahr der
    # Bildung mit vollem Fuenftel aufgeloest.
    op.execute(
        """
        CREATE TABLE afa_methode (
            schluessel         TEXT PRIMARY KEY,
            bezeichnung        TEXT NOT NULL,
            erlaeuterung       TEXT,
            pro_rata           BOOLEAN NOT NULL,
            dauer_jahre        INTEGER,    -- NULL = aus der Nutzungsdauer
            aufwandskonto      TEXT NOT NULL,
            anlagekonto        TEXT,       -- NULL = der Nutzer waehlt
            verzeichnispflicht BOOLEAN NOT NULL,
            reihenfolge        INTEGER NOT NULL,
            rechtsgrundlage    TEXT NOT NULL,
            verifiziert        BOOLEAN NOT NULL DEFAULT FALSE,
            created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (dauer_jahre IS NULL OR dauer_jahre > 0)
        );
        """
    )

    # ------------------------------------------------------------------
    # Nutzungsdauern
    # ------------------------------------------------------------------
    # Vorschlagswerte aus der amtlichen AfA-Tabelle. Ein Vorschlag, keine
    # Vorgabe: Die betriebsgewoehnliche Nutzungsdauer haengt am
    # tatsaechlichen Einsatz, und abweichen darf man begruendet.
    op.execute(
        """
        CREATE TABLE afa_nutzungsdauer (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            stichwort       TEXT NOT NULL,
            jahre           INTEGER NOT NULL,
            anlagekonto     TEXT,
            aufwandskonto   TEXT,
            fundstelle      TEXT NOT NULL,
            verifiziert     BOOLEAN NOT NULL DEFAULT FALSE,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (jahre > 0 AND jahre <= 100)
        );
        CREATE INDEX ix_afa_nutzungsdauer_stichwort ON afa_nutzungsdauer (stichwort);
        """
    )

    # ------------------------------------------------------------------
    # Das Anlagegut
    # ------------------------------------------------------------------
    # Diese Tabelle ist zugleich das Verzeichnis nach § 4 Abs. 3 Satz 5 EStG
    # und — fuer geringwertige Wirtschaftsgueter — nach § 6 Abs. 2 Satz 4
    # EStG. Deshalb sind Anschaffungsdatum und Anschaffungskosten Pflicht:
    # genau die beiden Angaben verlangt das Gesetz.
    op.execute(
        """
        CREATE TABLE anlagegut (
            id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id             UUID NOT NULL REFERENCES mandant(id)
                                       ON DELETE RESTRICT,
            inventarnummer         INTEGER NOT NULL,
            bezeichnung            TEXT NOT NULL,
            anschaffungsdatum      DATE NOT NULL,
            ak_hk_netto            NUMERIC(15,2) NOT NULL,
            nutzungsdauer_jahre    INTEGER,
            afa_methode            TEXT NOT NULL REFERENCES afa_methode(schluessel)
                                       ON DELETE RESTRICT,
            anlagekonto            TEXT NOT NULL,
            aufwandskonto          TEXT NOT NULL,

            -- Der Kaufbeleg und die Anschaffungsbuchung, soweit vorhanden.
            beleg_id               UUID REFERENCES beleg(id) ON DELETE RESTRICT,
            anschaffungsbuchung_id UUID REFERENCES buchung(id) ON DELETE RESTRICT,

            -- Abgang: verkauft, entnommen, verschrottet. Ab dann laeuft
            -- keine AfA mehr.
            abgang_datum           DATE,
            abgang_grund           TEXT,

            notiz                  TEXT,
            created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by             UUID REFERENCES benutzer(id),

            UNIQUE (mandant_id, inventarnummer),
            CHECK (ak_hk_netto > 0),
            CHECK (nutzungsdauer_jahre IS NULL OR nutzungsdauer_jahre > 0),
            CHECK (abgang_datum IS NULL OR abgang_datum >= anschaffungsdatum)
        );
        CREATE INDEX ix_anlagegut_mandant ON anlagegut (mandant_id, anschaffungsdatum);
        """
    )

    # ------------------------------------------------------------------
    # Der AfA-Lauf
    # ------------------------------------------------------------------
    # Ein Eintrag je Anlagegut und Jahr, mit der erzeugten Buchung. Das
    # UNIQUE ist die eigentliche Absicherung: Buchungen sind unveraenderbar,
    # eine doppelte AfA liesse sich nur noch stornieren, nicht loeschen. Ein
    # zweiter Lauf ueber dasselbe Jahr laeuft deshalb ins Leere statt in eine
    # zweite Buchung.
    op.execute(
        """
        CREATE TABLE afa_lauf (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            anlagegut_id  UUID NOT NULL REFERENCES anlagegut(id) ON DELETE RESTRICT,
            jahr          INTEGER NOT NULL,
            betrag        NUMERIC(15,2) NOT NULL,
            monate        INTEGER NOT NULL,
            buchung_id    UUID NOT NULL REFERENCES buchung(id) ON DELETE RESTRICT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by    UUID REFERENCES benutzer(id),
            UNIQUE (anlagegut_id, jahr),
            CHECK (betrag >= 0),
            CHECK (monate BETWEEN 0 AND 12)
        );
        CREATE INDEX ix_afa_lauf_anlagegut ON afa_lauf (anlagegut_id);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS afa_lauf;")
    op.execute("DROP TABLE IF EXISTS anlagegut;")
    op.execute("DROP TABLE IF EXISTS afa_nutzungsdauer;")
    op.execute("DROP TABLE IF EXISTS afa_methode;")
    op.execute("DROP TABLE IF EXISTS afa_grenze;")

"""BWA-Gliederung: Gruppen, Kontenbereiche und die wirtschaftliche Zuordnung.

Eine BWA fasst hunderte Konten zu einer knappen Kaskade zusammen:
Erlöse minus Wareneinsatz ergibt den Rohertrag, minus die Kostenblöcke das
Betriebsergebnis. Die Kaskade selbst ist Allgemeingut. Welches Konto in
welchen Block gehört, ist es nicht: Die maßgebliche Zuordnung stammt bei
DATEV aus dem Standard-BWA-Schema, und das liegt hier nicht geprüft vor.

Deshalb ist die Zuordnung **Daten, kein Code**. Sie steht in zwei Tabellen,
kommt aus einer CSV und trägt — wie Steuerschlüssel und Konten — ein
`verifiziert`-Kennzeichen. Was nicht zugeordnet ist, verschwindet nicht,
sondern erscheint in der Auswertung sichtbar als "noch nicht zugeordnet".
Eine Auswertung, die stillschweigend Konten unterschlägt, ist schlimmer als
gar keine: Sie stimmt scheinbar.

Zusätzlich wird `wirtschaftliche_zuordnung_wj_id` nachgetragen. Das Feld gibt
es seit 0001, gesetzt wurde es nie — alle Aggregationen liefen bisher über das
Buchungsdatum. Für die 10-Tage-Regel des § 11 EStG ist das falsch.

Revision ID: 0009
Revises: 0008
"""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Die Gruppen der Kaskade
    # ------------------------------------------------------------------
    # `stufe` sagt, an welcher Zwischensumme die Gruppe haengt. Damit ist die
    # Kaskade Daten und keine if-Kette im Dienst: Kommt eine Gruppe hinzu,
    # ordnet sie sich selbst ein.
    #
    # `art` ist NICHT das Vorzeichen. Das Vorzeichen ergibt sich aus Soll und
    # Haben der Buchung. Erloesschmaelerungen etwa stehen auf Ertragskonten,
    # werden aber im Soll gebucht und mindern die Erloese dadurch von selbst.
    # Ein zusaetzliches Vorzeichen im Schema wuerde sie doppelt umdrehen.
    op.execute(
        """
        CREATE TABLE bwa_gruppe (
            schluessel   TEXT PRIMARY KEY,
            bezeichnung  TEXT NOT NULL,
            art          TEXT NOT NULL CHECK (art IN ('ERTRAG','AUFWAND')),
            stufe        TEXT NOT NULL CHECK (stufe IN (
                             'GESAMTLEISTUNG',
                             'ROHERTRAG',
                             'BETRIEBLICHER_ROHERTRAG',
                             'BETRIEBSERGEBNIS',
                             'VORLAEUFIGES_ERGEBNIS')),
            reihenfolge  INTEGER NOT NULL,
            erlaeuterung TEXT,
            verifiziert  BOOLEAN NOT NULL DEFAULT FALSE,
            quelle       TEXT,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE UNIQUE INDEX ux_bwa_gruppe_reihenfolge ON bwa_gruppe (reihenfolge);
        """
    )

    # ------------------------------------------------------------------
    # Kontenbereiche je Gruppe
    # ------------------------------------------------------------------
    # Bereiche statt Einzelzuordnungen: Der SKR03 ist nach Hunderterbloecken
    # aufgebaut, und ein Bereich ueberlebt es, wenn ein Konto hinzukommt.
    #
    # Verglichen wird als Text, nicht als Zahl. Kontonummern sind VARCHAR(10)
    # und duerfen fuehrende Nullen haben; '0800' < '4000' stimmt als Text,
    # eine Umwandlung nach Integer wuerde bei automatisch erzeugten Konten
    # mit laengerer Nummer scheitern. Deshalb der CHECK auf gleiche Laenge:
    # Ein Bereich von '400' bis '4999' waere als Textvergleich sinnlos.
    op.execute(
        """
        CREATE TABLE bwa_bereich (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            gruppe       TEXT NOT NULL REFERENCES bwa_gruppe(schluessel)
                             ON DELETE RESTRICT,
            von          VARCHAR(10) NOT NULL,
            bis          VARCHAR(10) NOT NULL,
            verifiziert  BOOLEAN NOT NULL DEFAULT FALSE,
            quelle       TEXT,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (von ~ '^[0-9]{4,10}$' AND bis ~ '^[0-9]{4,10}$'),
            CHECK (length(von) = length(bis)),
            CHECK (bis >= von)
        );
        CREATE INDEX ix_bwa_bereich_gruppe ON bwa_bereich (gruppe);
        CREATE INDEX ix_bwa_bereich_von_bis ON bwa_bereich (von, bis);
        """
    )

    # Ein Konto darf nur in einer Gruppe landen — sonst zaehlt die BWA es
    # doppelt, und das faellt erst auf, wenn die Summen nicht mehr aufgehen.
    # Eine EXCLUDE-Bedingung waere das saubere Mittel, aber PostgreSQL kennt
    # keinen eingebauten Bereichstyp fuer Text. Statt einen eigenen Typ samt
    # btree_gist einzufuehren, prueft der Lader die Ueberschneidungsfreiheit
    # beim Einspielen und ein Test prueft sie gegen die geladenen Daten.
    # Die Pruefung liegt damit dort, wo die Zuordnung entsteht.

    # ------------------------------------------------------------------
    # Wirtschaftliche Zuordnung
    # ------------------------------------------------------------------
    # Das Feld gibt es seit 0001, gesetzt wurde es nie. Der naheliegende
    # Griff waere ein UPDATE, das die bestehenden Buchungen nachtraegt —
    # und genau den wehrt `trg_buchung_unveraenderbar` ab. Zu Recht: Eine
    # gebuchte Zeile wird nicht angefasst, auch nicht von einer Migration.
    #
    # Die Auswertungen lesen das Feld deshalb als
    #     COALESCE(wirtschaftliche_zuordnung_wj_id, wj_id)
    # und der Buchungsdienst setzt es beim INSERT. Alte Buchungen behalten
    # ihr Wirtschaftsjahr, neue koennen abweichen — ohne dass je eine Zeile
    # veraendert wird. Dasselbe Muster wie beim Stornostatus, der auch
    # abgeleitet und nicht gespeichert wird.
    op.execute(
        """
        CREATE INDEX ix_buchung_wirtschaftliche_zuordnung
            ON buchung (COALESCE(wirtschaftliche_zuordnung_wj_id, wj_id));
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_buchung_wirtschaftliche_zuordnung;")
    op.execute("DROP TABLE IF EXISTS bwa_bereich;")
    op.execute("DROP TABLE IF EXISTS bwa_gruppe;")

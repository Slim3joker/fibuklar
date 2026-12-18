"""Kategorien in Alltagssprache — die Einsteigerebene ueber dem Kontenrahmen.

Wer zum ersten Mal bucht, weiss nicht, was ein Sollkonto ist. Er weiss, dass er
Papier gekauft hat. Die Buchungsmaske verlangte bisher Konto, Seite, Betrag und
Buchungsschluessel — das ist die Denkweise von DATEV, und sie setzt genau das
Fachwissen voraus, dessen Fehlen dieses Produkt ausgleichen will.

Diese Tabelle ist die Uebersetzung: „Buerobedarf" statt 4930, „Fachliteratur"
statt 4940. Sie ist eine **Anzeigeebene**, kein zweiter Buchungsweg. Gebucht
wird weiterhin ueber `buchung` und `buchungsposition`; die Kategorie liefert nur
das Konto. Ein eigener Rechenweg waere die zweite Wahrheit neben der ersten.

**Die Zuordnung Kategorie → Konto ist eine Entscheidung, keine belegte
Tatsache.** Deshalb steht sie hier als Daten mit `verifiziert` und `quelle`
und nicht als Abbildung im Code. Sie wird als **ungeprueft** ausgeliefert und
in der Oberflaeche auch so gekennzeichnet: Ob Fortbildungskosten auf 4945
gehoeren, ist eine fachliche Aussage, und die Bezeichnungen im geladenen SKR03
stammen ihrerseits aus einer maschinellen Auswertung — mehrere davon sind
sichtbar verstuemmelt („Buerobedar f", „Gas, Strom, Wasse r").

Kein Steuerschluessel an der Ausgabenkategorie, und das ist Absicht: Welcher
Steuersatz gilt, steht auf der Rechnung des Lieferanten und nicht an der Art
der Ausgabe. Ein Vorschlag an der Kategorie waere eine Behauptung ueber fremde
Rechnungen. Bei Erloesen ist es umgekehrt — dort traegt das Konto den Satz
bereits im eigenen Namen (8400 „Erloese 19 % USt"), und der Vorschlag ist aus
der Kontobezeichnung ableitbar.

Rechtlicher Bezug: § 4 Abs. 3 EStG (Einnahmen-Ueberschuss-Rechnung). In welche
Zeile der Anlage EUeR eine Kategorie fuehrt, wird NICHT hier gespeichert,
sondern zur Laufzeit aus `eur_mapping` ermittelt. Eine zweite Zuordnung neben
der jahrgangsbezogenen waere spaetestens beim naechsten Formularjahrgang falsch.

Revision ID: 0015
Revises: 0014
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE kategorie (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            schluessel    TEXT NOT NULL UNIQUE,
            bezeichnung   TEXT NOT NULL,
            erlaeuterung  TEXT,

            -- AUSGABE und EINNAHME sind das, was der Nutzer waehlt.
            -- ZAHLUNGSWEG ist die Gegenseite: Bank oder Kasse. Sie steht in
            -- derselben Tabelle, weil sie derselben Regel folgt — ein
            -- Klartextname vor einer Kontonummer.
            richtung      TEXT NOT NULL
                              CHECK (richtung IN ('AUSGABE', 'EINNAHME', 'ZAHLUNGSWEG')),

            -- Kein Fremdschluessel auf konto: Der eindeutige Index dort ist
            -- partiell (nur mandant_id IS NULL) und taugt nicht als Ziel.
            -- Der Lader prueft die Existenz stattdessen beim Einlesen.
            konto_nr      VARCHAR(10) NOT NULL CHECK (konto_nr ~ '^[0-9]{4,10}$'),

            -- Nur bei Erloesen gefuellt, siehe Modul-Docstring.
            steuerschluessel_vorschlag TEXT,

            -- Freitext fuer die Suche in der Maske: „papier toner stifte".
            suchbegriffe  TEXT,
            reihenfolge   SMALLINT NOT NULL DEFAULT 100,

            gueltig_ab    DATE NOT NULL DEFAULT DATE '2020-01-01',
            gueltig_bis   DATE,

            verifiziert   BOOLEAN NOT NULL DEFAULT FALSE,
            quelle        TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),

            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab)
        );

        CREATE INDEX ix_kategorie_richtung ON kategorie (richtung, reihenfolge);

        COMMENT ON TABLE kategorie IS
            'Alltagssprachliche Ebene ueber dem SKR03. Anzeigeebene, kein zweiter '
            'Buchungsweg — gebucht wird ueber buchung/buchungsposition. Die '
            'Zuordnung zum Konto ist eine Entscheidung und wird ungeprueft '
            'ausgeliefert (§ 4 Abs. 3 EStG).';
        COMMENT ON COLUMN kategorie.steuerschluessel_vorschlag IS
            'Nur bei Erloesen. Bei Ausgaben steht der Steuersatz auf der Rechnung '
            'des Lieferanten, nicht an der Art der Ausgabe.';
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS kategorie;")

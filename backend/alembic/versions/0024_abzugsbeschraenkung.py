"""Beschraenkt abziehbare Betriebsausgaben: Bewirtung und Geschenke (S6.14).

§ 4 Abs. 5 S. 1 EStG nimmt bestimmte Betriebsausgaben ganz oder teilweise
vom Abzug aus. Zwei davon kommen bei jedem Freiberufler vor:

    Nr. 2  Bewirtung aus geschaeftlichem Anlass — nur 70 % abziehbar
    Nr. 1  Geschenke an Geschaeftspartner — nur bis zu einer Freigrenze je
           Empfaenger und Wirtschaftsjahr abziehbar (50 EUR seit 2024, davor
           35 EUR); wird sie ueberschritten, entfaellt der Abzug fuer die
           GESAMTE Zuwendung, nicht nur fuer den uebersteigenden Teil

Beide verlangen nach § 4 Abs. 7 EStG, dass die Aufwendungen **einzeln und
getrennt** von den uebrigen Betriebsausgaben aufgezeichnet werden. Eine
Sammelbuchung auf ein allgemeines Aufwandskonto ist ein Aufzeichnungsmangel,
der den Abzug vollstaendig kostet. Deshalb tragen die nicht abziehbaren Teile
eigene Konten (4654, 4635) und jede Bewirtung und jedes Geschenk bekommt hier
einen eigenen Protokollsatz.

Drei Bausteine, nach dem Muster von Migration 0022:

1. `abzugsregel` — die **jahresbezogene Konfiguration**: abziehbarer
   Prozentsatz bzw. Freigrenze, die Konten fuer den abziehbaren und den nicht
   abziehbaren Teil. Als Daten, nicht als Konstante, weil der Gesetzgeber die
   Werte aendert (Geschenke: 35 → 50 EUR zum 01.01.2024, Wachstumschancengesetz;
   Bewirtung: 80 → 70 % zum VZ 2004). Traegt `verifiziert`, wie jede
   Steuertabelle im Projekt.

2. `bewirtung` — das **Protokoll je Bewirtung** mit den Angaben, die
   § 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG verlangt: Ort, Tag, Teilnehmer, Anlass,
   Hoehe. Fehlen sie, ist NICHTS abziehbar (nicht nur 30 %). Bei Bewirtung
   ausschliesslich eigener Mitarbeiter gilt die Kuerzung nicht, deshalb wird
   der Anlass als Art festgehalten (GESCHAEFTLICH / MITARBEITER).

3. `geschenk` — das **Protokoll je Geschenk** mit dem Empfaenger. Ohne
   Empfaenger laesst sich die Freigrenze nicht je Empfaenger und Jahr
   kumulieren — genau das war der Befund ESTG-05 des Spec-Reviews (SPEC § 2:
   „Feld empfaenger_id an der Buchung"). Statt eines Feldes an `buchung`
   haengt der Empfaenger hier an einem eigenen Satz: `buchung` bleibt
   unveraendert, und ein Geschenk ist ein Geschaeftsvorfall mit eigenem
   Nachweis, kein Attribut einer beliebigen Buchung.

Beide Protokolle sind append-only und unveraenderbar (derselbe Trigger wie
`buchung`): Sie sind Teil der Aufzeichnung nach § 4 Abs. 7 EStG. Wirksam ist,
was nicht storniert ist — abgeleitet ueber `buchung_status`, wie ueberall.

Ein Statement je op.execute — siehe Migration 0022.

Revision ID: 0024
Revises: 0023
"""
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Konfiguration: Abzugsregeln je Jahrgang
    #
    # `abziehbar_prozent` (Bewirtung) und `freigrenze` (Geschenke) sind beide
    # nullbar; welche Rechnung gilt, entscheidet die Anwesenheit — wie bei
    # `abschluss_pauschale`. `konto_nicht_abziehbar` ist nullbar, weil die
    # Mitarbeiterbewirtung (100 %) keinen nicht abziehbaren Teil hat.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE abzugsregel (
            id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            art                    TEXT NOT NULL,
            bezeichnung            TEXT NOT NULL,
            gueltig_ab             DATE NOT NULL,
            gueltig_bis            DATE,
            abziehbar_prozent      NUMERIC(5,2),
            freigrenze             NUMERIC(15,2),
            konto_abziehbar        TEXT NOT NULL,
            konto_nicht_abziehbar  TEXT,
            paragraph              TEXT NOT NULL,
            rechtsgrundlage        TEXT NOT NULL,
            fundstelle             TEXT NOT NULL,
            erlaeuterung           TEXT,
            verifiziert            BOOLEAN NOT NULL DEFAULT FALSE,
            created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (abziehbar_prozent IS NULL
                   OR (abziehbar_prozent >= 0 AND abziehbar_prozent <= 100)),
            CHECK (freigrenze IS NULL OR freigrenze >= 0),
            CHECK (abziehbar_prozent IS NOT NULL OR freigrenze IS NOT NULL),
            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab)
        )
        """
    )
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute(
        """
        ALTER TABLE abzugsregel ADD CONSTRAINT ex_abzugsregel_ueberlappung
            EXCLUDE USING gist (
                art WITH =,
                daterange(gueltig_ab, gueltig_bis, '[]') WITH &&
            )
        """
    )
    op.execute(
        "COMMENT ON TABLE abzugsregel IS "
        "'Jahresbezogene Konfiguration der beschraenkt abziehbaren "
        "Betriebsausgaben (S6.14): Bewirtung 70/30 und Geschenke-Freigrenze, "
        "§ 4 Abs. 5 S. 1 Nr. 1 und 2 EStG. Werte als Daten, nicht als "
        "Konstante. verifiziert=false bis gegen Gesetz und DATEV geprueft.'"
    )

    # ------------------------------------------------------------------
    # Protokoll: Bewirtungen
    #
    # Die Nachweisangaben sind bei geschaeftlichem Anlass Pflicht (Satz 2 der
    # Norm). Der CHECK erzwingt sie genau dort — bei reiner Mitarbeiter-
    # bewirtung sind sie freiwillig, weil die Kuerzung nicht greift.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE bewirtung (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id    UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            buchung_id    UUID NOT NULL REFERENCES buchung(id) ON DELETE RESTRICT,
            anlass_art    TEXT NOT NULL
                              CHECK (anlass_art IN ('GESCHAEFTLICH', 'MITARBEITER')),
            brutto        NUMERIC(15,2) NOT NULL CHECK (brutto > 0),
            abziehbar     NUMERIC(15,2) NOT NULL CHECK (abziehbar >= 0),
            ort           TEXT,
            tag           DATE NOT NULL,
            teilnehmer    TEXT,
            anlass        TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by    UUID REFERENCES benutzer(id),
            CHECK (abziehbar <= brutto),
            CHECK (anlass_art <> 'GESCHAEFTLICH'
                   OR (ort IS NOT NULL AND teilnehmer IS NOT NULL AND anlass IS NOT NULL))
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX ux_bewirtung_buchung ON bewirtung (buchung_id)")
    op.execute("CREATE INDEX ix_bewirtung_mandant_tag ON bewirtung (mandant_id, tag)")
    op.execute(
        """
        CREATE TRIGGER trg_bewirtung_unveraenderbar
            BEFORE UPDATE OR DELETE ON bewirtung
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar()
        """
    )
    op.execute(
        "COMMENT ON TABLE bewirtung IS "
        "'Nachweis je Bewirtung (§ 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG): Ort, Tag, "
        "Teilnehmer, Anlass, Hoehe. Append-only, unveraenderbar — Teil der "
        "Aufzeichnung nach § 4 Abs. 7 EStG. Wirksam, wenn die Buchung nicht "
        "storniert ist.'"
    )

    # ------------------------------------------------------------------
    # Protokoll: Geschenke
    #
    # `empfaenger_norm` ist der Schluessel fuer die Kumulierung (klein, ohne
    # Randleerzeichen): „Müller GmbH" und „müller gmbh " sind derselbe
    # Empfaenger. `wert` ist der Betrag, der gegen die Freigrenze zaehlt — netto
    # bei Vorsteuerabzug, sonst brutto (R 4.10 Abs. 3 EStR). `abziehbar` ist
    # die Entscheidung zum Buchungszeitpunkt; sie bleibt als Momentaufnahme
    # stehen, auch wenn ein spaeteres Geschenk die Grenze reisst — dann muss
    # der Nutzer die fruehere Buchung stornieren und neu buchen.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE geschenk (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id      UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            wj_id           UUID NOT NULL REFERENCES wirtschaftsjahr(id) ON DELETE RESTRICT,
            buchung_id      UUID NOT NULL REFERENCES buchung(id) ON DELETE RESTRICT,
            empfaenger      TEXT NOT NULL CHECK (length(btrim(empfaenger)) > 0),
            empfaenger_norm TEXT NOT NULL,
            brutto          NUMERIC(15,2) NOT NULL CHECK (brutto > 0),
            wert            NUMERIC(15,2) NOT NULL CHECK (wert > 0),
            abziehbar       BOOLEAN NOT NULL,
            gegenstand      TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by      UUID REFERENCES benutzer(id),
            CHECK (wert <= brutto)
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX ux_geschenk_buchung ON geschenk (buchung_id)")
    op.execute(
        "CREATE INDEX ix_geschenk_empfaenger"
        " ON geschenk (mandant_id, wj_id, empfaenger_norm)"
    )
    op.execute(
        """
        CREATE TRIGGER trg_geschenk_unveraenderbar
            BEFORE UPDATE OR DELETE ON geschenk
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar()
        """
    )
    op.execute(
        "COMMENT ON TABLE geschenk IS "
        "'Nachweis je Geschenk mit Empfaenger (§ 4 Abs. 5 S. 1 Nr. 1 EStG). "
        "Die Freigrenze wird je (Mandant, Wirtschaftsjahr, empfaenger_norm) "
        "kumuliert. Append-only, unveraenderbar — Aufzeichnung nach "
        "§ 4 Abs. 7 EStG. Wirksam, wenn die Buchung nicht storniert ist.'"
    )

    # ------------------------------------------------------------------
    # Rechte: beide Protokolle sind unveraenderbar (siehe 0022, test_rechte)
    # ------------------------------------------------------------------
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                RAISE NOTICE 'Rolle {ROLLE} fehlt — Rechteschritt uebersprungen.';
                RETURN;
            END IF;
            REVOKE UPDATE, DELETE ON bewirtung FROM {ROLLE};
            REVOKE UPDATE, DELETE ON geschenk FROM {ROLLE};
        END $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS geschenk")
    op.execute("DROP TABLE IF EXISTS bewirtung")
    op.execute("DROP TABLE IF EXISTS abzugsregel")

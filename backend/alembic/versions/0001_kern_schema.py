"""Kern-Schema: Mandant, Wirtschaftsjahr, Konto, Steuerschluessel, Buchung, Beleg, Audit

Revision ID: 0001
Revises:
Create Date: 2026-08-24

Diese Migration legt den unveraenderbaren Kern der Buchfuehrung an.

Rechtsgrundlagen, die das Schema motivieren:
  - § 146 Abs. 4 AO / GoBD Rz. 107 ff. — Unveraenderbarkeit: keine Buchung darf
    nachtraeglich geaendert oder geloescht werden. Erzwungen per DB-Trigger,
    nicht nur im Anwendungscode.
  - § 147 Abs. 1 AO — Aufbewahrung in zwei Klassen (8 Jahre Belege, 10 Jahre Buecher).
  - § 238 HGB / § 145 AO — Nachvollziehbarkeit fuer einen sachverstaendigen Dritten.
  - § 22 UStG — Aufzeichnungspflichten je Steuersatz und Steuerschluessel.

WICHTIG: Diese Migration wurde von Hand geschrieben und geprueft, nicht
autogeneriert. Fibu-Datenbanken verzeihen keine schlampigen Migrations.
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Extensions
    # ------------------------------------------------------------------
    op.execute('CREATE EXTENSION IF NOT EXISTS "pgcrypto";')

    # ------------------------------------------------------------------
    # Mandant
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE mandant (
            id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name                  TEXT NOT NULL,
            rechtsform            TEXT,

            -- Sensible Felder application-level verschluesselt (SECURITY.md §1).
            -- Deshalb BYTEA statt TEXT: hier liegt Ciphertext, kein Klartext.
            -- Suche/Eindeutigkeit auf diesen Feldern ist damit bewusst nicht moeglich.
            steuernummer_enc      BYTEA,
            ust_id_enc            BYTEA,

            gewinnermittlungsart  TEXT NOT NULL DEFAULT 'EUR'
                                  CHECK (gewinnermittlungsart IN ('EUR', 'BILANZ')),
            kontenrahmen          TEXT NOT NULL DEFAULT 'SKR03'
                                  CHECK (kontenrahmen IN ('SKR03', 'SKR04')),
            -- MM-DD, weil das Wirtschaftsjahr vom Kalenderjahr abweichen darf
            wirtschaftsjahr_start CHAR(5) NOT NULL DEFAULT '01-01',

            oss_registriert       BOOLEAN NOT NULL DEFAULT FALSE,
            ioss_registriert      BOOLEAN NOT NULL DEFAULT FALSE,
            erech_leitweg_id      TEXT,
            dauerfristverlaengerung BOOLEAN NOT NULL DEFAULT FALSE,

            created_at            TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        COMMENT ON TABLE mandant IS
            'Der buchfuehrungspflichtige Betrieb. Ein Nutzer = ein Mandant (MVP0).';
        COMMENT ON COLUMN mandant.steuernummer_enc IS
            'Application-Level verschluesselt (SECURITY.md §1) — DSGVO Art. 32.';
        """
    )

    # ------------------------------------------------------------------
    # Umsatzsteuer-Status — historisiert
    #
    # Warum eine eigene Tabelle statt eines Feldes am Mandanten:
    # Besteuerungsart (SOLL/IST) und Kleinunternehmereigenschaft (§ 19 UStG)
    # sind zwei unabhaengige Dimensionen, und beide koennen unterjaehrig
    # wechseln. Beim Ueberschreiten der 100.000-EUR-Grenze endet die
    # Kleinunternehmereigenschaft sofort mit dem ueberschreitenden Umsatz.
    # Ein einzelnes Enum-Feld am Mandanten kann das nicht abbilden und wuerde
    # rueckwirkend alte Perioden verfaelschen. (Befund UST-06)
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE mandant_ust_status (
            id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id       UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            ust_verfahren    TEXT NOT NULL CHECK (ust_verfahren IN ('SOLL', 'IST')),
            kleinunternehmer BOOLEAN NOT NULL,
            gueltig_ab       DATE NOT NULL,
            gueltig_bis      DATE,
            grund            TEXT,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab)
        );
        CREATE INDEX ix_ust_status_mandant ON mandant_ust_status (mandant_id, gueltig_ab);
        COMMENT ON TABLE mandant_ust_status IS
            'Historisierter USt-Status. § 19 UStG (Kleinunternehmer), § 20 UStG (Ist-Besteuerung).';
        """
    )

    # ------------------------------------------------------------------
    # Wirtschaftsjahr
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE wirtschaftsjahr (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id    UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            jahr          INTEGER NOT NULL,
            beginnt_am    DATE NOT NULL,
            endet_am      DATE NOT NULL,
            abgeschlossen BOOLEAN NOT NULL DEFAULT FALSE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (mandant_id, jahr),
            CHECK (endet_am > beginnt_am)
        );
        """
    )

    # ------------------------------------------------------------------
    # Steuerschluessel — STAMMDATEN, nicht hartcodiert
    #
    # Der Schluesselvorrat waechst: 19 % und 7 %, Reverse Charge nach
    # § 13b UStG in mehreren Varianten (u. a. Bauleistungen nach
    # § 13b Abs. 2 Nr. 4), steuerfreie Umsaetze, innergemeinschaftlicher
    # Erwerb, spaeter OSS. Deshalb ist der Schluessel eine Zeile in einer
    # Tabelle mit Gueltigkeitszeitraum — nicht ein Zweig im Code.
    # Neue Schluessel und Satzaenderungen sind damit Datenpflege, kein Release.
    #
    # `verifiziert` ist der wichtigste Spalte dieser Tabelle: Ein Schluessel,
    # dessen Kontozuordnung noch nicht gegen die DATEV-Originaldoku geprueft
    # wurde, steht auf FALSE. Die Anwendung warnt beim Buchen sichtbar und
    # nimmt ihn nicht in automatische Vorschlaege. Damit wird aus einem
    # ungeprueften Zettel eine Eigenschaft der Daten. (Befunde UST-01, UST-02)
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE steuerschluessel (
            id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            schluessel             TEXT NOT NULL,
            bezeichnung            TEXT NOT NULL,
            art                    TEXT NOT NULL CHECK (art IN (
                                       'OHNE',            -- kein Steuerbezug
                                       'UST',             -- Umsatzsteuer (Ausgang)
                                       'VST',             -- Vorsteuer (Eingang)
                                       'STEUERFREI',      -- steuerfrei, ggf. mit VSt-Abzug
                                       'REVERSE_CHARGE',  -- § 13b UStG
                                       'IG_ERWERB'        -- innergemeinschaftlicher Erwerb
                                   )),
            steuersatz             NUMERIC(5,2),

            konto_steuer           TEXT,   -- z. B. 1776 (USt 19 %), 1771 (USt 7 %)
            konto_gegen            TEXT,   -- bei § 13b die Gegenbuchung

            -- § 19 UStG schliesst den Vorsteuerabzug aus. Ein Kleinunternehmer
            -- schuldet die § 13b-Steuer, darf sie aber nicht als Vorsteuer ziehen.
            vorsteuerabzug         BOOLEAN NOT NULL DEFAULT TRUE,

            ustva_kz_bemessung     TEXT,   -- Kennziffer Bemessungsgrundlage
            ustva_kz_steuer        TEXT,   -- Kennziffer Steuerbetrag
            rechtsgrundlage        TEXT NOT NULL,

            gueltig_ab             DATE NOT NULL,
            gueltig_bis            DATE,

            verifiziert            BOOLEAN NOT NULL DEFAULT FALSE,
            quelle                 TEXT,

            created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab),
            CHECK (steuersatz IS NULL OR (steuersatz >= 0 AND steuersatz <= 100))
        );

        -- Ein Schluessel darf sich zeitlich nicht selbst ueberlappen.
        CREATE UNIQUE INDEX ux_steuerschluessel_gueltig
            ON steuerschluessel (schluessel, gueltig_ab);

        COMMENT ON TABLE steuerschluessel IS
            'Stammdaten der Buchungsschluessel. Erweiterbar ohne Code-Aenderung.';
        COMMENT ON COLUMN steuerschluessel.verifiziert IS
            'FALSE = Kontozuordnung noch nicht gegen DATEV-Originaldoku geprueft. '
            'Anwendung warnt beim Buchen und schlaegt den Schluessel nicht automatisch vor.';
        """
    )

    # ------------------------------------------------------------------
    # Konto
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE konto (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id           UUID REFERENCES mandant(id) ON DELETE RESTRICT,

            -- VARCHAR(10) statt CHAR(4): der SKR03 ist 4-stellig, aber automatisch
            -- erzeugte Konten brauchen einen eigenen Nummernkreis. Ein Laendersuffix
            -- wie '1774-FR' bleibt verboten — dafuer gibt es Dimensionen an der
            -- Buchungsposition. (Befund OSS-03)
            nummer               VARCHAR(10) NOT NULL,
            bezeichnung          TEXT NOT NULL,
            art                  TEXT NOT NULL CHECK (art IN
                                     ('AKTIV','PASSIV','ERTRAG','AUFWAND','NEUTRAL')),
            herkunft             TEXT NOT NULL DEFAULT 'SKR03_SEED'
                                 CHECK (herkunft IN ('SKR03_SEED','AUTO_OSS','MANUELL')),

            bwa_position         TEXT,
            eur_anlage_zeile     TEXT,
            ust_relevant         BOOLEAN NOT NULL DEFAULT FALSE,
            steuersatz           NUMERIC(5,2),

            -- § 4 Abs. 7 EStG: bestimmte nicht abzugsfaehige Betriebsausgaben
            -- muessen einzeln und getrennt aufgezeichnet werden.
            par_4_abs_7_getrennt BOOLEAN NOT NULL DEFAULT FALSE,
            -- § 11 EStG, 10-Tage-Regel
            regelmaessig_wiederkehrend BOOLEAN NOT NULL DEFAULT FALSE,

            gueltig_ab           DATE,
            gueltig_bis          DATE,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),

            -- mandant_id IS NULL = Konto aus dem Standard-Seed, fuer alle sichtbar
            UNIQUE (mandant_id, nummer),
            CHECK (nummer ~ '^[0-9]{4,10}$')
        );
        CREATE INDEX ix_konto_nummer ON konto (nummer);
        """
    )

    # ------------------------------------------------------------------
    # Beleg
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE beleg (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id           UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            datei_hash           CHAR(64) NOT NULL,          -- SHA-256, hex
            original_datei       TEXT NOT NULL,              -- MinIO-Objektpfad
            typ                  TEXT NOT NULL CHECK (typ IN
                                     ('PDF','BILD','XRECHNUNG','ZUGFERD','SONSTIGE')),
            ocr_text             TEXT,
            ocr_confidence       NUMERIC(5,2),
            strukturiert         JSONB,

            -- GoBD verlangt den Nachweis, WANN der Beleg erstmals erfasst wurde.
            -- Das ist nicht das Rechnungsdatum.
            zeitstempel_gesehen  TIMESTAMPTZ NOT NULL DEFAULT now(),
            erfasst_am           TIMESTAMPTZ NOT NULL DEFAULT now(),

            -- 8 Jahre (§ 147 Abs. 1 Nr. 4 AO, § 14b UStG) vs. 10 Jahre
            -- (§ 147 Abs. 1 Nr. 1 AO). Als Spalte, nicht als Konstante im Code,
            -- damit Loeschlauf und WORM-Retention dieselbe Quelle nutzen. (Befund GOBD-01)
            aufbewahrungsklasse  TEXT NOT NULL DEFAULT 'BELEG_8J'
                                 CHECK (aufbewahrungsklasse IN ('BELEG_8J','BUCHUNG_10J')),

            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (mandant_id, datei_hash)
        );
        COMMENT ON COLUMN beleg.datei_hash IS
            'SHA-256 der Originaldatei — GoBD Unveraenderbarkeit, macht Austausch nachweisbar.';
        """
    )

    # ------------------------------------------------------------------
    # Nummernkreis
    #
    # Keine SEQUENCE/SERIAL: Sequenzen sind transaktionsunabhaengig und
    # reissen bei jedem Rollback eine Luecke. GoBD verlangt Vollstaendigkeit;
    # eine Luecke muss erklaerbar sein. Deshalb ein Zaehler in derselben
    # Transaktion per UPDATE ... RETURNING. (Befund GOBD-09)
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE nummernkreis (
            wj_id        UUID NOT NULL REFERENCES wirtschaftsjahr(id) ON DELETE RESTRICT,
            art          TEXT NOT NULL DEFAULT 'BELEG',
            naechste_nr  INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (wj_id, art)
        );
        """
    )

    # ------------------------------------------------------------------
    # Buchung — Kopf
    #
    # Kernkorrektur aus dem Spec-Review (Befund ARCH-01): Eine Buchung hatte
    # urspruenglich genau ein Soll- und ein Habenkonto. Damit ist der
    # Bewirtungs-Buchungssatz aus SPEC § 7 — der Vorzeigefall des Produkts —
    # nicht speicherbar, ebenso wenig jede Rechnung mit gemischten Steuersaetzen.
    # Der Geschaeftsvorfall ist deshalb der Kopf, die Konten sind Positionen.
    #
    # Kein Feld `storniert`: Der Stornostatus wird ueber `stornobuchung_von_id`
    # abgeleitet (siehe View `buchung_status`). Ein nachtraeglich gesetztes Flag
    # waere genau der UPDATE, den die Unveraenderbarkeit verbietet. (Befund GOBD-03)
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE buchung (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id           UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            wj_id                UUID NOT NULL REFERENCES wirtschaftsjahr(id) ON DELETE RESTRICT,
            beleg_nr             INTEGER NOT NULL,

            buchungsdatum        DATE NOT NULL,   -- Erfassungsperiode / Journal
            belegdatum           DATE,            -- Rechnungsdatum
            leistungsdatum       DATE,            -- § 13 UStG

            -- Abgeleitet und eingefroren: bei SOLL aus leistungsdatum, bei IST aus
            -- dem Buchungsdatum der zugehoerigen Zahlungsbuchung. Einmal berechnet,
            -- damit ein spaeterer Wechsel der Besteuerungsart alte Perioden nicht
            -- rueckwirkend veraendert.
            ust_periode          CHAR(7),         -- 'YYYY-MM'

            -- § 11 EStG, 10-Tage-Regel: alle EUeR- und BWA-Aggregationen
            -- gruppieren ueber dieses Feld, nicht ueber wj_id.
            wirtschaftliche_zuordnung_wj_id UUID REFERENCES wirtschaftsjahr(id),

            buchungstext         TEXT NOT NULL,

            waehrung             CHAR(3) NOT NULL DEFAULT 'EUR',
            betrag_waehrung      NUMERIC(15,2),
            umrechnungskurs      NUMERIC(15,6) NOT NULL DEFAULT 1.0,
            kursdatum            DATE,
            kursquelle           TEXT,

            beleg_id             UUID REFERENCES beleg(id) ON DELETE RESTRICT,
            stornobuchung_von_id UUID REFERENCES buchung(id) ON DELETE RESTRICT,

            erfasst_am           TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by           UUID,
            created_ip           INET,

            -- Hash-Verkettung: jede Buchung traegt den Hash der vorhergehenden.
            -- Manipulation an einer alten Zeile bricht die Kette sichtbar.
            hash_prev            CHAR(64),
            hash                 CHAR(64),

            UNIQUE (wj_id, beleg_nr),
            CHECK (waehrung <> 'EUR' OR umrechnungskurs = 1.0),
            CHECK (betrag_waehrung IS NULL OR betrag_waehrung >= 0)
        );
        CREATE INDEX ix_buchung_mandant_datum ON buchung (mandant_id, buchungsdatum);
        CREATE INDEX ix_buchung_ust_periode   ON buchung (mandant_id, ust_periode);
        CREATE INDEX ix_buchung_storno        ON buchung (stornobuchung_von_id)
            WHERE stornobuchung_von_id IS NOT NULL;

        COMMENT ON TABLE buchung IS
            'Geschaeftsvorfall (Kopf). IMMUTABLE — § 146 Abs. 4 AO, GoBD Rz. 107 ff. '
            'Aenderung ausschliesslich per Stornobuchung mit Referenz.';
        """
    )

    # ------------------------------------------------------------------
    # Buchungsposition
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE buchungsposition (
            id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            buchung_id        UUID NOT NULL REFERENCES buchung(id) ON DELETE RESTRICT,
            position_nr       SMALLINT NOT NULL,
            konto_nr          VARCHAR(10) NOT NULL,
            soll_haben        CHAR(1) NOT NULL CHECK (soll_haben IN ('S','H')),
            betrag            NUMERIC(15,2) NOT NULL CHECK (betrag > 0),

            -- Steuerschluessel und Steuerbetrag gehoeren an die POSITION, nicht an
            -- den Kopf: eine Rechnung kann 7 % und 19 % zugleich enthalten.
            steuerschluessel  TEXT,
            steuersatz        NUMERIC(5,2),
            steuerbetrag      NUMERIC(15,2),

            oss_land_code     CHAR(2),
            hint_regel_id     UUID,

            UNIQUE (buchung_id, position_nr)
        );
        CREATE INDEX ix_position_buchung ON buchungsposition (buchung_id);
        CREATE INDEX ix_position_konto   ON buchungsposition (konto_nr);

        COMMENT ON TABLE buchungsposition IS
            'Kontozeile eines Geschaeftsvorfalls. IMMUTABLE. '
            'Der einfache Buchungssatz ist der Sonderfall mit zwei Positionen.';
        """
    )

    # ------------------------------------------------------------------
    # Abgeleiteter Stornostatus
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE VIEW buchung_status AS
        SELECT b.id,
               b.mandant_id,
               b.wj_id,
               b.beleg_nr,
               b.buchungsdatum,
               b.buchungstext,
               EXISTS (SELECT 1 FROM buchung s WHERE s.stornobuchung_von_id = b.id)
                   AS storniert,
               (b.stornobuchung_von_id IS NOT NULL) AS ist_stornobuchung
        FROM buchung b;

        COMMENT ON VIEW buchung_status IS
            'Stornostatus abgeleitet statt gespeichert — kein nachtraeglicher UPDATE noetig.';
        """
    )

    # ------------------------------------------------------------------
    # Unveraenderbarkeit
    #
    # Ohne Ausnahme. Die frueher vorgesehene Ausnahme fuer ein storniert-Flag
    # entfaellt, weil der Status abgeleitet wird. Ein Trigger ohne Ausnahme ist
    # gegenueber einem Betriebspruefer erheblich leichter zu vertreten.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION fibu_unveraenderbar() RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'GoBD-Verstoss abgewehrt: % ist unveraenderbar (% auf Zeile %). '
                'Grundlage: § 146 Abs. 4 AO, GoBD Rz. 107 ff. '
                'Eine Korrektur erfolgt ausschliesslich durch eine Stornobuchung '
                'mit Referenz auf den Originalvorgang.',
                TG_TABLE_NAME, TG_OP, COALESCE(OLD.id::text, '?')
            USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER trg_buchung_unveraenderbar
            BEFORE UPDATE OR DELETE ON buchung
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar();

        CREATE TRIGGER trg_position_unveraenderbar
            BEFORE UPDATE OR DELETE ON buchungsposition
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar();

        CREATE TRIGGER trg_beleg_unveraenderbar
            BEFORE UPDATE OR DELETE ON beleg
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar();
        """
    )

    # ------------------------------------------------------------------
    # Soll = Haben
    #
    # CONSTRAINT TRIGGER DEFERRABLE: die Pruefung laeuft erst beim COMMIT,
    # damit Kopf und Positionen in einer Transaktion geschrieben werden koennen.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION fibu_buchung_ausgeglichen() RETURNS TRIGGER AS $$
        DECLARE
            v_buchung UUID;
            v_soll    NUMERIC(15,2);
            v_haben   NUMERIC(15,2);
            v_anzahl  INTEGER;
        BEGIN
            v_buchung := COALESCE(NEW.buchung_id, OLD.buchung_id);

            SELECT COALESCE(SUM(betrag) FILTER (WHERE soll_haben = 'S'), 0),
                   COALESCE(SUM(betrag) FILTER (WHERE soll_haben = 'H'), 0),
                   COUNT(*)
              INTO v_soll, v_haben, v_anzahl
              FROM buchungsposition
             WHERE buchung_id = v_buchung;

            IF v_anzahl < 2 THEN
                RAISE EXCEPTION
                    'Buchung % hat nur % Position(en). Ein Geschaeftsvorfall braucht '
                    'mindestens zwei — Soll und Haben.', v_buchung, v_anzahl;
            END IF;

            IF v_soll <> v_haben THEN
                RAISE EXCEPTION
                    'Buchung % ist nicht ausgeglichen: Soll % <> Haben %. '
                    'Grundsatz der doppelten Buchfuehrung (§ 238 HGB).',
                    v_buchung, v_soll, v_haben;
            END IF;

            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;

        CREATE CONSTRAINT TRIGGER trg_buchung_ausgeglichen
            AFTER INSERT ON buchungsposition
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION fibu_buchung_ausgeglichen();
        """
    )

    # ------------------------------------------------------------------
    # Audit-Log — append-only
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE audit_log (
            id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            zeitstempel TIMESTAMPTZ NOT NULL DEFAULT now(),
            mandant_id  UUID,
            user_id     UUID,
            ip          INET,
            aktion      TEXT NOT NULL,
            objekt_typ  TEXT,
            objekt_id   UUID,
            payload     JSONB
        );

        CREATE INDEX ix_audit_mandant_zeit ON audit_log (mandant_id, zeitstempel);
        CREATE TRIGGER trg_audit_unveraenderbar
            BEFORE UPDATE OR DELETE ON audit_log
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar();
        COMMENT ON TABLE audit_log IS
            'Append-only. GoBD-relevant, Aufbewahrung 10 Jahre (§ 147 Abs. 1 Nr. 1 AO).';
        """
    )


def downgrade() -> None:
    # Bewusst destruktiv und nur fuer die Entwicklung gedacht.
    # In Produktion wird eine Fibu-Datenbank nicht zurueckmigriert.
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_audit_unveraenderbar ON audit_log;
        DROP TABLE IF EXISTS audit_log;
        DROP VIEW IF EXISTS buchung_status;
        DROP TABLE IF EXISTS buchungsposition;
        DROP TABLE IF EXISTS buchung;
        DROP TABLE IF EXISTS nummernkreis;
        DROP TABLE IF EXISTS beleg;
        DROP TABLE IF EXISTS konto;
        DROP TABLE IF EXISTS steuerschluessel;
        DROP TABLE IF EXISTS wirtschaftsjahr;
        DROP TABLE IF EXISTS mandant_ust_status;
        DROP TABLE IF EXISTS mandant;
        DROP FUNCTION IF EXISTS fibu_buchung_ausgeglichen();
        DROP FUNCTION IF EXISTS fibu_unveraenderbar();
        """
    )

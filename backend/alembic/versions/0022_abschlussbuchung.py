"""Abschlussbuchungen ohne Zahlungsfluss (S6.13).

Manche Betriebsausgaben entstehen ohne dass Geld fliesst: die
Homeoffice-Tagespauschale (§ 4 Abs. 5 S. 1 Nr. 6c EStG) und die Jahrespauschale
fuer ein haeusliches Arbeitszimmer (§ 4 Abs. 5 S. 1 Nr. 6b EStG). Sie werden am
Jahresende gebucht, mindern den Gewinn und gehoeren in die Anlage EUeR — aber
es gibt keine Rechnung und keinen Kontoauszug dazu. Der GoBD-Belegbezug
(§ 146 AO, GoBD Rz. 61) verlangt trotzdem einen Beleg: hier einen
**Eigenbeleg**, den die App selbst erzeugt und als PDF mit Pruefsumme ablegt.

Drei Bausteine:

1. `abschluss_pauschale` — die **jahresbezogene** Konfiguration: Betrag je Tag
   und Hoechstbetrag, Aufwands- und Gegenkonto, die Formularzeile. Als Daten,
   nicht als Konstante im Code, weil der Gesetzgeber die Betraege aendert (die
   Tagespauschale stieg von 5 auf 6 EUR, der Hoechstbetrag von 600 auf 1.260).
   Traegt `verifiziert`, wie jede Steuertabelle im Projekt: die hier geseedeten
   Konten (4287, 4288) und das Gegenkonto (1371) sind noch nicht gegen DATEV
   geprueft und werden dem Nutzer als ungeprueft gekennzeichnet.

2. `abschlussbuchung` — das **Protokoll** der erzeugten Buchungen, genau wie
   `afa_lauf` (Migration 0011): append-only, unveraenderbar, mehrere Zeilen je
   (Mandant, Jahr, Art) erlaubt. Wirksam ist nur, was nicht storniert ist — der
   Buchungstyp wird also **abgeleitet** und nicht als Flag gespeichert, wie der
   Stornostatus und der AfA-Lauf auch. Ein `abschlussbuchung`-Eintrag verweist
   auf seine unveraenderbare Buchung UND auf den erzeugten Eigenbeleg.

3. Der Belegtyp `EIGENBELEG` — damit ein selbst erzeugter Beleg im Archiv von
   einem hochgeladenen unterscheidbar bleibt. Ein Pruefer muss sehen koennen,
   welche Belege aus dem System stammen und welche von aussen kamen.

**Warum jeder op.execute genau EINE Anweisung traegt:** Mit mehreren
Anweisungen in einem String hat alembig auf dieser Umgebung (psycopg 3.3,
Python 3.14) die erste Anweisung ein zweites Mal ausgefuehrt — `CREATE TABLE`
scheiterte dann mit „relation already exists", obwohl die Tabelle frisch war.
Ein Statement je Aufruf umgeht das und ist ohnehin die klarere Form.

Revision ID: 0022
Revises: 0021
"""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Belegtyp EIGENBELEG
    #
    # Der selbst erzeugte Beleg ist kein PDF-Upload und kein Scan. Er als
    # eigener Typ zu fuehren, haelt die Herkunft nachvollziehbar — ein Pruefer
    # sieht, was das System selbst erzeugt hat.
    # ------------------------------------------------------------------
    op.execute("ALTER TABLE beleg DROP CONSTRAINT beleg_typ_check")
    op.execute(
        "ALTER TABLE beleg ADD CONSTRAINT beleg_typ_check CHECK (typ IN "
        "('PDF','BILD','XRECHNUNG','ZUGFERD','SONSTIGE','EIGENBELEG'))"
    )
    # Ein selbst erzeugter Beleg ist weder hochgeladen noch gescannt noch per
    # Mail gekommen — er braucht eine eigene Erfassungsart (Migration 0021
    # kannte nur UPLOAD/SCAN/EMAIL/E_RECHNUNG).
    op.execute("ALTER TABLE beleg DROP CONSTRAINT beleg_erfassungsart_check")
    op.execute(
        "ALTER TABLE beleg ADD CONSTRAINT beleg_erfassungsart_check CHECK "
        "(erfassungsart IN ('UPLOAD','SCAN','EMAIL','E_RECHNUNG','EIGENBELEG'))"
    )

    # ------------------------------------------------------------------
    # Konfiguration: die Pauschalen je Jahrgang
    #
    # `betrag_pro_tag` und `hoechstbetrag` sind beide nullbar, weil nicht jede
    # Pauschale beide kennt: Die Homeoffice-Pauschale rechnet Tage mal Satz und
    # deckelt bei einem Hoechstbetrag; die Arbeitszimmer-Jahrespauschale ist ein
    # fester Betrag ohne Tagesbezug. Welche Rechnung gilt, entscheidet die
    # Anwesenheit von `betrag_pro_tag` — nicht ein Sonderfall im Code.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE abschluss_pauschale (
            id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            art              TEXT NOT NULL,
            bezeichnung      TEXT NOT NULL,
            gueltig_ab       DATE NOT NULL,
            gueltig_bis      DATE,
            betrag_pro_tag   NUMERIC(15,2),
            hoechstbetrag    NUMERIC(15,2),
            aufwandskonto    TEXT NOT NULL,
            gegenkonto       TEXT NOT NULL,
            eur_zeile        TEXT NOT NULL,
            paragraph        TEXT NOT NULL,
            rechtsgrundlage  TEXT NOT NULL,
            fundstelle       TEXT NOT NULL,
            erlaeuterung     TEXT,
            verifiziert      BOOLEAN NOT NULL DEFAULT FALSE,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (betrag_pro_tag IS NULL OR betrag_pro_tag >= 0),
            CHECK (hoechstbetrag IS NULL OR hoechstbetrag >= 0),
            CHECK (betrag_pro_tag IS NOT NULL OR hoechstbetrag IS NOT NULL),
            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab)
        )
        """
    )

    # Eine Pauschale darf sich zeitlich nicht selbst ueberlappen (wie
    # afa_grenze, Migration 0010): zu jedem Stichtag gilt je Art genau eine.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute(
        """
        ALTER TABLE abschluss_pauschale ADD CONSTRAINT ex_abschluss_pauschale_ueberlappung
            EXCLUDE USING gist (
                art WITH =,
                daterange(gueltig_ab, gueltig_bis, '[]') WITH &&
            )
        """
    )
    op.execute(
        "COMMENT ON TABLE abschluss_pauschale IS "
        "'Jahresbezogene Konfiguration der Abschlussbuchungen ohne Zahlungsfluss "
        "(S6.13). Betraege als Daten, nicht als Konstante — § 4 Abs. 5 S. 1 Nr. "
        "6b/6c EStG. verifiziert=false bis gegen DATEV und die amtliche Anleitung "
        "geprueft.'"
    )

    # ------------------------------------------------------------------
    # Protokoll: die erzeugten Abschlussbuchungen
    #
    # Aufbau wie `afa_lauf` (Migration 0011): append-only, unveraenderbar ueber
    # denselben Trigger `fibu_unveraenderbar`, mehrere Zeilen je (Mandant, Jahr,
    # Art) zulaessig. Wirksam ist, was nicht storniert ist — abgeleitet ueber die
    # Buchung, nicht als Flag gespeichert. So bleibt eine Korrektur per Storno
    # moeglich, ohne dass das Jahr blockiert.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE abschlussbuchung (
            id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id     UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            wj_id          UUID NOT NULL REFERENCES wirtschaftsjahr(id) ON DELETE RESTRICT,
            jahr           INTEGER NOT NULL,
            art            TEXT NOT NULL,
            betrag         NUMERIC(15,2) NOT NULL,
            tage           INTEGER,
            buchung_id     UUID NOT NULL REFERENCES buchung(id) ON DELETE RESTRICT,
            eigenbeleg_id  UUID NOT NULL REFERENCES beleg(id) ON DELETE RESTRICT,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by     UUID REFERENCES benutzer(id),
            CHECK (betrag >= 0),
            CHECK (tage IS NULL OR tage >= 0)
        )
        """
    )
    # Eine Buchung darf nur einmal protokolliert werden (wie afa_lauf).
    op.execute(
        "CREATE UNIQUE INDEX ux_abschlussbuchung_buchung ON abschlussbuchung (buchung_id)"
    )
    op.execute(
        "CREATE INDEX ix_abschlussbuchung_mandant_jahr "
        "ON abschlussbuchung (mandant_id, jahr, art)"
    )
    # Append-only, wie die Buchung selbst. Derselbe Trigger aus 0001 — er meldet
    # dieselbe Begruendung und Fundstelle.
    op.execute(
        """
        CREATE TRIGGER trg_abschlussbuchung_unveraenderbar
            BEFORE UPDATE OR DELETE ON abschlussbuchung
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar()
        """
    )
    op.execute(
        "COMMENT ON TABLE abschlussbuchung IS "
        "'Protokoll der Abschlussbuchungen ohne Zahlungsfluss (S6.13). "
        "Append-only, unveraenderbar. Mehrere Zeilen je (Mandant, Jahr, Art) "
        "zulaessig; wirksam ist nur, was nicht storniert ist — abgeleitet ueber "
        "die Buchung, wie afa_lauf (Migration 0011).'"
    )

    # ------------------------------------------------------------------
    # Rechte: die neue Protokolltabelle ist unveraenderbar
    #
    # `ALTER DEFAULT PRIVILEGES` aus 0013 vergibt auf jeder neuen Tabelle auch
    # UPDATE und DELETE fuer die Anwendungsrolle. `abschlussbuchung` traegt aber
    # den Unveraenderbarkeits-Trigger und gehoert damit zu den Tabellen, auf
    # denen die Rolle nur SELECT und INSERT haben darf — `test_rechte.py` liest
    # die Trigger-Tabellen aus `pg_trigger` und wuerde ohne diesen REVOKE rot.
    # `abschluss_pauschale` ist gewoehnliche Stammdaten und behaelt die Vorgabe.
    # ------------------------------------------------------------------
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                RAISE NOTICE 'Rolle {ROLLE} fehlt — Rechteschritt uebersprungen.';
                RETURN;
            END IF;
            REVOKE UPDATE, DELETE ON abschlussbuchung FROM {ROLLE};
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS abschlussbuchung")
    op.execute("DROP TABLE IF EXISTS abschluss_pauschale")
    op.execute("ALTER TABLE beleg DROP CONSTRAINT beleg_erfassungsart_check")
    op.execute(
        "ALTER TABLE beleg ADD CONSTRAINT beleg_erfassungsart_check CHECK "
        "(erfassungsart IN ('UPLOAD','SCAN','EMAIL','E_RECHNUNG'))"
    )
    op.execute("ALTER TABLE beleg DROP CONSTRAINT beleg_typ_check")
    op.execute(
        "ALTER TABLE beleg ADD CONSTRAINT beleg_typ_check CHECK (typ IN "
        "('PDF','BILD','XRECHNUNG','ZUGFERD','SONSTIGE'))"
    )

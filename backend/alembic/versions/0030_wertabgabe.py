"""Unentgeltliche Wertabgaben — die manuelle Maske (S6.11).

Wer etwas aus dem Betrieb privat verbraucht, hat eine Betriebseinnahme: Waren
aus dem eigenen Regal, das betriebliche Auto am Wochenende, den Telefonanschluss
fuer private Gespraeche. Einkommensteuerlich ist das eine Entnahme
(§ 4 Abs. 1 S. 2 EStG, § 6 Abs. 1 Nr. 4 EStG), umsatzsteuerlich eine
unentgeltliche Wertabgabe (§ 3 Abs. 1b und Abs. 9a UStG). In der Anlage EUeR
stehen dafuer die Zeilen 19 bis 21.

Ohne diese Maske bleiben die Zeilen 20 und 21 **still leer**. Das ist der
gefaehrliche Fall: Das Formular ist vollstaendig ausgefuellt, die Summe sieht
plausibel aus, und trotzdem fehlt eine Betriebseinnahme. EUR_MVP0.md S6.11
macht die Maske deshalb fuer MVP0 verbindlich und laesst nur die
1-%-Automatik nach MVP1 rutschen.

Zwei Bausteine:

1. `wertabgabe_art` — die Konfiguration: welche Entnahmeart auf welches
   Erloeskonto mit welchem Steuerschluessel gebucht wird und in welcher Zeile
   der Anlage EUeR sie landet. Als Daten, nicht als Sonderfall im Code, und
   mit `verifiziert` wie jede Steuertabelle im Projekt. Der Lader prueft
   zusaetzlich, dass die hier genannte Formularzeile mit der Zuordnung in
   `eur_mapping` **uebereinstimmt** — eine Maske, die eine andere Zeile
   verspricht als die EUeR spaeter rechnet, waere genau der stille Fehler,
   den CLAUDE.md zur obersten Regel erklaert.

2. `wertabgabe` — das Protokoll der gebuchten Wertabgaben, aufgebaut wie
   `abschlussbuchung` (Migration 0022) und `afa_lauf` (0011): append-only,
   unveraenderbar, mit Verweis auf die Buchung UND den erzeugten Eigenbeleg.

**Anders als bei den Abschlusspauschalen ist Mehrfachbuchung der Normalfall.**
Die private Kfz-Nutzung wird monatlich angesetzt, Warenentnahmen fallen laufend
an. Es gibt hier also keine Doppelungssperre je (Mandant, Jahr, Art) — die
waere fachlich falsch und wuerde den Nutzer zwingen, zu tricksen.

**Warum ein Eigenbeleg Pflicht ist:** Es gibt keine Rechnung. Eine Buchung ohne
Zahlungsfluss und ohne Beleg ist ein GoBD-Mangel (§ 146 AO, GoBD Rz. 61) —
dieselbe Begruendung wie bei S6.13 und beim AfA-Lauf (S5.5.4).

**Warum jeder op.execute genau EINE Anweisung traegt:** siehe Migration 0022.

Revision ID: 0030
Revises: 0029
"""
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Konfiguration: die Entnahmearten
    #
    # `steuerschluessel` ist TEXT und verweist bewusst NICHT per Fremdschluessel
    # auf `steuerschluessel`: Diese Tabelle ist jahrgangsbezogen (gueltig_ab /
    # gueltig_bis), der Schluessel wird zum Buchungsdatum aufgeloest. Der Lader
    # prueft die Existenz, der Dienst loest zum Stichtag auf — dieselbe Teilung
    # wie bei `abschluss_pauschale.aufwandskonto`.
    #
    # `eur_zeile` steht hier trotz `eur_mapping` noch einmal, weil die Maske sie
    # ANZEIGT, bevor gebucht wird, und weil sie auf den Eigenbeleg gedruckt
    # wird. Dass beide Angaben uebereinstimmen, sichert der Lader ab.
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE wertabgabe_art (
            id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            art              TEXT NOT NULL,
            bezeichnung      TEXT NOT NULL,
            gruppe           TEXT NOT NULL,
            gueltig_ab       DATE NOT NULL,
            gueltig_bis      DATE,
            ertragskonto     TEXT NOT NULL,
            privatkonto      TEXT NOT NULL,
            steuerschluessel TEXT NOT NULL,
            eur_zeile        TEXT NOT NULL,
            paragraph        TEXT NOT NULL,
            rechtsgrundlage  TEXT NOT NULL,
            fundstelle       TEXT NOT NULL,
            erlaeuterung     TEXT,
            reihenfolge      INTEGER NOT NULL DEFAULT 0,
            verifiziert      BOOLEAN NOT NULL DEFAULT FALSE,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (gueltig_bis IS NULL OR gueltig_bis >= gueltig_ab)
        )
        """
    )
    # Zu jedem Stichtag gilt je Art genau eine Zeile — wie bei
    # `abschluss_pauschale` (0022) und `afa_grenze` (0010).
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute(
        """
        ALTER TABLE wertabgabe_art ADD CONSTRAINT ex_wertabgabe_art_ueberlappung
            EXCLUDE USING gist (
                art WITH =,
                daterange(gueltig_ab, gueltig_bis, '[]') WITH &&
            )
        """
    )
    op.execute(
        "COMMENT ON TABLE wertabgabe_art IS "
        "'Konfiguration der unentgeltlichen Wertabgaben (S6.11): Erloeskonto, "
        "Steuerschluessel und Zeile der Anlage EUeR je Entnahmeart. "
        "§ 3 Abs. 1b / Abs. 9a UStG, § 6 Abs. 1 Nr. 4 EStG. verifiziert=false, "
        "bis gegen DATEV und die amtliche Anleitung geprueft.'"
    )

    # ------------------------------------------------------------------
    # Protokoll: die gebuchten Wertabgaben
    #
    # `bemessungsgrundlage` ist der Nettowert der Entnahme (§ 10 Abs. 4 UStG),
    # `umsatzsteuer` die darauf entfallende Steuer, `betrag` die Summe aus
    # beidem und damit der gebuchte Bruttobetrag. Alle drei werden gespeichert,
    # obwohl sich zwei aus dem dritten errechnen liessen: Der Eigenbeleg und die
    # Uebersicht zeigen die Herleitung, und eine spaeter geaenderte Rundungsregel
    # duerfte die Herleitung eines alten Belegs nicht rueckwirkend verschieben.
    #
    # KEINE Doppelungssperre je (Mandant, Jahr, Art) — Mehrfachbuchung ist hier
    # der Normalfall (monatliche Kfz-Nutzung, laufende Warenentnahmen).
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE wertabgabe (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id           UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            wj_id                UUID NOT NULL REFERENCES wirtschaftsjahr(id) ON DELETE RESTRICT,
            jahr                 INTEGER NOT NULL,
            art                  TEXT NOT NULL,
            datum                DATE NOT NULL,
            bemessungsgrundlage  NUMERIC(15,2) NOT NULL,
            umsatzsteuer         NUMERIC(15,2) NOT NULL,
            betrag               NUMERIC(15,2) NOT NULL,
            -- Wie der Wert ermittelt wurde, als Freitext des Nutzers. BYTEA und
            -- application-level verschluesselt, weil in genau solchen Feldern
            -- Personenbezug landet: „Fahrt zu Herrn X", „Warenentnahme für die
            -- Familie". Dieselbe Entscheidung wie beim Anlass der Bewirtung
            -- (Migration 0026) — ein Freitextfeld neben einem Betrag zieht
            -- Namen an, auch wenn es nicht danach fragt.
            beschreibung         BYTEA,
            buchung_id           UUID NOT NULL REFERENCES buchung(id) ON DELETE RESTRICT,
            eigenbeleg_id        UUID NOT NULL REFERENCES beleg(id) ON DELETE RESTRICT,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by           UUID REFERENCES benutzer(id),
            CHECK (bemessungsgrundlage > 0),
            CHECK (umsatzsteuer >= 0),
            CHECK (betrag = bemessungsgrundlage + umsatzsteuer)
        )
        """
    )
    # Eine Buchung darf nur einmal protokolliert werden (wie afa_lauf und
    # abschlussbuchung).
    op.execute("CREATE UNIQUE INDEX ux_wertabgabe_buchung ON wertabgabe (buchung_id)")
    op.execute(
        "CREATE INDEX ix_wertabgabe_mandant_jahr ON wertabgabe (mandant_id, jahr, art)"
    )
    op.execute(
        """
        CREATE TRIGGER trg_wertabgabe_unveraenderbar
            BEFORE UPDATE OR DELETE ON wertabgabe
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar()
        """
    )
    # ENABLE ALWAYS, nicht die Vorgabe ORIGIN. Ein Trigger auf ORIGIN feuert
    # nur in gewoehnlichen Sitzungen; ein `SET session_replication_role =
    # replica` haengt ihn aus — ein Einzeiler, der in keinem Audit-Log
    # auffiele. Das ist der Schritt, den 0022, 0023 und 0024 vergessen hatten
    # und den 0025 fuer drei Tabellen nachziehen musste. Die Begruendung steht
    # dort ausfuehrlich.
    op.execute(
        "ALTER TABLE wertabgabe ENABLE ALWAYS TRIGGER trg_wertabgabe_unveraenderbar"
    )
    op.execute(
        "COMMENT ON TABLE wertabgabe IS "
        "'Protokoll der gebuchten unentgeltlichen Wertabgaben (S6.11). "
        "Append-only, unveraenderbar. Mehrere Zeilen je (Mandant, Jahr, Art) "
        "sind der Normalfall; wirksam ist nur, was nicht storniert ist — "
        "abgeleitet ueber die Buchung, wie abschlussbuchung (0022).'"
    )

    # ------------------------------------------------------------------
    # Rechte: die neue Protokolltabelle ist unveraenderbar
    #
    # Begruendung wie in 0022: `ALTER DEFAULT PRIVILEGES` aus 0013 vergibt auf
    # jeder neuen Tabelle auch UPDATE und DELETE. Wo der
    # Unveraenderbarkeits-Trigger haengt, darf die Anwendungsrolle beides nicht
    # haben — `test_rechte.py` liest die Trigger-Tabellen aus `pg_trigger` und
    # wuerde ohne diesen REVOKE rot. `wertabgabe_art` ist gewoehnliche
    # Stammdatentabelle und behaelt die Vorgabe.
    # ------------------------------------------------------------------
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                RAISE NOTICE 'Rolle {ROLLE} fehlt — Rechteschritt uebersprungen.';
                RETURN;
            END IF;
            REVOKE UPDATE, DELETE ON wertabgabe FROM {ROLLE};
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS wertabgabe")
    op.execute("DROP TABLE IF EXISTS wertabgabe_art")

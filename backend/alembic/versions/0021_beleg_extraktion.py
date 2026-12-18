"""B-07: die Lesart des Belegs liegt neben ihm, nicht in ihm.

WAS HIER NICHT ERFUNDEN WIRD

Diese Migration baut keine neue Idee, sondern eine Vorgabe, die seit dem
Spec-Review offen ist. `docs/SPEC.md` fuehrt `beleg_extraktion` in der Liste
der Core-Tabellen und beschreibt sie als „append-only, versioniert";
`docs/KORREKTUREN.md` weist sie als Befund GOBD-05 aus, zusammen mit
`erfassungsart` und `created_by` am Beleg. Migration 0001 hat die Tabelle
schlicht nicht gebaut und `ocr_text`, `ocr_confidence` und `strukturiert`
stattdessen an `beleg` gehaengt.

DER BEFUND B-07

`beleg` traegt seit 0001 den Trigger `trg_beleg_unveraenderbar`, seit 0013 mit
`ENABLE ALWAYS`. `fibu_unveraenderbar()` prueft keine einzelne Spalte, sondern
wirft bei JEDEM UPDATE oder DELETE auf der Zeile. Seit 0020 hat die
Anwendungsrolle zusaetzlich kein UPDATE-Recht darauf.

Ein Arbeitsprozess kann die drei Spalten also nicht nachtragen. Sie sind seit
0001 garantiert leer — nachgezaehlt, siehe die Vorprüfung unten, die die
Migration abbricht, falls die Annahme doch nicht stimmt.

WARUM NEBEN DEN BELEG UND NICHT HINEIN

Was eine Maschine aus einem Beleg gelesen hat, ist eine **Behauptung ueber**
den Beleg, nicht der Beleg. Sie kann sich aendern: Wenn die Erkennung spaeter
besser wird, liefert derselbe Beleg andere Werte. Der Beleg selbst darf sich
nicht aendern (§ 147 Abs. 1 Nr. 4 AO), die Lesart muss es duerfen.

Die naheliegende Abkuerzung — den Trigger fuer diese drei Spalten lockern —
waere der schwerste Fehler, den dieses Projekt machen kann: die staerkste
Zusage fuer eine Bequemlichkeit aufweichen. Der Trigger bleibt, wie er ist.

WARUM DIE NEUE TABELLE DENSELBEN TRIGGER BEKOMMT

„Append-only" heisst genau das: INSERT ja, UPDATE und DELETE nein. Dafuer gibt
es die Funktion bereits. Eine Korrektur durch den Nutzer erzeugt eine NEUE
Zeile mit hoeherer `lauf_nr` und `quelle='NUTZERKORREKTUR'`; die alte bleibt
stehen.

Das ist kein Selbstzweck. Eine Buchung ist unveraenderbar. Wer spaeter fragt,
warum gebucht wurde, wie gebucht wurde, muss sehen koennen, was der Nutzer
damals vorgeschlagen bekam — und ob er es uebernommen oder geaendert hat. Eine
ueberschreibbare Extraktionszeile wuerde genau diese Spur loeschen. Dasselbe
Argument hat das Projekt bei `hint_regel` schon einmal gefuehrt: Der Lader
dort loescht benutzte Regeln nicht, sondern beendet sie ueber `gueltig_bis`,
„weil sie dokumentiert, welche Erklaerung der Nutzer damals gesehen hat".

DREI ABWEICHUNGEN VON SPEC.md — alle in KORREKTUREN.md eingetragen

1. `quelle` kennt zusaetzlich `TEXTEBENE`. Die Spec nennt OCR, XML und
   NUTZERKORREKTUR. Den Text aus der Textebene einer PDF abzulesen ist aber
   keine Bilderkennung — es ist exakt und braucht keine Konfidenz. Beides
   „OCR" zu nennen waere eine falsche Aussage darueber, wie ein Wert
   entstanden ist, und genau solche Aussagen bekaempft dieses Projekt.
2. `status` und `begruendung`. Ohne sie ist „wir haben gelesen und nichts
   gefunden" nicht von „wir haben nie gelesen" zu unterscheiden. Ein
   Misserfolg ist ein Ergebnis und gehoert aufgeschrieben.
3. `werkzeug` und `fehlende_felder`. Ersteres, damit nachvollziehbar bleibt,
   welche Fassung welchen Werkzeugs diese Zeile erzeugt hat — sonst laesst
   sich nach einer Verbesserung nicht sagen, warum zwei Laeufe verschiedene
   Werte liefern. Letzteres traegt denselben Namen und denselben Typ wie
   `erech_rechnung.fehlende_felder` (TEXT[], nachgesehen): kein zweites
   Vokabular fuer dieselbe Aussage.

WARUM erfassungsart UND created_by OHNE VORGABEWERT BLEIBEN

Beide Spalten sind NULLABLE und haben keinen DEFAULT. Das ist Absicht.

`ADD COLUMN erfassungsart NOT NULL DEFAULT 'UPLOAD'` wuerde jedem vorhandenen
Beleg rueckwirkend behaupten, er sei hochgeladen worden. Fuer die Belege aus
dem E-Rechnungsweg (`erech_verarbeitung.py` legt sie selbst an) waere das
schlicht falsch — und es liesse sich nie mehr richtigstellen, weil der Trigger
jedes UPDATE blockiert. Eine unkorrigierbare Falschangabe ist schlimmer als
eine Luecke.

NULL heisst hier: „Der Beleg stammt aus der Zeit vor dieser Spalte." Genau
dieselbe Entscheidung und dieselbe Begruendung wie in Migration 0018 bei
`hash_algo` und `kette_seq`.

Revision ID: 0021
Revises: 0020
"""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"


def upgrade() -> None:
    # ------------------------------------------------------------------
    # Vorpruefung: pruefen statt behaupten.
    # ------------------------------------------------------------------
    # Der ganze Rest dieser Migration ruht auf der Annahme, dass die drei
    # Spalten leer sind. Stimmt sie nicht, wuerde DROP COLUMN Daten
    # vernichten, die niemand mehr wiederherstellen kann — auf einer
    # unveraenderbaren Tabelle gibt es kein Zurueck.
    op.execute(
        """
        DO $$
        DECLARE n bigint;
        BEGIN
            SELECT count(*) INTO n FROM beleg
             WHERE ocr_text IS NOT NULL
                OR ocr_confidence IS NOT NULL
                OR strukturiert IS NOT NULL;
            IF n > 0 THEN
                RAISE EXCEPTION
                  'B-07: % Beleg(e) tragen doch Werte in ocr_text, '
                  'ocr_confidence oder strukturiert. Diese Migration nimmt an, '
                  'dass die Spalten leer sind. Erst sichern und die Werte nach '
                  'beleg_extraktion uebernehmen, dann erneut.', n;
            END IF;
        END
        $$;
        """
    )

    # ------------------------------------------------------------------
    # Die Lesart — eine eigene Tabelle, append-only und versioniert
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE beleg_extraktion (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id      UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,
            beleg_id        UUID NOT NULL REFERENCES beleg(id)   ON DELETE RESTRICT,

            -- Versionierung. Lauf 1 ist die maschinelle Erstlesung, jede
            -- Korrektur bekommt die naechste Nummer. Die hoechste gilt.
            lauf_nr         INTEGER NOT NULL CHECK (lauf_nr >= 1),

            quelle          TEXT NOT NULL CHECK (quelle IN
                                ('TEXTEBENE', 'OCR', 'XML', 'NUTZERKORREKTUR')),

            -- Welches Werkzeug in welcher Fassung. Ohne diese Angabe laesst
            -- sich nach einer Verbesserung nicht erklaeren, warum zwei Laeufe
            -- ueber denselben Beleg verschiedene Werte liefern.
            werkzeug        TEXT NOT NULL,

            -- Ein Misserfolg ist ein Ergebnis. Ohne diese Spalte ist
            -- "gelesen, nichts gefunden" nicht von "nie gelesen" zu
            -- unterscheiden — und der Unterschied ist genau der, den eine
            -- Pruefer:in sehen will.
            status          TEXT NOT NULL CHECK (status IN
                                ('GELESEN', 'NICHTS_GEFUNDEN', 'FEHLGESCHLAGEN')),
            begruendung     TEXT,

            ocr_text        TEXT,

            -- NULL heisst "nicht messbar", nicht "schlecht". Beim Ablesen
            -- einer Textebene gibt es keine Konfidenz; eine erfundene Zahl
            -- waere schlechter als keine. Der CHECK unten erzwingt das.
            ocr_confidence  NUMERIC(5,2) CHECK (ocr_confidence IS NULL
                                OR (ocr_confidence >= 0 AND ocr_confidence <= 100)),

            -- Die gefundenen Felder, jedes mit Zustand und Fundstelle.
            -- Betraege stehen darin als Zeichenkette, nie als JSON-Zahl:
            -- eine JSON-Zahl ist ein Gleitkommawert, und die Projektregel
            -- verlangt Decimal.
            strukturiert    JSONB NOT NULL DEFAULT '{}'::jsonb,

            -- Gleicher Name, gleicher Typ wie erech_rechnung.fehlende_felder.
            -- Kein zweites Vokabular fuer dieselbe Aussage.
            fehlende_felder TEXT[] NOT NULL DEFAULT '{}',

            gueltig_ab      TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by      UUID REFERENCES benutzer(id) ON DELETE RESTRICT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),

            UNIQUE (beleg_id, lauf_nr),

            -- Beim Ablesen einer Textebene gibt es keine Konfidenz.
            CHECK (quelle <> 'TEXTEBENE' OR ocr_confidence IS NULL),
            -- Wer scheitert, sagt warum.
            CHECK (status <> 'FEHLGESCHLAGEN' OR begruendung IS NOT NULL)
        );

        COMMENT ON TABLE beleg_extraktion IS
            'Was eine Maschine aus einem Beleg gelesen hat — append-only und '
            'versioniert (SPEC.md, Befund GOBD-05). Der Beleg selbst bleibt '
            'unveraenderbar nach § 147 Abs. 1 Nr. 4 AO; die Lesart darf sich '
            'aendern und bekommt dafuer eine neue Zeile statt eines UPDATE.';

        COMMENT ON COLUMN beleg_extraktion.lauf_nr IS
            'Fortlaufend je Beleg. Die hoechste Nummer ist die geltende Lesart; '
            'die frueheren bleiben stehen, weil nachvollziehbar sein muss, was '
            'der Nutzer beim Buchen gesehen hat.';

        COMMENT ON COLUMN beleg_extraktion.quelle IS
            'TEXTEBENE = aus der Textschicht der PDF abgelesen (exakt, keine '
            'Konfidenz). OCR = aus einem Bild erkannt. XML = aus einer '
            'E-Rechnung. NUTZERKORREKTUR = vom Menschen geaendert.';
        """
    )

    op.execute(
        "CREATE INDEX ix_beleg_extraktion_beleg "
        "ON beleg_extraktion (beleg_id, lauf_nr DESC);"
    )

    # ------------------------------------------------------------------
    # Append-only heisst: derselbe Trigger wie am Beleg
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TRIGGER trg_beleg_extraktion_unveraenderbar
            BEFORE UPDATE OR DELETE ON beleg_extraktion
            FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar();
        """
    )
    # ENABLE ALWAYS, nicht ENABLE: sonst laesst sich der Trigger mit
    # `SET session_replication_role = replica` umgehen. Begruendung in
    # Migration 0013.
    op.execute(
        "ALTER TABLE beleg_extraktion "
        "ENABLE ALWAYS TRIGGER trg_beleg_extraktion_unveraenderbar;"
    )

    # Der REVOKE, ohne den tests/test_rechte.py rot wird — und zwar zu Recht:
    # `ALTER DEFAULT PRIVILEGES` aus 0013 vergibt auf jeder neuen Tabelle
    # UPDATE und DELETE und kennt den Unterschied nicht.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                REVOKE UPDATE, DELETE ON beleg_extraktion FROM {ROLLE};
            END IF;
        END
        $$;
        """
    )

    # ------------------------------------------------------------------
    # Die drei toten Spalten weg
    # ------------------------------------------------------------------
    # DROP COLUMN ist DDL und loest keinen Zeilentrigger aus — die
    # Unveraenderbarkeit der Daten bleibt unberuehrt.
    op.execute(
        """
        ALTER TABLE beleg
            DROP COLUMN ocr_text,
            DROP COLUMN ocr_confidence,
            DROP COLUMN strukturiert;
        """
    )

    # ------------------------------------------------------------------
    # Was am Beleg fehlte: erfassungsart und created_by (SPEC.md, GOBD-05)
    # ------------------------------------------------------------------
    # Beide NULLABLE und ohne DEFAULT — Begruendung im Docstring oben.
    op.execute(
        """
        ALTER TABLE beleg
            ADD COLUMN erfassungsart TEXT
                CHECK (erfassungsart IN ('UPLOAD', 'SCAN', 'EMAIL', 'E_RECHNUNG')),
            ADD COLUMN created_by UUID REFERENCES benutzer(id) ON DELETE RESTRICT;

        COMMENT ON COLUMN beleg.erfassungsart IS
            'Wie der Beleg ins Archiv kam (SPEC.md § 5, Befund GOBD-05). NULL '
            'heisst: aus der Zeit vor dieser Spalte. Ein DEFAULT waere hier '
            'eine unkorrigierbare Falschangabe — der Trigger laesst kein '
            'nachtraegliches UPDATE zu.';

        COMMENT ON COLUMN beleg.created_by IS
            'Erfasser. Beim ersetzenden Scannen Teil der '
            'Verfahrensdokumentation (SPEC.md § 5). NULL wie oben.';
        """
    )


def downgrade() -> None:
    # Der Rueckweg stellt die drei Spalten wieder her — leer, denn ihre
    # Inhalte lagen ja nie dort. Was in beleg_extraktion steht, geht dabei
    # verloren; deshalb wird die Tabelle nur geloescht, wenn sie leer ist.
    op.execute(
        """
        DO $$
        DECLARE n bigint;
        BEGIN
            SELECT count(*) INTO n FROM beleg_extraktion;
            IF n > 0 THEN
                RAISE EXCEPTION
                  '% Extraktionszeile(n) vorhanden. Der Rueckweg wuerde sie '
                  'vernichten, und der Trigger laesst kein Wiederherstellen zu. '
                  'Erst ausleiten, dann herabstufen.', n;
            END IF;
        END
        $$;
        """
    )
    op.execute("ALTER TABLE beleg DROP COLUMN erfassungsart, DROP COLUMN created_by;")
    op.execute(
        """
        ALTER TABLE beleg
            ADD COLUMN ocr_text TEXT,
            ADD COLUMN ocr_confidence NUMERIC(5,2),
            ADD COLUMN strukturiert JSONB;
        """
    )
    op.execute("DROP TABLE beleg_extraktion;")

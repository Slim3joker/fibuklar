"""Ein Fehlupload liess sich nicht mehr zuruecknehmen.

DER ANLASS

Wer im Belegeingang die falsche Datei erwischt — die AGB des Lieferanten
statt seiner Rechnung, ein Bild aus der Fotomediathek — konnte sie bisher
nicht mehr loswerden. Sie blieb im Archiv und im Belegeingang stehen. Der
Knopf „Beleg entfernen" an der Buchungsmaske nimmt sie nur von der Buchung
ab; die Datei bleibt.

WAS HIER GELOCKERT WIRD, UND WAS AUSDRUECKLICH NICHT

`beleg` und `beleg_extraktion` trugen seit 0001 beziehungsweise 0021 den
pauschalen `fibu_unveraenderbar()`: kein UPDATE, kein DELETE, niemals.

Der Grund dafuer ist § 147 AO — ein Buchungsbeleg ist aufzubewahren. Nur:
Die Vorschrift schuetzt **Aufzeichnungen**, und eine Datei wird zur
Aufzeichnung, wenn eine Buchung, ein Anlagegut, eine Abschlussbuchung, ein
AfA-Lauf oder eine E-Rechnung auf sie zeigt. Genau das sagen die sechs
Fremdschluessel auf `beleg` schon heute — alle mit `ON DELETE RESTRICT`. Der
pauschale Trigger war damit strenger als die Regel, die er durchsetzen
sollte.

Diese Migration macht aus der Pauschale eine Aussage:

    UPDATE  bleibt verboten. Immer. Ein Beleg aendert sich nicht — was ueber
            ihn bekannt wird, steht in `beleg_extraktion`, und genau deshalb
            gibt es diese Tabelle (0021).

    DELETE  ist erlaubt, solange keine Aufzeichnung auf den Beleg zeigt.
            Zeigt eine darauf, bleibt es verboten — und zwar mit einem Satz,
            den ein Nutzer versteht, statt mit einer Fremdschluesselverletzung.

Die Fremdschluessel bleiben, wie sie sind. Sie sind der Guertel, der Trigger
sind die Hosentraeger: Die Pruefung im Trigger steht **zusaetzlich**, nicht
statt ihrer. Sie schreibt die Absicht hin, statt sie aus sechs
Constraint-Definitionen ablesen zu lassen.

WARUM DAS LOESCHEN TROTZDEM PROTOKOLLIERT WIRD

Dass eine Datei da war und fortgenommen wurde, gehoert festgehalten — sonst
waere „ich habe die Rechnung nie bekommen" und „ich habe sie geloescht" von
aussen nicht zu unterscheiden. Der Dienst schreibt deshalb vor dem Loeschen
einen `audit_log`-Eintrag mit Hash, Dateiname, Typ und dem angegebenen Grund.
`audit_log` traegt weiterhin den pauschalen Trigger; der Eintrag ist also
unveraenderbar, auch wenn die Datei fort ist.

WARUM ES DANEBEN DAS VERWERFEN GIBT

Nicht jeder Fehlgriff ist loeschbar, und nicht jeder soll es sein. Ist der
Beleg schon gebucht, bleibt er — aber er soll dann auch nicht weiter im
Belegeingang als „noch zu buchen" stehen. Und manchmal ist gar nicht sicher,
ob die Datei belanglos ist; dann ist Wegraeumen richtig und Loeschen falsch.
Dafuer `beleg_verworfen`: eine Zeile je verworfenem Beleg, mit Grund. Sie
sagt „aus dem Eingang genommen", nicht „nie dagewesen".

`beleg_verworfen` ist selbst append-only und traegt den pauschalen Trigger:
Ein Verwerfen laesst sich nicht nachtraeglich umschreiben. Ruecknehmen laesst
es sich trotzdem — dafuer faellt die Zeile weg, und das ist ein DELETE, das
der Trigger ... verboete. Deshalb steht auf dieser Tabelle nur das
UPDATE-Verbot: Der Grund, aus dem ein Beleg im Eingang fehlt, soll
nachvollziehbar sein; dass er wieder auftaucht, ist kein GoBD-Vorgang,
sondern eine Korrektur am Arbeitsvorrat.

WARUM `beleg_extraktion` MITGEHT

Die Extraktion ist die maschinelle Lesart eines Belegs, nicht selbst eine
Aufzeichnung. Ist der Beleg fort, belegt sie nichts mehr. Der Fremdschluessel
wird deshalb auf `ON DELETE CASCADE` gestellt.

Ihr eigener Trigger bleibt streng, nur anders formuliert: Ein DELETE auf
`beleg_extraktion` ist genau dann erlaubt, wenn der zugehoerige Beleg im
selben Vorgang schon verschwunden ist. Bei einer Kaskade ist die Elternzeile
gelaufen, bevor die Kindtrigger feuern — die Abfrage findet sie nicht mehr
und laesst durch. Wer dagegen nur die Lesart eines noch vorhandenen Belegs
loeschen will, findet ihn und wird abgewiesen. Damit bleibt die Fundstellen-
Nachweiskette (B-07) an jedem existierenden Beleg vollstaendig.

WARUM DIE ANWENDUNG JETZT DELETE DARF

0013 hat der Rolle `fibuklar_app` UPDATE und DELETE auf allen Tabellen mit
Unveraenderbarkeits-Trigger entzogen. Fuer `beleg` und `beleg_extraktion`
wird DELETE zurueckgegeben — sonst liefe die neue Trigger-Regel ins Leere und
das Loeschen scheiterte an den Rechten statt an der Sache. UPDATE bleibt
entzogen.

`app.core.db` fuehrt die beiden Tabellen deshalb ab hier in einer eigenen
Liste, und `tests/test_rechte.py` prueft beide Klassen getrennt.
"""
from __future__ import annotations

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"

# Die Tabellen, deren Zeilen einen Beleg zu einer Aufzeichnung machen.
# `beleg_extraktion` steht NICHT dabei: Sie ist die Lesart, nicht die
# Aufzeichnung, und geht mit dem Beleg.
AUFZEICHNUNGEN = [
    ("buchung", "beleg_id", "einer Buchung"),
    ("anlagegut", "beleg_id", "einem Anlagegut"),
    ("abschlussbuchung", "eigenbeleg_id", "einer Abschlussbuchung"),
    ("afa_lauf", "eigenbeleg_id", "einem AfA-Lauf"),
    ("erech_rechnung", "beleg_id", "einer E-Rechnung"),
]


def _beleg_funktion() -> str:
    pruefungen = "\n".join(
        f"""
            IF EXISTS (SELECT 1 FROM {tabelle} WHERE {spalte} = OLD.id) THEN
                RAISE EXCEPTION
                    'Dieser Beleg gehoert zu {wozu} und ist aufzubewahren '
                    '(§ 147 Abs. 1 Nr. 4 AO). Loeschen ist nicht moeglich; '
                    'er laesst sich aber aus dem Belegeingang nehmen.'
                USING ERRCODE = 'integrity_constraint_violation';
            END IF;"""
        for tabelle, spalte, wozu in AUFZEICHNUNGEN
    )
    return f"""
        CREATE OR REPLACE FUNCTION fibu_beleg_unveraenderbar() RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION
                    'GoBD-Verstoss abgewehrt: beleg ist unveraenderbar '
                    '(UPDATE auf Zeile %). Grundlage: § 146 Abs. 4 AO, GoBD '
                    'Rz. 107 ff. Was ueber einen Beleg bekannt wird, gehoert '
                    'in beleg_extraktion.',
                    COALESCE(OLD.id::text, '?')
                USING ERRCODE = 'integrity_constraint_violation';
            END IF;
{pruefungen}
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql;
    """


_EXTRAKTION_FUNKTION = """
    CREATE OR REPLACE FUNCTION fibu_extraktion_folgt_beleg() RETURNS TRIGGER AS $$
    BEGIN
        IF TG_OP = 'UPDATE' THEN
            RAISE EXCEPTION
                'GoBD-Verstoss abgewehrt: beleg_extraktion ist unveraenderbar '
                '(UPDATE auf Zeile %). Eine neue Lesart bekommt einen neuen '
                'Lauf, sie ueberschreibt den alten nicht.',
                COALESCE(OLD.id::text, '?')
            USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        -- DELETE nur als Kaskade: Bei ON DELETE CASCADE ist die Elternzeile
        -- schon fort, wenn dieser Trigger feuert. Wer dagegen nur die Lesart
        -- eines vorhandenen Belegs loeschen will, findet ihn hier noch.
        IF EXISTS (SELECT 1 FROM beleg WHERE id = OLD.beleg_id) THEN
            RAISE EXCEPTION
                'Die Lesart eines vorhandenen Belegs laesst sich nicht '
                'loeschen — sie ist der Nachweis, woher die uebernommenen '
                'Werte stammen (B-07). Sie faellt mit dem Beleg.'
            USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN OLD;
    END;
    $$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.execute(_beleg_funktion())
    op.execute(_EXTRAKTION_FUNKTION)

    op.execute("DROP TRIGGER trg_beleg_unveraenderbar ON beleg")
    op.execute(
        "CREATE TRIGGER trg_beleg_unveraenderbar BEFORE UPDATE OR DELETE ON beleg"
        " FOR EACH ROW EXECUTE FUNCTION fibu_beleg_unveraenderbar()"
    )
    # ENABLE ALWAYS und nicht bloss ENABLE — der Fallstrick aus S0.3: ENABLE
    # setzt auf ORIGIN zurueck und macht den Trigger per
    # `session_replication_role = replica` umgehbar.
    op.execute("ALTER TABLE beleg ENABLE ALWAYS TRIGGER trg_beleg_unveraenderbar")

    op.execute("DROP TRIGGER trg_beleg_extraktion_unveraenderbar ON beleg_extraktion")
    op.execute(
        "CREATE TRIGGER trg_beleg_extraktion_unveraenderbar"
        " BEFORE UPDATE OR DELETE ON beleg_extraktion"
        " FOR EACH ROW EXECUTE FUNCTION fibu_extraktion_folgt_beleg()"
    )
    op.execute(
        "ALTER TABLE beleg_extraktion"
        " ENABLE ALWAYS TRIGGER trg_beleg_extraktion_unveraenderbar"
    )

    # Die Lesart faellt mit dem Beleg.
    op.execute(
        "ALTER TABLE beleg_extraktion DROP CONSTRAINT beleg_extraktion_beleg_id_fkey"
    )
    op.execute(
        "ALTER TABLE beleg_extraktion ADD CONSTRAINT beleg_extraktion_beleg_id_fkey"
        " FOREIGN KEY (beleg_id) REFERENCES beleg(id) ON DELETE CASCADE"
    )

    op.execute(
        """
        CREATE TABLE beleg_verworfen (
            beleg_id     UUID PRIMARY KEY REFERENCES beleg(id) ON DELETE CASCADE,
            grund        TEXT NOT NULL CHECK (length(btrim(grund)) > 0),
            verworfen_am TIMESTAMPTZ NOT NULL DEFAULT now(),
            verworfen_von UUID REFERENCES benutzer(id)
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE beleg_verworfen IS "
        "'Belege, die aus dem Belegeingang genommen wurden, ohne geloescht zu "
        "werden — weil sie schon gebucht sind oder weil nicht sicher ist, ob "
        "sie belanglos sind. Sagt „aus dem Eingang genommen“, nicht „nie "
        "dagewesen“. Der Beleg selbst bleibt unangetastet.'"
    )
    op.execute(
        "COMMENT ON COLUMN beleg_verworfen.grund IS "
        "'Warum. Pflicht und nicht leer: Ein Beleg, der ohne Begruendung aus "
        "dem Arbeitsvorrat verschwindet, ist in drei Monaten nicht mehr "
        "erklaerbar.'"
    )
    # Nur das UPDATE-Verbot. Die Begruendung steht im Kopf dieser Datei:
    # Ein Verwerfen soll sich nicht umschreiben lassen, aber zuruecknehmen
    # koennen muss man es.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION fibu_kein_update() RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'Diese Zeile laesst sich nicht aendern (% auf %). Wer etwas '
                'anderes festhalten will, nimmt sie zurueck und legt sie neu an.',
                TG_OP, TG_TABLE_NAME
            USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER trg_beleg_verworfen_kein_update
            BEFORE UPDATE ON beleg_verworfen
            FOR EACH ROW EXECUTE FUNCTION fibu_kein_update();
        """
    )
    op.execute(
        "ALTER TABLE beleg_verworfen"
        " ENABLE ALWAYS TRIGGER trg_beleg_verworfen_kein_update"
    )

    # 0013 hat der Anwendungsrolle UPDATE und DELETE auf allen Tabellen mit
    # Unveraenderbarkeits-Trigger entzogen. DELETE kommt hier zurueck, UPDATE
    # nicht. Der DO-Block, weil die Rolle auf einer Entwicklungsinstallation
    # ohne getrennte Benutzer nicht existieren muss (wie in 0020 und 0027).
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                GRANT DELETE ON beleg TO {ROLLE};
                GRANT DELETE ON beleg_extraktion TO {ROLLE};
                REVOKE UPDATE ON beleg_verworfen FROM {ROLLE};
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                REVOKE DELETE ON beleg FROM {ROLLE};
                REVOKE DELETE ON beleg_extraktion FROM {ROLLE};
            END IF;
        END
        $$;
        """
    )
    op.execute("DROP TABLE beleg_verworfen")
    op.execute("DROP FUNCTION IF EXISTS fibu_kein_update()")

    op.execute(
        "ALTER TABLE beleg_extraktion DROP CONSTRAINT beleg_extraktion_beleg_id_fkey"
    )
    op.execute(
        "ALTER TABLE beleg_extraktion ADD CONSTRAINT beleg_extraktion_beleg_id_fkey"
        " FOREIGN KEY (beleg_id) REFERENCES beleg(id) ON DELETE RESTRICT"
    )

    for tabelle, trigger in (
        ("beleg", "trg_beleg_unveraenderbar"),
        ("beleg_extraktion", "trg_beleg_extraktion_unveraenderbar"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {tabelle}")
        op.execute(
            f"CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {tabelle}"
            " FOR EACH ROW EXECUTE FUNCTION fibu_unveraenderbar()"
        )
        op.execute(f"ALTER TABLE {tabelle} ENABLE ALWAYS TRIGGER {trigger}")

    op.execute("DROP FUNCTION IF EXISTS fibu_beleg_unveraenderbar()")
    op.execute("DROP FUNCTION IF EXISTS fibu_extraktion_folgt_beleg()")

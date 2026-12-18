"""Ein stornierter Beleg liess sich nicht loeschen.

DER ANLASS

Ein Beleg war falsch gebucht — die MediaMarkt-Rechnung ueber einen Fire-TV-
Stick stand als „Buerobedarf" in den Buechern. Der Nutzer hat die Buchung
storniert, was der richtige Weg ist. Danach wollte er den Beleg loeschen und
bekam 19-mal dieselbe Absage: „Dieser Beleg gehoert zu einer Buchung und ist
aufzubewahren."

Das war falsch. Der Trigger aus 0029 prueft `buchung` ohne jede Bedingung —
auch eine **stornierte** Buchung zaehlt mit. Die Anwendung selbst rechnet
schon lange anders: `beleg_vorschlag._ABFRAGE` zaehlt nur Buchungen, die noch
gelten, und kommentiert das mit „Nach einem Storno ist der Beleg wieder offen
(STORNO-BELEG-01)". Trigger und Anwendung waren sich uneins, und der Nutzer
sass dazwischen fest: Er konnte weder buchen (der Beleg gilt als gebucht)
noch loeschen (die stornierte Buchung blockiert).

WAS HIER GEAENDERT WIRD

Nur die Bedingung fuer `buchung`. Sie lautet ab jetzt: Der Beleg ist eine
Aufzeichnung, solange eine Buchung auf ihn zeigt, die **noch gilt** — also
keine Stornobuchung ueber sich hat.

    DELETE erlaubt,  wenn alle Buchungen zum Beleg storniert sind.
    DELETE verboten, wenn auch nur eine Buchung noch gilt.

Alles andere bleibt unveraendert: UPDATE bleibt verboten, und Anlagegut,
Abschlussbuchung, AfA-Lauf und E-Rechnung blockieren weiterhin
unabhaengig vom Storno — sie tragen den Beleg als Nachweis ihrer selbst,
nicht als Nachweis eines Aufwands.

WARUM DAS VERTRETBAR IST

Die Aufbewahrungspflicht nach § 147 Abs. 1 Nr. 4 AO haengt an der
Aufzeichnung. Eine stornierte Buchung ist keine Aufzeichnung eines Aufwands
mehr: Der Vorgang steht vollstaendig in der Storno-Buchung samt Rueckbezug
(`stornobuchung_von_id`, GoBD Rz. 64), und der urspruengliche Beleg belegt
nichts mehr, was in die Auswertung eingeht. Der Loeschvorgang selbst bleibt
protokolliert: `belege.endgueltig_loeschen` schreibt vorher einen
`audit_log`-Eintrag mit Hash, Dateiname, Typ und Grund, und `audit_log` ist
unveraenderbar. „Ich habe sie geloescht" bleibt also von „ich habe sie nie
bekommen" unterscheidbar.

WER DAS NICHT WILL

Wer den Beleg behalten will, obwohl die Buchung storniert ist, laesst ihn
einfach stehen. Die Migration erlaubt, sie zwingt zu nichts.
"""
from __future__ import annotations

from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


# Die Pruefungen, die unabhaengig vom Storno gelten. `buchung` fehlt hier
# absichtlich und steht weiter unten mit eigener Bedingung.
_ANDERE_AUFZEICHNUNGEN = [
    ("anlagegut", "beleg_id", "einem Anlagegut"),
    ("abschlussbuchung", "eigenbeleg_id", "einer Abschlussbuchung"),
    ("afa_lauf", "eigenbeleg_id", "einem AfA-Lauf"),
    ("erech_rechnung", "beleg_id", "einer E-Rechnung"),
]


def _beleg_funktion(mit_storno: bool) -> str:
    """Die Trigger-Funktion, wahlweise mit der Storno-Ausnahme.

    `mit_storno=False` baut den Stand aus 0029 wieder auf — das ist der
    Rueckweg, und er muss nicht abgeschrieben, sondern nur richtig gewaehlt
    werden.
    """
    if mit_storno:
        buchung = """
            IF EXISTS (
                SELECT 1 FROM buchung bu
                 WHERE bu.beleg_id = OLD.id
                   AND NOT EXISTS (
                       SELECT 1 FROM buchung s WHERE s.stornobuchung_von_id = bu.id
                   )
            ) THEN
                RAISE EXCEPTION
                    'Dieser Beleg gehoert zu einer Buchung, die noch gilt, und '
                    'ist aufzubewahren (§ 147 Abs. 1 Nr. 4 AO). Loeschen ist '
                    'nicht moeglich; er laesst sich aus dem Belegeingang nehmen. '
                    'Ist die Buchung storniert, laesst er sich loeschen.'
                USING ERRCODE = 'integrity_constraint_violation';
            END IF;"""
    else:
        buchung = """
            IF EXISTS (SELECT 1 FROM buchung WHERE beleg_id = OLD.id) THEN
                RAISE EXCEPTION
                    'Dieser Beleg gehoert zu einer Buchung und ist aufzubewahren '
                    '(§ 147 Abs. 1 Nr. 4 AO). Loeschen ist nicht moeglich; '
                    'er laesst sich aber aus dem Belegeingang nehmen.'
                USING ERRCODE = 'integrity_constraint_violation';
            END IF;"""

    andere = "\n".join(
        f"""
            IF EXISTS (SELECT 1 FROM {tabelle} WHERE {spalte} = OLD.id) THEN
                RAISE EXCEPTION
                    'Dieser Beleg gehoert zu {wozu} und ist aufzubewahren '
                    '(§ 147 Abs. 1 Nr. 4 AO). Loeschen ist nicht moeglich; '
                    'er laesst sich aber aus dem Belegeingang nehmen.'
                USING ERRCODE = 'integrity_constraint_violation';
            END IF;"""
        for tabelle, spalte, wozu in _ANDERE_AUFZEICHNUNGEN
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
{buchung}
{andere}
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql;
    """


def upgrade() -> None:
    op.execute(_beleg_funktion(mit_storno=True))


def downgrade() -> None:
    op.execute(_beleg_funktion(mit_storno=False))

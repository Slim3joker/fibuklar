"""Vier Felder trugen personenbezogene Daten Dritter im Klartext.

DER BEFUND

`CLAUDE.md` verlangt: sensible Felder application-level verschluesselt. Die
Infrastruktur dafuer gibt es seit 0001 und sie ist in Gebrauch — TOTP-
Geheimnisse und die USt-IdNr. des Rechnungsstellers laufen durch
`sicherheit.feld_verschluesseln`. Vier Felder aus 0023 und 0024 sind daran
vorbeigebaut worden:

    bewirtung.teilnehmer       Die bewirteten Personen namentlich. Pflicht
                               nach § 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG, per CHECK
                               erzwungen — es ist also der Normalfall, nicht
                               die Ausnahme.
    bewirtung.anlass           Muss konkret sein; `_nachweis_pruefen` weist
                               „Geschaeftsessen" ausdruecklich zurueck. In der
                               Praxis steht dort wieder ein Name oder eine
                               Firma.
    geschenk.empfaenger        Name des Beschenkten, zusaetzlich mit einem
                               Suchindex auf der normierten Form.
    ki_vorschlag.eingabe_text  Der woertliche Satz des Nutzers, bis 2000
                               Zeichen — Inhalt unbestimmt, also im Zweifel
                               personenbezogen.

Die Aufzeichnung selbst ist pflichtig und rechtmaessig (Art. 6 Abs. 1 lit. c
DSGVO, § 4 Abs. 7 EStG). Offen war die technisch-organisatorische Massnahme
nach Art. 32 DSGVO — und zwar abweichend von der Behandlung aller uebrigen
personenbezogenen Stammdaten im selben Projekt, ohne dass die Abweichung
irgendwo begruendet gewesen waere.

Nicht verschluesselt werden `bewirtung.ort` (Name des Bewirtungsbetriebs) und
`geschenk.gegenstand` (die Sache): beides keine Angaben ueber eine natuerliche
Person. Jedes verschluesselte Feld ist eines, das sich nicht mehr auswerten
laesst; die Grenze wird hier bewusst gezogen und nicht weiter.

DER BLINDINDEX, UND WARUM ES OHNE IHN NICHT GEHT

`geschenk.empfaenger_norm` war kein Beiwerk, sondern die Fachlichkeit selbst:
Die Freigrenze des § 4 Abs. 5 S. 1 Nr. 1 EStG gilt je Empfaenger und
Wirtschaftsjahr, es muss also nach Empfaenger gesucht und gruppiert werden.
Fernet ist absichtlich nicht deterministisch — derselbe Name ergibt jedes Mal
einen anderen Schluesseltext. Ein verschluesseltes `empfaenger_norm` waere
damit wertlos: `WHERE empfaenger_norm = :e` faende nie etwas, und die
Freigrenze liefe still ins Leere. Genau die Art Fehler, die dieses Projekt
fuerchtet: das Formular sieht vollstaendig aus, die Zahl ist falsch.

An die Stelle tritt `empfaenger_hmac` — HMAC-SHA256 ueber den normierten Namen
mit einem aus `FELD_ENCRYPTION_KEY` abgeleiteten Zweckschluessel. Gleichheit
und B-Tree-Index bleiben, der Name laesst sich daraus nicht zurueckrechnen.
Die Begruendung, warum HMAC und nicht das blosse SHA-256 aus `email_hashen`,
steht bei `sicherheit.feld_blindindex`.

Die Spalte heisst nicht mehr `_norm`: Sie ist kein normierter Name mehr, und
ein Name, der das Gegenteil dessen sagt, was in der Spalte steht, ist die
naechste Fehlerquelle.

WARUM DIE MIGRATION DEN SCHLUESSEL VORAB PRUEFT

Nach dieser Migration kann die Anwendung ohne `FELD_ENCRYPTION_KEY` keine
Bewirtung und kein Geschenk mehr schreiben. Faellt das erst beim ersten
Geschaeftsessen auf, steht der Nutzer vor einem Fehler, den er nicht einordnen
kann. Die Pruefung steht deshalb am Anfang und laeuft auch dann, wenn es
nichts umzuschluesseln gibt.

WARUM DIE TRIGGER KURZ AUSGESCHALTET WERDEN

`bewirtung` und `geschenk` tragen seit 0024 einen Unveraenderbarkeits-Trigger,
seit 0025 auf `ENABLE ALWAYS`. Der Datenumzug ist ein UPDATE und liefe genau
dagegen. Er ist trotzdem keine Aenderung der Aufzeichnung im Sinne des § 146
Abs. 4 AO: Der aufgezeichnete Inhalt bleibt Zeichen fuer Zeichen derselbe, nur
seine Ablageform aendert sich — dieselbe Kategorie wie ein Umzug auf ein
anderes Dateisystem.

Wieder eingeschaltet wird mit `ENABLE ALWAYS TRIGGER`, nicht mit `ENABLE
TRIGGER`. Das ist der Fallstrick aus S0.3, an dem `demo_daten.py` schon
einmal haengengeblieben ist: `ENABLE` setzt einen Trigger auf ORIGIN zurueck
und macht ihn per `SET session_replication_role = replica` umgehbar. Am Ende
steht dieselbe Nachpruefung wie in 0025 — sie bricht ab, wenn danach
irgendein Trigger auf `fibu_unveraenderbar()` nicht auf ALWAYS steht.

WARUM DIESE MIGRATION ALS EINZIGE ANWENDUNGSCODE IMPORTIERT

Bisher tut das keine. Hier fuehrt kein Weg daran vorbei: Der Umzug braucht
denselben Schluessel und dieselbe Ableitung wie die Anwendung. Die Alternative
waere, Fernet und die HMAC-Ableitung in der Migration ein zweites Mal
auszuschreiben — zwei Kopien derselben Sache, die auseinanderlaufen, sobald
sich an der Schluesselableitung etwas aendert. Dann waeren die Altdaten nicht
mehr lesbar und niemand wuesste warum.
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text as sql

from app.core import sicherheit as sec
from app.services.abzug import empfaenger_normieren

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

# Die Tabellen, deren Unveraenderbarkeits-Trigger fuer den Umzug weichen muss.
GESCHUETZT = [
    ("bewirtung", "trg_bewirtung_unveraenderbar"),
    ("geschenk", "trg_geschenk_unveraenderbar"),
]

# Zweck des Blindindex — geht in die Schluesselableitung ein.
ZWECK_EMPFAENGER = "geschenk.empfaenger"


def _trigger(aktion: str) -> None:
    for tabelle, trigger in GESCHUETZT:
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_trigger t
                      JOIN pg_class c ON c.oid = t.tgrelid
                     WHERE c.relname = '{tabelle}' AND t.tgname = '{trigger}'
                ) THEN
                    ALTER TABLE {tabelle} {aktion} TRIGGER {trigger};
                END IF;
            END
            $$;
            """
        )


def _nachpruefung_trigger() -> None:
    """Wie 0025: kein Trigger auf fibu_unveraenderbar() darf auf ORIGIN stehen."""
    op.execute(
        """
        DO $$
        DECLARE offen text;
        BEGIN
            SELECT string_agg(c.relname || '.' || t.tgname, ', ' ORDER BY c.relname)
              INTO offen
              FROM pg_trigger t
              JOIN pg_class c ON c.oid = t.tgrelid
              JOIN pg_proc p ON p.oid = t.tgfoid
             WHERE NOT t.tgisinternal
               AND p.proname = 'fibu_unveraenderbar'
               AND t.tgenabled <> 'A';
            IF offen IS NOT NULL THEN
                RAISE EXCEPTION
                    'Diese Unveraenderbarkeits-Trigger stehen nicht auf ALWAYS '
                    'und waeren mit SET session_replication_role = replica zu '
                    'umgehen: %', offen;
            END IF;
        END
        $$;
        """
    )


def _schluessel_pruefen() -> None:
    """Bricht ab, wenn FELD_ENCRYPTION_KEY fehlt — vor der ersten Aenderung."""
    sec.feld_verschluesseln("probe")
    sec.feld_blindindex("probe", ZWECK_EMPFAENGER)


def upgrade() -> None:
    _schluessel_pruefen()

    op.execute("ALTER TABLE bewirtung ADD COLUMN teilnehmer_enc BYTEA")
    op.execute("ALTER TABLE bewirtung ADD COLUMN anlass_enc BYTEA")
    op.execute("ALTER TABLE geschenk ADD COLUMN empfaenger_enc BYTEA")
    op.execute("ALTER TABLE geschenk ADD COLUMN empfaenger_hmac BYTEA")
    op.execute("ALTER TABLE ki_vorschlag ADD COLUMN eingabe_text_enc BYTEA")

    # Kein try/finally um diesen Block. Das waere der erste Reflex, und es
    # waere falsch: PostgreSQL bricht nach einem Fehler die ganze Transaktion
    # ab, jede weitere Anweisung darin scheitert mit InFailedSqlTransaction —
    # das `ENABLE ALWAYS` im finally wuerde also nicht aufraeumen, sondern nur
    # die eigentliche Ursache ueberschreiben. Aufgeraeumt wird ohnehin: DDL
    # ist hier transaktional, ein Rollback nimmt das DISABLE mit zurueck.
    _trigger("DISABLE")

    db = op.get_bind()

    for zeile in db.execute(sql("SELECT id, teilnehmer, anlass FROM bewirtung")).all():
        db.execute(
            sql(
                "UPDATE bewirtung SET teilnehmer_enc = :t, anlass_enc = :a"
                " WHERE id = :id"
            ),
            {
                "t": sec.feld_verschluesseln(zeile[1]),
                "a": sec.feld_verschluesseln(zeile[2]),
                "id": zeile[0],
            },
        )

    for zeile in db.execute(sql("SELECT id, empfaenger FROM geschenk")).all():
        # Der Blindindex wird aus dem Klartext neu gebildet und nicht aus
        # `empfaenger_norm` uebernommen: So gilt genau eine Normierung,
        # naemlich die, die `abzug.empfaenger_normieren` heute vornimmt.
        db.execute(
            sql(
                "UPDATE geschenk SET empfaenger_enc = :e, empfaenger_hmac = :h"
                " WHERE id = :id"
            ),
            {
                "e": sec.feld_verschluesseln(zeile[1]),
                "h": sec.feld_blindindex(
                    empfaenger_normieren(zeile[1]), ZWECK_EMPFAENGER
                ),
                "id": zeile[0],
            },
        )

    for zeile in db.execute(
        sql("SELECT id, eingabe_text FROM ki_vorschlag WHERE eingabe_text IS NOT NULL")
    ).all():
        db.execute(
            sql("UPDATE ki_vorschlag SET eingabe_text_enc = :e WHERE id = :id"),
            {"e": sec.feld_verschluesseln(zeile[1]), "id": zeile[0]},
        )

    _trigger("ENABLE ALWAYS")

    # Die alten Spalten fallen; mit ihnen faellt der Tabellen-CHECK auf
    # `teilnehmer IS NOT NULL` und der Spalten-CHECK auf `empfaenger`
    # (PostgreSQL loescht eine CHECK-Bedingung mit der Spalte, auf die sie
    # sich stuetzt). Beide werden danach auf den neuen Spalten neu gesetzt —
    # diesmal benannt, damit die naechste Migration sie greifen kann.
    op.execute("ALTER TABLE bewirtung DROP COLUMN teilnehmer")
    op.execute("ALTER TABLE bewirtung DROP COLUMN anlass")
    op.execute("ALTER TABLE geschenk DROP COLUMN empfaenger")
    op.execute("ALTER TABLE geschenk DROP COLUMN empfaenger_norm")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN eingabe_text")

    op.execute(
        "ALTER TABLE bewirtung ADD CONSTRAINT ck_bewirtung_nachweis"
        " CHECK (anlass_art <> 'GESCHAEFTLICH'"
        "        OR (ort IS NOT NULL AND teilnehmer_enc IS NOT NULL"
        "            AND anlass_enc IS NOT NULL))"
    )
    # `feld_verschluesseln` gibt fuer den leeren String None zurueck. NOT NULL
    # traegt damit dieselbe Aussage wie das fruehere
    # `length(btrim(empfaenger)) > 0`: ein Geschenk ohne Empfaenger gibt es
    # nicht, sonst ist die Freigrenze nicht pruefbar.
    op.execute("ALTER TABLE geschenk ALTER COLUMN empfaenger_enc SET NOT NULL")
    op.execute("ALTER TABLE geschenk ALTER COLUMN empfaenger_hmac SET NOT NULL")

    op.execute("DROP INDEX IF EXISTS ix_geschenk_empfaenger")
    op.execute(
        "CREATE INDEX ix_geschenk_empfaenger"
        " ON geschenk (mandant_id, wj_id, empfaenger_hmac)"
    )

    op.execute(
        "COMMENT ON COLUMN bewirtung.teilnehmer_enc IS "
        "'Die bewirteten Personen namentlich (§ 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG). "
        "Fernet-verschluesselt als Massnahme nach Art. 32 DSGVO; die "
        "Aufzeichnung selbst ist pflichtig nach Art. 6 Abs. 1 lit. c DSGVO.'"
    )
    op.execute(
        "COMMENT ON COLUMN bewirtung.anlass_enc IS "
        "'Konkreter Anlass der Bewirtung (§ 4 Abs. 5 S. 1 Nr. 2 S. 2 EStG). "
        "Verschluesselt, weil ein konkreter Anlass regelmaessig die "
        "Geschaeftspartner benennt (Art. 32 DSGVO).'"
    )
    op.execute(
        "COMMENT ON COLUMN geschenk.empfaenger_enc IS "
        "'Name des Beschenkten (§ 4 Abs. 5 S. 1 Nr. 1 EStG). Fernet-"
        "verschluesselt (Art. 32 DSGVO); nicht durchsuchbar — dafuer "
        "empfaenger_hmac.'"
    )
    op.execute(
        "COMMENT ON COLUMN geschenk.empfaenger_hmac IS "
        "'Blindindex ueber den normierten Empfaengernamen (HMAC-SHA256, "
        "Schluessel aus FELD_ENCRYPTION_KEY). Traegt die Kumulierung je "
        "Empfaenger und Wirtschaftsjahr fuer die Freigrenze des § 4 Abs. 5 "
        "S. 1 Nr. 1 EStG, ohne den Namen preiszugeben.'"
    )
    op.execute(
        "COMMENT ON COLUMN ki_vorschlag.eingabe_text_enc IS "
        "'Der woertliche Satz des Nutzers an das Modell. Inhalt unbestimmt und "
        "damit im Zweifel personenbezogen — verschluesselt nach Art. 32 DSGVO.'"
    )

    _nachpruefung_trigger()


def downgrade() -> None:
    _schluessel_pruefen()

    op.execute("ALTER TABLE bewirtung ADD COLUMN teilnehmer TEXT")
    op.execute("ALTER TABLE bewirtung ADD COLUMN anlass TEXT")
    op.execute("ALTER TABLE geschenk ADD COLUMN empfaenger TEXT")
    op.execute("ALTER TABLE geschenk ADD COLUMN empfaenger_norm TEXT")
    op.execute("ALTER TABLE ki_vorschlag ADD COLUMN eingabe_text TEXT")

    # Kein try/finally, aus demselben Grund wie im Aufwaertsweg.
    _trigger("DISABLE")

    db = op.get_bind()

    for zeile in db.execute(
        sql("SELECT id, teilnehmer_enc, anlass_enc FROM bewirtung")
    ).all():
        db.execute(
            sql("UPDATE bewirtung SET teilnehmer = :t, anlass = :a WHERE id = :id"),
            {
                "t": sec.feld_entschluesseln(zeile[1]),
                "a": sec.feld_entschluesseln(zeile[2]),
                "id": zeile[0],
            },
        )

    for zeile in db.execute(sql("SELECT id, empfaenger_enc FROM geschenk")).all():
        klar = sec.feld_entschluesseln(zeile[1])
        db.execute(
            sql(
                "UPDATE geschenk SET empfaenger = :e, empfaenger_norm = :n"
                " WHERE id = :id"
            ),
            {
                "e": klar,
                "n": empfaenger_normieren(klar or ""),
                "id": zeile[0],
            },
        )

    for zeile in db.execute(
        sql(
            "SELECT id, eingabe_text_enc FROM ki_vorschlag"
            " WHERE eingabe_text_enc IS NOT NULL"
        )
    ).all():
        db.execute(
            sql("UPDATE ki_vorschlag SET eingabe_text = :e WHERE id = :id"),
            {"e": sec.feld_entschluesseln(zeile[1]), "id": zeile[0]},
        )

    _trigger("ENABLE ALWAYS")

    op.execute("ALTER TABLE bewirtung DROP CONSTRAINT ck_bewirtung_nachweis")
    op.execute("ALTER TABLE bewirtung DROP COLUMN teilnehmer_enc")
    op.execute("ALTER TABLE bewirtung DROP COLUMN anlass_enc")
    op.execute("ALTER TABLE geschenk DROP COLUMN empfaenger_enc")
    op.execute("ALTER TABLE geschenk DROP COLUMN empfaenger_hmac")
    op.execute("ALTER TABLE ki_vorschlag DROP COLUMN eingabe_text_enc")

    op.execute(
        "ALTER TABLE bewirtung ADD CONSTRAINT ck_bewirtung_nachweis"
        " CHECK (anlass_art <> 'GESCHAEFTLICH'"
        "        OR (ort IS NOT NULL AND teilnehmer IS NOT NULL"
        "            AND anlass IS NOT NULL))"
    )
    op.execute(
        "ALTER TABLE geschenk ADD CONSTRAINT ck_geschenk_empfaenger"
        " CHECK (length(btrim(empfaenger)) > 0)"
    )
    op.execute("ALTER TABLE geschenk ALTER COLUMN empfaenger SET NOT NULL")
    op.execute("ALTER TABLE geschenk ALTER COLUMN empfaenger_norm SET NOT NULL")

    op.execute("DROP INDEX IF EXISTS ix_geschenk_empfaenger")
    op.execute(
        "CREATE INDEX ix_geschenk_empfaenger"
        " ON geschenk (mandant_id, wj_id, empfaenger_norm)"
    )

    _nachpruefung_trigger()

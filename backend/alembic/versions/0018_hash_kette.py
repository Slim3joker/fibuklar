"""Die Hash-Kette bekommt ihre beiden fehlenden Felder und ihre Grenze.

Behebt die Befunde B-03 und B-05 der Erhebung vom 03.09.2026: `hash_prev` und
`hash` stehen seit `0001` im Schema und wurden von keinem INSERT befuellt — in
jeder Buchungszeile NULL, obwohl der Kommentar daneben eine funktionierende
Kette behauptete. Von den vier in `docs/SECURITY.md` geforderten Kettenfeldern
fehlten zwei ganz.

Rechtlicher Hintergrund: § 146 Abs. 4 AO (der urspruengliche Inhalt muss
feststellbar bleiben), § 158 AO (Beweiskraft der Buchfuehrung).

WARUM DIE SPALTEN NULLABLE UND OHNE DEFAULT SIND

Nicht aus Vorsicht, sondern weil alles andere Fabrikation waere. Der gesamte
heutige Bestand liegt links der Grenze: keine einzige Zeile traegt einen Hash,
und nachtragen laesst sich keiner — `trg_buchung_unveraenderbar` weist jedes
UPDATE ab und steht seit `0013` auf ENABLE ALWAYS. Der einzige Weg daran vorbei
waere `ALTER TABLE ... DISABLE TRIGGER`, also ein GoBD-Verstoss zur Herstellung
eines GoBD-Nachweises.

Die Falle dabei: `ADD COLUMN ... NOT NULL DEFAULT` feuert den
Unveraenderbarkeits-Trigger **nicht** — DDL loest keine Zeilentrigger aus. Ein
DEFAULT haette also lautlos jeder Altzeile einen Kettenplatz gegeben, den sie
nie hatte. NULL ist die einzige ehrliche Angabe fuer eine Zeile, die nie in der
Kette war; was NULL bedeutet, steht im Spaltenkommentar.

WO DIE GRENZE STEHT

Nirgends als eigenes Feld und in keiner neuen Tabelle. Sie IST je Kette die
Zeile mit `kette_seq = 1`. Diese Zeile ist unveraenderbar und durch ihren
eigenen Hash gebunden, ihre `beleg_nr` steht selbst im Hash-Umfang — die Grenze
laesst sich also nicht verschieben, ohne die Kette zu brechen. Eine
zusaetzliche Stichtagsspalte waere ein weiteres Datum, das nach dem INSERT
niemand mehr korrigieren kann, und in derselben Datenbank ohne Beweiswert.

WAS DIESE MIGRATION AUSDRUECKLICH NICHT ANLEGT

Einen BEFORE-INSERT-Trigger, der jede hashlose neue Zeile abweist. Er waere die
straffere Zusage, braeche aber acht rohe `INSERT INTO buchung` in drei
Testdateien — darunter das Bewirtungsbeispiel, das `CLAUDE.md` als
Regressionsschutz Nr. 1 des Spec-Reviews fuehrt. Schlimmer: In
`test_kern_schema.py` wird der Kopf vor den unausgeglichenen Positionen
gesetzt, und der Test erwartet die Meldung des DEFERRED-Ausgleichstriggers beim
`commit()`; eine CheckViolation am Kopf traefe frueher, und der Test verloere
seinen Pruefgegenstand, ohne dass es jemand bemerkt. Die Vollstaendigkeitszusage
traegt stattdessen der Pruefbericht (Klasse „zeile_ohne_kette").

DOWNGRADE

Loescht Spalten, Index und Bedingungen — und damit unwiederbringlich saemtliche
Kettendaten. Nach der ersten geschriebenen Zeile darf er nicht mehr gefahren
werden.

Revision ID: 0018
Revises: 0017
"""
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE buchung ADD COLUMN hash_algo VARCHAR(20);")
    op.execute("ALTER TABLE buchung ADD COLUMN kette_seq BIGINT;")

    # Ganz oder gar nicht. Diese Bedingung macht genau den Zustand
    # unspeicherbar, den B-03 und B-05 beschreiben: eine Zeile, die so tut, als
    # gehoere sie zur Kette, ohne es zu tun.
    op.execute(
        """
        ALTER TABLE buchung ADD CONSTRAINT ck_buchung_kette_ganz CHECK (
            (hash IS NULL AND hash_prev IS NULL
                          AND hash_algo IS NULL AND kette_seq IS NULL)
         OR (hash IS NOT NULL AND hash_prev IS NOT NULL
                              AND hash_algo IS NOT NULL AND kette_seq IS NOT NULL)
        );
        """
    )
    # Das Muster schliesst die bpchar-Falle mit: hash ist CHAR(64) und
    # blank-padded, ein zu kurzer Wert wird mit Leerzeichen aufgefuellt und
    # erfuellt das Muster dann nicht mehr.
    op.execute(
        "ALTER TABLE buchung ADD CONSTRAINT ck_buchung_hash_hex"
        " CHECK (hash IS NULL OR hash ~ '^[0-9a-f]{64}$');"
    )
    op.execute(
        "ALTER TABLE buchung ADD CONSTRAINT ck_buchung_hash_prev_hex"
        " CHECK (hash_prev IS NULL OR hash_prev ~ '^[0-9a-f]{64}$');"
    )
    op.execute(
        "ALTER TABLE buchung ADD CONSTRAINT ck_buchung_kette_seq"
        " CHECK (kette_seq IS NULL OR kette_seq >= 1);"
    )
    # Die Fassung benennt Serialisierung UND Hashfunktion. 'SHA-256' allein
    # waere kein Versionsmechanismus: es nennt nur den Digest, nicht die
    # Regeln darunter, und die sind wegen der Unveraenderbarkeit nie
    # nachtraeglich zu aendern.
    op.execute(
        "ALTER TABLE buchung ADD CONSTRAINT ck_buchung_hash_algo"
        " CHECK (hash_algo IS NULL OR hash_algo = 'SHA-256/kette-1');"
    )

    # Zwei Zeilen mit derselben Kettenposition sind damit nicht speicherbar —
    # ohne diesen Index liefe eine Gabelung stumm durch. Derselbe Index
    # bedient den Vorgaengerzugriff des Schreibers (ORDER BY kette_seq DESC
    # LIMIT 1); das partielle WHERE laesst die Altzeilen draussen, der Index
    # legt sich also gegen den Bestand ohne Verletzung an.
    op.execute(
        "CREATE UNIQUE INDEX ux_buchung_kette ON buchung (mandant_id, wj_id, kette_seq)"
        " WHERE kette_seq IS NOT NULL;"
    )

    op.execute(
        """
        COMMENT ON COLUMN buchung.kette_seq IS
        'Position in der Hash-Kette je (mandant_id, wj_id), streng monoton ab 1 '
        '(docs/SECURITY.md, Kapitel Unveraenderbarkeit). NULL = vor Beginn der '
        'Kette erfasst (Migration 0018); nicht nachtraeglich befuellbar, weil '
        'buchung unveraenderbar ist (§ 146 Abs. 4 AO).';
        """
    )
    op.execute(
        """
        COMMENT ON COLUMN buchung.hash_algo IS
        'Serialisierungs- und Hashfassung dieser Zeile, Start SHA-256/kette-1. '
        'Die Fassung benennt beides: den Digest UND die Serialisierungsregeln aus '
        'app/services/kette.py. NULL = ungekettete Altzeile.';
        """
    )

    # Der Kettenzaehler, eine zweite Zeile im vorhandenen Nummernkreis. Das ist
    # keine Buchung, sondern eine Zaehlerzeile: nummernkreis traegt keinen
    # Unveraenderbarkeits-Trigger.
    op.execute(
        "INSERT INTO nummernkreis (wj_id, art, naechste_nr)"
        " SELECT id, 'KETTE', 1 FROM wirtschaftsjahr"
        " ON CONFLICT DO NOTHING;"
    )


def downgrade() -> None:
    # ACHTUNG: Nach der ersten geschriebenen Kettenzeile ist dieser Weg
    # verboten — er loescht Beweismittel, nicht Struktur.
    op.execute("DELETE FROM nummernkreis WHERE art = 'KETTE';")
    op.execute("DROP INDEX IF EXISTS ux_buchung_kette;")
    for bedingung in (
        "ck_buchung_hash_algo",
        "ck_buchung_kette_seq",
        "ck_buchung_hash_prev_hex",
        "ck_buchung_hash_hex",
        "ck_buchung_kette_ganz",
    ):
        op.execute(f"ALTER TABLE buchung DROP CONSTRAINT IF EXISTS {bedingung};")
    op.execute("ALTER TABLE buchung DROP COLUMN IF EXISTS kette_seq;")
    op.execute("ALTER TABLE buchung DROP COLUMN IF EXISTS hash_algo;")

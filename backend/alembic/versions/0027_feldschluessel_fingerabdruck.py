"""Die Datenbank haelt fest, unter welchem Schluessel ihre Blindindizes liegen.

DER BEFUND

Migration 0026 hat vier Felder verschluesselt und fuer `geschenk.empfaenger`
einen Blindindex eingefuehrt. `SECURITY.md` haelt seither eine offene Aufgabe
fest: ein Rotationsverfahren, das die Bestandsdaten umschluesselt. Diese
Migration ist der erste Teil davon — der Teil, der verhindert, dass eine
halbe Rotation unbemerkt bleibt.

Die Verschluesselung selbst vertraegt einen Schluesselwechsel ohne
Umschluesseln: Der abgeloeste Schluessel steht seither in
`FELD_ENCRYPTION_KEY_ALT`, `MultiFernet` entschluesselt weiter, und die
Anwendung laeuft, bis `wartung/schluessel_rotieren.py` durchgelaufen ist.

Der Blindindex vertraegt ihn nicht. Er wird aus dem aktuellen Schluessel
abgeleitet; mit einem neuen Schluessel trifft `WHERE empfaenger_hmac = :e`
keine einzige Bestandszeile mehr. Und das faellt nicht als Fehler auf,
sondern als leere Treffermenge: Die Freigrenze des § 4 Abs. 5 S. 1 Nr. 1
EStG faende zu jedem Empfaenger keine Vorgeschenke, jedes Geschenk liefe als
das erste durch und landete auf dem abziehbaren Konto. Die Maske sieht
vollstaendig aus, die Zahl ist falsch — genau der Fehlertyp, wegen dem es
`steuerschluessel.verifiziert` gibt.

Ein Schluesselwechsel ohne Rotation muss also laut sein. Dafuer braucht es
einen Wert in der Datenbank, an dem sich der Schluessel wiedererkennen laesst.

WARUM EIN HMAC UND NICHT DER SCHLUESSEL

Abgelegt wird nicht der Schluessel, sondern ein HMAC ueber eine feste Probe
(`sicherheit.schluessel_fingerabdruck`). Er wechselt mit dem Schluessel, gibt
ihn aber nicht preis: Wer die Datenbank hat, kann aus dem Fingerabdruck nichts
entschluesseln und nichts vorausberechnen. Ein Datenbankleck wird durch diese
Spalte um nichts schlimmer — anders als bei einer Pruefsumme ueber den
Schluessel selbst, die einen Rateangriff gegen ihn erst ermoeglichte.

WARUM GENAU EINE ZEILE

Die Aussage ist eine Eigenschaft der Datenbank, nicht eines Mandanten: Es gibt
einen Feldschluessel fuer die ganze Installation. Zwei Zeilen waeren zwei
widersprechende Antworten auf dieselbe Frage, und die Startpruefung muesste
sich eine aussuchen. `CHECK (id = 1)` schliesst das aus, statt es zu
verabreden.

WARUM DIE ANWENDUNG HIER NUR LESEN DARF

Die Zeile ist der Riegel, gegen den die Startpruefung prueft. Duerfte die
Anwendung sie schreiben, koennte ein Fehler in ihr den Riegel verstellen und
die Pruefung ginge kuenftig gruen aus, ohne dass jemals etwas rotiert wurde.
Geschrieben wird sie nur vom Rotationswerkzeug, und das laeuft als
Eigentuemerin.
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text as sql

from app.core import sicherheit as sec

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

ROLLE = "fibuklar_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE feld_schluessel (
            id            SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
            fingerabdruck BYTEA NOT NULL,
            gesetzt_am    TIMESTAMPTZ NOT NULL DEFAULT now(),
            notiz         TEXT
        )
        """
    )
    op.execute(
        "COMMENT ON TABLE feld_schluessel IS "
        "'Unter welchem Feldschluessel die Blindindizes dieser Datenbank "
        "gebildet sind. Genau eine Zeile. Geschrieben ausschliesslich von "
        "app/wartung/schluessel_rotieren.py, gelesen beim Start.'"
    )
    op.execute(
        "COMMENT ON COLUMN feld_schluessel.fingerabdruck IS "
        "'HMAC-SHA256 ueber eine feste Probe unter dem aktuellen "
        "FELD_ENCRYPTION_KEY (sicherheit.schluessel_fingerabdruck). Kein "
        "Geheimnis: wechselt mit dem Schluessel, gibt ihn nicht preis.'"
    )
    op.execute(
        "COMMENT ON COLUMN feld_schluessel.notiz IS "
        "'Warum zuletzt rotiert wurde — planmaessig, Verdacht auf "
        "Kompromittierung, Personalwechsel. Kapitel 12 SECURITY.md verlangt "
        "das Vorgehen bei Kompromittierungsverdacht dokumentiert; hier steht "
        "der Fall, nicht das Verfahren.'"
    )

    # Der Fingerabdruck des Schluessels, unter dem die Bestandsdaten JETZT
    # liegen — vor dieser Migration wurde nichts rotiert, es ist also der
    # aktuelle. Faellt hier der Schluessel aus, bricht die Migration ab, und
    # das ist richtig: Eine Installation ohne FELD_ENCRYPTION_KEY hat nach
    # 0026 ohnehin keine lesbaren Bewirtungsnachweise mehr.
    op.get_bind().execute(
        sql(
            "INSERT INTO feld_schluessel (id, fingerabdruck, notiz)"
            " VALUES (1, :f, :n)"
        ),
        {
            "f": sec.schluessel_fingerabdruck(),
            "n": "Erstaufnahme mit Migration 0027 — nicht rotiert, nur erfasst.",
        },
    )

    # Lesen ja, schreiben nein. Die Begruendung steht im Kopf dieser Datei.
    # Der DO-Block, weil die Rolle auf einer Entwicklungsinstallation ohne
    # getrennte Benutzer nicht existieren muss (wie in 0020).
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLLE}') THEN
                REVOKE INSERT, UPDATE, DELETE ON feld_schluessel FROM {ROLLE};
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE feld_schluessel")

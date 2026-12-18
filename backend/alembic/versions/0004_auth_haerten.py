"""Anmeldung haerten: Anmeldevorgang, TOTP-Replay-Schutz, sicherer Faktorwechsel

Revision ID: 0004
Revises: 0003
Create Date: 2026-08-24

Ergebnis des Sicherheitsreviews vom 24.08.2026 (33 bestaetigte Befunde,
28 davon durch ausgefuehrten Code belegt). Diese Migration schafft die
Datengrundlage fuer vier Korrekturen:

SITZUNG-01 — Die beiden Anmeldeschritte waren nicht aneinander gebunden.
  `zweiten_faktor_pruefen` und `sitzung_anlegen` nahmen einfach eine
  Benutzer-ID entgegen; wer sie kannte und EINEN Faktor besass, bekam eine
  gueltige Sitzung, ohne je ein Passwort geliefert zu haben. Die Tabelle
  `anmeldevorgang` ist das fehlende Bindeglied: Schritt 1 stellt ein
  kurzlebiges Token aus, Schritt 2 verlangt es.

ZWEIFAKTOR-01 — Ein TOTP-Code ist ein EINMAL-Passwort, war hier aber bis zu
  90 Sekunden lang beliebig oft einloesbar (drei Zeitfenster à 30 Sekunden).
  `totp_verbraucht` vermerkt jeden eingeloesten Zeitschritt; der Primaerschluessel
  entscheidet das Wettrennen zwischen gleichzeitigen Anfragen.

ZWEIFAKTOR-05 — `totp_einrichten` loeschte das bestehende Geheimnis sofort und
  machte damit den Authenticator des Kunden tot, bevor etwas Neues bestaetigt
  war. Ein neues Geheimnis geht kuenftig nach `totp_secret_neu_enc` und wird
  erst bei erfolgreicher Bestaetigung uebernommen.

DATEN-02 — Die Sperre liess sich zum dauerhaften Aussperren missbrauchen, weil
  sie bei jedem weiteren Fehlversuch verlaengert wurde. `gesperrt_seit` erlaubt
  es, eine laufende Sperre nicht immer wieder neu zu starten.
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE anmeldevorgang (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            -- Nur der Hash. Der Rohwert geht einmalig an den Browser.
            token_hash   CHAR(64) NOT NULL UNIQUE,
            benutzer_id  UUID NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
            erstellt_am  TIMESTAMPTZ NOT NULL DEFAULT now(),
            laeuft_ab_am TIMESTAMPTZ NOT NULL,
            verbraucht_am TIMESTAMPTZ,
            ip           INET,
            -- Unterscheidet den Anmeldevorgang vom Einrichtungsvorgang nach
            -- der Registrierung. Letzterer darf 2FA einrichten, aber keine
            -- Sitzung eroeffnen.
            zweck        TEXT NOT NULL DEFAULT 'ANMELDUNG'
                         CHECK (zweck IN ('ANMELDUNG', 'EINRICHTUNG'))
        );
        CREATE INDEX ix_anmeldevorgang_offen ON anmeldevorgang (benutzer_id)
            WHERE verbraucht_am IS NULL;

        COMMENT ON TABLE anmeldevorgang IS
            'Bindeglied zwischen Passwortschritt und zweitem Faktor (Befund SITZUNG-01). '
            'Kurzlebig, einmalig verwendbar.';
        """
    )

    op.execute(
        """
        CREATE TABLE totp_verbraucht (
            benutzer_id UUID NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
            -- Unix-Zeit geteilt durch 30 — der Zeitschritt des Codes
            zeitschritt BIGINT NOT NULL,
            verbraucht_am TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (benutzer_id, zeitschritt)
        );

        COMMENT ON TABLE totp_verbraucht IS
            'Verhindert die Wiederverwendung eines TOTP-Codes (Befund ZWEIFAKTOR-01). '
            'Der Primaerschluessel entscheidet zugleich gleichzeitige Anfragen.';
        """
    )

    op.execute(
        """
        ALTER TABLE benutzer
            ADD COLUMN totp_secret_neu_enc BYTEA,
            ADD COLUMN gesperrt_seit       TIMESTAMPTZ;

        COMMENT ON COLUMN benutzer.totp_secret_neu_enc IS
            'Noch unbestaetigtes neues TOTP-Geheimnis. Der bisherige zweite Faktor '
            'bleibt gueltig, bis das neue bestaetigt ist (Befund ZWEIFAKTOR-05).';
        COMMENT ON COLUMN benutzer.gesperrt_seit IS
            'Beginn der laufenden Sperre. Verhindert, dass weitere Fehlversuche die '
            'Sperre endlos verlaengern und den Inhaber dauerhaft aussperren (DATEN-02).';
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE benutzer
            DROP COLUMN IF EXISTS gesperrt_seit,
            DROP COLUMN IF EXISTS totp_secret_neu_enc;
        DROP TABLE IF EXISTS totp_verbraucht;
        DROP TABLE IF EXISTS anmeldevorgang;
        """
    )

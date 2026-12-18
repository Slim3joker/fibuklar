"""Authentifizierung: Benutzer, 2FA, Wiederherstellungscodes, Sitzungen

Revision ID: 0003
Revises: 0002
Create Date: 2026-08-24

Rechts- und Sicherheitsgrundlagen (SECURITY.md §2, §4):
  - Argon2id fuer Passwoerter, kein bcrypt.
  - 2FA (TOTP) verpflichtend vor dem ersten produktiven Login.
  - Sitzungen: 30 Minuten Inaktivitaet, 12 Stunden absolut.
  - Anmeldevorgaenge werden im Audit-Log gefuehrt (GoBD-relevant, da sie
    den Zugriff auf Buchfuehrungsdaten dokumentieren).
  - DSGVO Art. 32: TOTP-Geheimnis wird application-level verschluesselt
    abgelegt, nicht im Klartext.

Anders als Buchungen sind diese Tabellen VERAENDERBAR — eine Sitzung muss ihre
letzte Aktivitaet fortschreiben koennen. Der Immutability-Trigger gilt hier
also bewusst nicht. Ausnahme: benutzer_ereignis ist append-only.

Wiederherstellungscodes gehen auf Befund SEC-03 zurueck: 2FA-Pflicht ohne
Notfallcodes bedeutet, dass ein verlorenes Handy den Zugang zu acht bis zehn
Jahren Buchfuehrung dauerhaft sperrt.
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE benutzer (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id           UUID REFERENCES mandant(id) ON DELETE RESTRICT,

            -- E-Mail als Anmeldename. CITEXT waere schoener, braucht aber eine
            -- Extension; stattdessen wird beim Schreiben normalisiert und ein
            -- funktionaler Unique-Index gesetzt.
            email                TEXT NOT NULL,
            passwort_hash        TEXT NOT NULL,

            -- TOTP-Geheimnis verschluesselt (DSGVO Art. 32). Wer die Datenbank
            -- liest, darf damit keinen zweiten Faktor erzeugen koennen.
            totp_secret_enc      BYTEA,
            totp_bestaetigt_am   TIMESTAMPTZ,

            aktiv                BOOLEAN NOT NULL DEFAULT TRUE,
            gesperrt_bis         TIMESTAMPTZ,
            fehlversuche         SMALLINT NOT NULL DEFAULT 0,

            passwort_geaendert_am TIMESTAMPTZ NOT NULL DEFAULT now(),
            letzter_login_am      TIMESTAMPTZ,

            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),

            CHECK (fehlversuche >= 0)
        );

        CREATE UNIQUE INDEX ux_benutzer_email ON benutzer (lower(email));

        COMMENT ON TABLE benutzer IS
            'Anmeldekonto. SECURITY.md §2 — kein OAuth, Finanzdaten haengen nicht '
            'an einem externen Identitaetsanbieter.';
        COMMENT ON COLUMN benutzer.totp_secret_enc IS
            'Application-Level verschluesselt (DSGVO Art. 32).';
        COMMENT ON COLUMN benutzer.totp_bestaetigt_am IS
            'Gesetzt, sobald der Nutzer die Einrichtung mit einem gueltigen Code '
            'bestaetigt hat. Vorher ist 2FA eingerichtet, aber nicht scharf.';
        """
    )

    op.execute(
        """
        CREATE TABLE benutzer_wiederherstellungscode (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            benutzer_id   UUID NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,
            -- Nur der Hash. Ein Wiederherstellungscode ist ein zweites Passwort.
            code_hash     TEXT NOT NULL,
            verbraucht_am TIMESTAMPTZ,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX ix_wiederherstellung_benutzer
            ON benutzer_wiederherstellungscode (benutzer_id)
            WHERE verbraucht_am IS NULL;

        COMMENT ON TABLE benutzer_wiederherstellungscode IS
            'Notfallcodes fuer verlorenen zweiten Faktor (Befund SEC-03). '
            'Ohne sie sperrt ein verlorenes Handy den Zugang zur Buchfuehrung dauerhaft.';
        """
    )

    op.execute(
        """
        CREATE TABLE sitzung (
            id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            benutzer_id        UUID NOT NULL REFERENCES benutzer(id) ON DELETE CASCADE,

            -- Nur der Hash des Sitzungstokens. Ein Datenbankleck darf keine
            -- uebernehmbaren Sitzungen ergeben.
            token_hash         CHAR(64) NOT NULL UNIQUE,

            erstellt_am        TIMESTAMPTZ NOT NULL DEFAULT now(),
            letzte_aktivitaet  TIMESTAMPTZ NOT NULL DEFAULT now(),
            -- Absolute Obergrenze, 12 Stunden (SECURITY.md §2)
            laeuft_ab_am       TIMESTAMPTZ NOT NULL,
            beendet_am         TIMESTAMPTZ,
            beendet_grund      TEXT,

            ip                 INET,
            user_agent         TEXT,

            -- Zeitpunkt der letzten Passwort-/Passkey-Bestaetigung. Sensible
            -- Aktionen (Storno, Datenexport, Mandant loeschen) verlangen eine
            -- frische Bestaetigung.
            reauth_am          TIMESTAMPTZ
        );
        CREATE INDEX ix_sitzung_benutzer ON sitzung (benutzer_id)
            WHERE beendet_am IS NULL;

        COMMENT ON TABLE sitzung IS
            'Serverseitige Sitzung. Das Cookie traegt nur den Rohtoken, die '
            'Datenbank nur dessen SHA-256-Hash.';
        """
    )

    op.execute(
        """
        CREATE TABLE anmeldeversuch (
            id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            zeitpunkt    TIMESTAMPTZ NOT NULL DEFAULT now(),
            email_hash   CHAR(64),
            ip           INET,
            erfolg       BOOLEAN NOT NULL,
            grund        TEXT
        );
        CREATE INDEX ix_anmeldeversuch_ip   ON anmeldeversuch (ip, zeitpunkt);
        CREATE INDEX ix_anmeldeversuch_mail ON anmeldeversuch (email_hash, zeitpunkt);

        COMMENT ON TABLE anmeldeversuch IS
            'Grundlage fuer Sperren und Rate-Limiting. Die E-Mail steht nur als '
            'Hash darin — ein Log soll keine Nutzerliste sein (SECURITY.md §4).';
        """
    )

    # Anmeldevorgaenge gehoeren ins Audit-Log, das bereits append-only ist.
    op.execute(
        """
        COMMENT ON COLUMN audit_log.aktion IS
            'z. B. LOGIN, LOGOUT, LOGIN_FEHLGESCHLAGEN, 2FA_AKTIVIERT, '
            'CREATE_BUCHUNG, STORNO, EXPORT_Z3';
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS anmeldeversuch;
        DROP TABLE IF EXISTS sitzung;
        DROP TABLE IF EXISTS benutzer_wiederherstellungscode;
        DROP TABLE IF EXISTS benutzer;
        """
    )

"""Bankregeln „Gegenpartei → Kategorie" — BANK-REGEL-01.

DER ANLASS

Wer jeden Monat dieselben Abbuchungen (ElevenLabs, Anthropic, Rundfunkbeitrag)
von Hand einer Kategorie zuordnet, hört irgendwann auf, genau hinzusehen. Eine
Regel merkt sich die Zuordnung — und macht daraus einen VORSCHLAG.

WAS EINE REGEL NICHT TUT

Sie bucht nicht. Der Umsatz bleibt OFFEN, bis ein Mensch bestätigt; Buchungen
sind unveränderbar (§ 146 Abs. 4 AO, DB-Trigger), ein automatisch erzeugter
Fehler wäre nur per Storno zu korrigieren. Die Regel füllt nur die Maske vor.

WAS IN DER ZEILE STEHT

Ein Textmuster (Teilstring der Gegenpartei, Groß/Klein egal), die Richtung
(AUSGABE oder EINNAHME — eine Rückerstattung ist eine andere Richtung und
trifft die Regel der Ausgabe nicht), und die Aktion: KATEGORIE (mit
Kategorie-Schlüssel und bei Ausgaben dem Umsatzsteuer-Schlüssel, den der
Nutzer bei der ersten Zuordnung gewählt hat) oder ABLEGEN (mit Grund, zum
Beispiel „privat").

Regeln werden nicht gelöscht, sondern deaktiviert: Wer später fragt, warum ein
Umsatz so vorgeschlagen wurde, findet die Regel noch.

Revision ID: 0048
Revises: 0047
"""
from __future__ import annotations

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE bank_regel (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mandant_id    UUID NOT NULL REFERENCES mandant(id) ON DELETE RESTRICT,

            -- Mindestens drei Zeichen: "a" wuerde fast jede Gegenpartei treffen.
            muster        TEXT NOT NULL CHECK (length(btrim(muster)) >= 3),
            richtung      TEXT NOT NULL CHECK (richtung IN ('AUSGABE', 'EINNAHME')),
            aktion        TEXT NOT NULL CHECK (aktion IN ('KATEGORIE', 'ABLEGEN')),

            -- Kein Fremdschluessel: kategorie.schluessel ist zwar eindeutig,
            -- aber Kategorien haben einen Gueltigkeitszeitraum. Der Dienst
            -- prueft beim Anlegen und beim Anwenden.
            kategorie_schluessel TEXT,
            steuerschluessel     TEXT,
            grund         TEXT,

            aktiv         BOOLEAN NOT NULL DEFAULT TRUE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by    UUID,
            deaktiviert_am TIMESTAMPTZ,

            CHECK ((aktion = 'KATEGORIE') = (kategorie_schluessel IS NOT NULL)),
            CHECK (aktion <> 'ABLEGEN' OR length(btrim(coalesce(grund, ''))) >= 3),
            CHECK (aktiv OR deaktiviert_am IS NOT NULL)
        );
        CREATE UNIQUE INDEX ux_bank_regel_aktiv
            ON bank_regel (mandant_id, lower(btrim(muster)), richtung)
         WHERE aktiv;
        CREATE INDEX ix_bank_regel_mandant ON bank_regel (mandant_id, aktiv);

        COMMENT ON TABLE bank_regel IS
            'Gelernte Zuordnung Gegenpartei -> Kategorie. Nur ein Vorschlag '
            'fuer die Maske; gebucht wird erst nach Bestaetigung (§ 146 Abs. 4 '
            'AO). Deaktiviert statt geloescht, damit der Vorschlag erklaerbar '
            'bleibt.';
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS bank_regel;")

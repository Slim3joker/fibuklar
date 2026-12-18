"""Zwei Angaben fehlten, um § 13b in die Voranmeldung zu bekommen (S6.2, S6.5).

Die UStVA ist seit jeher datengetrieben: Welche Buchung in welche Kennziffer
laeuft, steht in `steuerschluessel`, nicht im Code. Fuer Umsatz- und Vorsteuer
reichte das. Fuer § 13b UStG und den innergemeinschaftlichen Erwerb nicht —
und zwar aus zwei Gruenden, die beide Spalten sind und keine Logik.

**1. Ein § 13b-Beleg fuellt DREI Kennziffern, nicht zwei.**

    46 / 84   Bemessungsgrundlage
    47 / 85   die geschuldete Steuer
    67        die Vorsteuer aus derselben Leistung

Die Tabelle kannte nur `ustva_kz_bemessung` und `ustva_kz_steuer`. Die dritte
Zahl liess sich gar nicht hinterlegen, und deshalb waere Kennziffer 67 auch
dann leer geblieben, wenn jemand die § 13b-Schluessel ausgefuellt haette.
Dasselbe beim innergemeinschaftlichen Erwerb: Kz 89/93 fuer den Erwerb, Kz 61
fuer die Vorsteuer daraus. `ustva_kz_vorsteuer` traegt sie.

Dass die beiden zusammengehoeren, ist keine Feinheit: Kz 61 ohne 89 oder 93
wird vom Finanzamt maschinell beanstandet (EUR_MVP0.md S6.2). Der Lader
prueft das.

**2. Auf welcher Seite eine Kennziffer positiv zaehlt, wurde geraten.**

Die Abfrage leitete das Vorzeichen aus der Steuerart ab: `art = 'UST'` zaehlt
im Haben positiv, alles andere im Soll. Das trifft Umsatz- und Vorsteuer und
geht bei jedem steuerfreien AUSGANGSumsatz daneben — eine innergemeinschaftliche
Lieferung (Kz 41) steht im Haben und waere mit MINUS in der Voranmeldung
gelandet. Sichtbar wurde es nur deshalb nicht, weil bisher kein steuerfreier
Schluessel eine Kennziffer trug.

`ustva_richtung` sagt es, statt es abzuleiten: 'H' fuer Ausgangsumsaetze, 'S'
fuer die Eingangsseite. Die Spalte ist NULLABLE, und NULL bedeutet ausdruecklich
„wie bisher" — die Abfrage faellt dann auf die alte Ableitung zurueck. So
aendert diese Migration an keiner bestehenden Zeile etwas; die neuen Schluessel
bringen ihre Richtung mit.

Beide Spalten sind reine Stammdaten. Keine Datenbewegung, kein Trigger, keine
Rechteaenderung.

Revision ID: 0031
Revises: 0030
"""
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE steuerschluessel ADD COLUMN ustva_kz_vorsteuer TEXT")
    op.execute(
        "COMMENT ON COLUMN steuerschluessel.ustva_kz_vorsteuer IS "
        "'Kennziffer der Vorsteuer, die aus derselben Leistung entsteht: Kz 67 "
        "bei § 13b UStG, Kz 61 beim innergemeinschaftlichen Erwerb. Nur gesetzt, "
        "wenn vorsteuerabzug = true — § 19 Abs. 1 S. 4 UStG schliesst den Abzug "
        "aus, und eine gefuellte Kennziffer waere dann eine Erstattung ohne "
        "Anspruch.'"
    )

    op.execute("ALTER TABLE steuerschluessel ADD COLUMN ustva_richtung CHAR(1)")
    op.execute(
        "ALTER TABLE steuerschluessel ADD CONSTRAINT steuerschluessel_richtung_check "
        "CHECK (ustva_richtung IS NULL OR ustva_richtung IN ('S','H'))"
    )
    op.execute(
        "COMMENT ON COLUMN steuerschluessel.ustva_richtung IS "
        "'Auf welcher Buchungsseite die Bemessungsgrundlage positiv zaehlt: "
        "H = Ausgangsumsatz, S = Eingangsseite. NULL heisst -- wie bisher aus "
        "der Steuerart abgeleitet (UST im Haben, sonst im Soll). Ohne diese "
        "Angabe waere ein steuerfreier Ausgangsumsatz mit negativem Vorzeichen "
        "in der Voranmeldung gelandet.'"
    )

    # Die beiden vorhandenen Umsatzsteuerschluessel bekommen ihre Richtung
    # ausdruecklich, weil sie ab jetzt neben Schluesseln stehen, die sie auch
    # tragen. Eine Tabelle, in der die Haelfte der Zeilen eine Angabe fuehrt
    # und die andere sie ableitet, laedt zum Fehlschluss ein. Der Rueckfall
    # bleibt trotzdem, fuer Installationen mit eigenen Schluesseln.
    op.execute("UPDATE steuerschluessel SET ustva_richtung = 'H' WHERE art = 'UST'")
    op.execute("UPDATE steuerschluessel SET ustva_richtung = 'S' WHERE art = 'VST'")
    # Ein steuerfreier Umsatz ist ein AUSGANGSumsatz — er steht im Haben. Genau
    # hier ging die alte Ableitung daneben, und genau hier haengen die
    # Kennziffern 41 und 21.
    op.execute("UPDATE steuerschluessel SET ustva_richtung = 'H' WHERE art = 'STEUERFREI'")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE steuerschluessel DROP CONSTRAINT IF EXISTS "
        "steuerschluessel_richtung_check"
    )
    op.execute("ALTER TABLE steuerschluessel DROP COLUMN IF EXISTS ustva_richtung")
    op.execute("ALTER TABLE steuerschluessel DROP COLUMN IF EXISTS ustva_kz_vorsteuer")

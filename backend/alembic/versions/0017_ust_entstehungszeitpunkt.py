"""Die Datenbank sagt, was `ust_periode` und `leistungsdatum` wirklich tragen.

Diese Migration fasst keine Daten an. Sie setzt zwei Spaltenkommentare — und
das ist genau der Punkt.

DER ANLASS

`0001_kern_schema.py` beschreibt `ust_periode` im CREATE-TABLE-String so:

    -- Abgeleitet und eingefroren: bei SOLL aus leistungsdatum, bei IST aus
    -- dem Buchungsdatum der zugehoerigen Zahlungsbuchung.

Das war nie so. Geschrieben wurde immer `to_char(buchungsdatum, 'YYYY-MM')`,
und gelesen hat die Spalte niemand. Feldname, Index und ein fachlich
zutreffender Kommentar zusammen haben eine Entstehungslogik vorgetaeuscht, die
es nicht gab — genau das Muster, das dieses Projekt in `hash_prev` und
`konto.ust_relevant` schon zweimal gefunden hat. Die Erhebung vom 03.09.2026
hat es als Befund B-09 wieder aufgenommen.

Ab S6.3 ordnet die UStVA nach dem Steuerentstehungszeitpunkt zu. Gebildet wird
er ZUR LAUFZEIT in `ustva.py` (`_ENTSTEHUNG`), nicht beim Schreiben.

WARUM NICHT PERSISTIERT, obwohl `docs/EUR_MVP0.md:139` es verlangt

Weil der Entstehungszeitpunkt an der POSITION haengt, nicht am Kopf. Er ist bei
Umsatzsteuer ein anderer als bei Vorsteuer (§ 13 Abs. 1 Nr. 1a S. 1 UStG gegen
§ 15 Abs. 1 S. 1 Nr. 1 UStG, `docs/EUR_MVP0.md:135` und :138). `S6.5`
(:152) beschreibt einen Beleg, in dem Empfaengersteuer (Kz 84/85) und die
Vorsteuer dazu (Kz 67) zusammentreffen — zwei Positionen, zwei
Entstehungszeitpunkte, ein Kopffeld. Es ist dieselbe Begruendung, mit der
Befund ARCH-01 den Steuerschluessel an die Position verschoben hat.

Die Abweichung vom Sprint-Plan ist unter S6.3 in `docs/EUR_MVP0.md` vermerkt.

WARUM KEIN BACKFILL

`trg_buchung_unveraenderbar` (0001) steht seit `0013` auf `ENABLE ALWAYS` und
wehrt auch eine Migration ab; dazu `REVOKE UPDATE, DELETE`. Der Praezedenzfall
steht im eigenen Haus: `0009_bwa.py` hat `wirtschaftliche_zuordnung_wj_id` aus
genau diesem Grund nicht nachgetragen — eine gebuchte Zeile wird nicht
angefasst, auch nicht von einer Migration.

WARUM KEIN INDEX

Das neue Praedikat haengt ueber `s.art` an der verjointen Steuerschluessel-
Tabelle und ueber `:soll` an einem Laufzeitparameter; ein Ausdrucksindex auf
`buchung` allein kann es nicht bedienen. Ein Index, den die Abfrage nicht
benutzen kann, waere wieder Struktur ohne Wirkung. `ix_buchung_mandant_datum`
bedient den bisherigen Filter und bedient den neuen nicht mehr — bei den
Datenmengen eines EUeR-Freelancers ist das angenommen folgenlos; gemessen ist
es nicht. `ix_buchung_ust_periode` bedient schon heute keine Abfrage und bleibt
fuer den Fall stehen, dass `docs/EUR_MVP0.md:139` doch noch umgesetzt wird.

Der irrefuehrende `--`-Kommentar in `0001_kern_schema.py` bleibt, wo er ist:
Migrationen sind Historie und werden nicht umgeschrieben. Er wird hier benannt
und durch einen abfragbaren Kommentar an der Spalte selbst ueberstimmt.

Revision ID: 0017
Revises: 0016
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        COMMENT ON COLUMN buchung.ust_periode IS
        'Erfassungsmonat aus dem Buchungsdatum (YYYY-MM). ACHTUNG: NICHT der '
        'Steuerentstehungszeitpunkt, auch wenn der Kommentar in Migration 0001 '
        'das behauptet. Die Spalte wird von keiner Auswertung gelesen. Den '
        'Meldezeitraum der UStVA bildet ustva._ENTSTEHUNG zur Laufzeit, weil '
        'der Zeitpunkt an der Position haengt und nicht am Kopf: bei '
        'Umsatzsteuer das Leistungsdatum (§ 13 Abs. 1 Nr. 1a S. 1 UStG), bei '
        'Vorsteuer eine andere Regel (§ 15 Abs. 1 S. 1 Nr. 1 UStG, noch nicht '
        'umgesetzt).';
        """
    )
    op.execute(
        """
        COMMENT ON COLUMN buchung.leistungsdatum IS
        'Tag der Leistungsausfuehrung (§ 13 Abs. 1 Nr. 1a S. 1 UStG). Bestimmt '
        'seit Migration 0017 den Meldezeitraum der Umsatzsteuer bei '
        'Soll-Besteuerung. NULL bedeutet ab 0017: nicht erfasst; die UStVA '
        'faellt dann auf das Buchungsdatum zurueck und weist die Anzahl solcher '
        'Buchungen aus. An Zeilen aus der Zeit VOR 0017 sagt ein gesetzter Wert '
        'nicht, dass er erfasst wurde — der Buchungsdienst hat ein fehlendes '
        'Leistungsdatum damals beim Schreiben durch das Buchungsdatum ersetzt.';
        """
    )


def downgrade() -> None:
    # Es gibt keinen alten Spaltenkommentar wiederherzustellen: 0001 setzt fuer
    # buchung nur ein COMMENT ON TABLE. Die Beschreibung im CREATE-TABLE-String
    # ist ein SQL-Zeilenkommentar und war nie in der Datenbank abfragbar.
    op.execute("COMMENT ON COLUMN buchung.ust_periode IS NULL;")
    op.execute("COMMENT ON COLUMN buchung.leistungsdatum IS NULL;")

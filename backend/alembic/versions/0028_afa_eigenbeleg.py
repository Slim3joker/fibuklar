"""Der AfA-Lauf buchte Aufwand ohne Beleg.

DER BEFUND

S5.5.4 verlangt die Abschreibungsbuchung „mit generiertem Eigenbeleg".
`services/anlage.afa_buchen` uebergab stattdessen `beleg_id` des
**Anlageguts** — also die Eingangsrechnung des Anschaffungsjahres. Die belegt
die Anschaffung; sie belegt nicht, warum im dritten Jahr genau dieser Betrag
als Aufwand erscheint. Und bei einem ohne Beleg erfassten Anlagegut ist sie
schlicht `NULL`.

Gemessen statt vermutet: Zum Zeitpunkt dieser Migration lagen in der
Entwicklungsdatenbank 9 und in der Testdatenbank 1.507 `afa_lauf`-Zeilen —
und **bei allen** war `buchung.beleg_id IS NULL`. Der Rueckfall auf den
Anlagegut-Beleg hat also in keinem einzigen Fall gegriffen.

Eine Buchung ohne Zahlungsfluss und ohne Beleg ist ein GoBD-Mangel
(§ 146 AO). Der Dienst dafuer existiert seit S6.13 —
`belege.eigenbeleg_ablegen`, dessen eigener Docstring „und kuenftig den
AfA-Eigenbeleg (S5.5.4)" ankuendigte. Er hatte bis hier genau einen Aufrufer.

WARUM DIE SPALTE UND NICHT NUR `buchung.beleg_id`

`abschlussbuchung` fuehrt seit 0022 ein eigenes `eigenbeleg_id NOT NULL`,
obwohl die Buchung denselben Beleg schon traegt. Der Grund gilt hier
genauso: `buchung.beleg_id` kann auf jeden Beleg zeigen, auch auf einen
hochgeladenen. Die Spalte hier sagt zusaetzlich, dass es der **selbst
erzeugte** Beleg zu genau diesem Lauf ist. Ein Pruefer, der den Lauf
nachvollzieht, findet ihn damit ohne Umweg ueber die Buchung.

WARUM DIE PRUEFUNG `NOT VALID` IST UND NICHT `NOT NULL`

`NOT NULL` waere die ehrlichere Aussage fuer alles, was ab jetzt entsteht —
aber es scheiterte an den Altzeilen. Sie nachtraeglich zu belegen hiesse,
in einer Migration PDFs zu erzeugen und ins Archiv zu schreiben; das ist
nicht die Aufgabe einer Migration, und es waere auch inhaltlich falsch: Ein
heute erzeugter Beleg mit heutigem Zeitstempel belegt keine Buchung von
damals.

`CHECK (... IS NOT NULL) NOT VALID` trifft genau diese Lage. PostgreSQL
erzwingt die Bedingung fuer jede neue und jede geaenderte Zeile, prueft die
vorhandenen aber nicht nach. Der Bestand bleibt, wie er ist, und `\\d
afa_lauf` zeigt die Bedingung ausdruecklich als NOT VALID — niemand haelt
die Altzeilen faelschlich fuer belegt.

Wer den Bestand spaeter bereinigt hat (Storno und Neubuchung der betroffenen
Jahre), kann die Bedingung mit
`ALTER TABLE afa_lauf VALIDATE CONSTRAINT ck_afa_lauf_eigenbeleg` scharf
stellen. Das ist Absicht: Der Weg von „ab jetzt" zu „immer" steht offen und
ist eine Zeile.

WARUM KEIN CASCADE

`ON DELETE RESTRICT` wie ueberall bei Belegen: Der Beleg unterliegt der
Aufbewahrung (§ 147 Abs. 1 Nr. 4 AO). Er darf nicht verschwinden, weil
jemand einen AfA-Lauf aufraeumt — was ohnehin nicht geht, `afa_lauf` ist
unveraenderbar.
"""
from __future__ import annotations

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE afa_lauf ADD COLUMN eigenbeleg_id UUID"
        " REFERENCES beleg(id) ON DELETE RESTRICT"
    )
    op.execute(
        "ALTER TABLE afa_lauf ADD CONSTRAINT ck_afa_lauf_eigenbeleg"
        " CHECK (eigenbeleg_id IS NOT NULL) NOT VALID"
    )
    op.execute("CREATE INDEX ix_afa_lauf_eigenbeleg ON afa_lauf (eigenbeleg_id)")
    op.execute(
        "COMMENT ON COLUMN afa_lauf.eigenbeleg_id IS "
        "'Der selbst erzeugte Beleg zu dieser Abschreibung (S5.5.4, § 146 AO). "
        "Die Abschreibung hat keinen Zahlungsfluss; die Eingangsrechnung des "
        "Anschaffungsjahres belegt die Anschaffung, nicht den Aufwand dieses "
        "Jahres. NULL nur bei Laeufen aus der Zeit vor Migration 0028 — "
        "deshalb traegt ck_afa_lauf_eigenbeleg das Kennzeichen NOT VALID.'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_afa_lauf_eigenbeleg")
    op.execute("ALTER TABLE afa_lauf DROP CONSTRAINT ck_afa_lauf_eigenbeleg")
    op.execute("ALTER TABLE afa_lauf DROP COLUMN eigenbeleg_id")

"""Zerbrochene Kontobezeichnungen aus dem SKR03-Seed zusammenfuegen.

21 Konten trugen einen Namen mit einem abgetrennten Buchstaben — ein
mechanisches Artefakt der Extraktion aus der Quelle:

    4930  'Bürobedar f'                     ->  'Bürobedarf'
    0112  'Ho f- und Wegebefestigungen'     ->  'Hof- und Wegebefestigungen'
    2170  'Nicht abziehbare Vorsteue r'     ->  'Nicht abziehbare Vorsteuer'
    4240  'Gas, Strom, Wasse r'             ->  'Gas, Strom, Wasser'
    8906  '... Gegenstaenden f uer ...'     ->  '... Gegenstaenden fuer ...'
    8917  '... Unternehmer f uer ...'       ->  '... Unternehmer fuer ...'
    8932  '... einer s onstigen ...'        ->  '... einer sonstigen ...'
    8905  '... Gegenstaenden o hne ...'     ->  '... Gegenstaenden ohne ...'

Gefunden beim Sichtpruefen des Journals: „Bürobedar f" stand auf jedem
Bildschirm, auf dem eine Buerobedarfsbuchung vorkam.

WARUM DAS KEINE ERFINDUNG IST

Jede der sieben Ersetzungen fuegt einen einzelnen Buchstaben wieder an das Wort,
von dem er abgetrennt wurde. Das Ergebnis ist in jedem Fall das einzige
sinnvolle deutsche Wort; ein Einbuchstabenwort gibt es im Deutschen nicht. Das
ist das Rueckgaengigmachen eines Umbruchs, keine Setzung eines neuen Wertes —
die Projektregel „nichts erfinden" ist nicht beruehrt.

WAS AUSDRUECKLICH NICHT ANGEFASST WIRD

Zwei weitere Artefakte derselben Extraktion bleiben stehen, weil ihre Korrektur
eine Quelle braeuchte, die im Projekt nicht vorliegt:

  8924  'M 8925-8928 Verwendung von Gegenstaenden fuer ...'
  8929  'M 8930-8938 Unentgeltliche Erbringung ...'
        -> ein Bereichsmarker aus der Vorlage klebt am Anfang.

  8931  '... 7 % USt Erloeskonten Sonstige betriebliche Ertraege'
        -> eine Abschnittsueberschrift klebt am Ende.

Sie sind in docs/KORREKTUREN.md unter SEED-01 vermerkt und warten darauf, dass
Hakan sie in der Kanzlei gegen das DATEV-Original prueft. Sie zu raten waere
genau der Fehler, den dieses Projekt bekaempft.

WARUM EINE MIGRATION UND NICHT DER LADER

`lade_skr03.py` schreibt mit `ON CONFLICT (nummer) DO NOTHING`. Ein erneuter
Lauf laesst bestehende Zeilen also unangetastet — die Korrektur erreicht den
Bestand nur hierueber.

Ein UPDATE ist hier zulaessig: `konto` traegt keinen
Unveraenderbarkeits-Trigger (die tragen `buchung`, `buchungsposition`, `beleg`,
`audit_log` und `afa_lauf`). Kontobezeichnungen sind Stammdaten, keine
Aufzeichnung eines Geschaeftsvorfalls; die Buchungen selbst bleiben unberuehrt,
sie verweisen ueber `konto_nr` und nicht ueber den Namen.

Idempotent: Jedes UPDATE greift nur, wo das kaputte Muster noch steht.

Revision ID: 0019
Revises: 0018
"""
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

# Sieben Bruchstellen, namentlich aufgefuehrt statt per Regel — damit
# nachvollziehbar bleibt, was geaendert wurde und was nicht.
ERSETZUNGEN = [
    ("Ho f-", "Hof-"),
    ("Vorsteue r", "Vorsteuer"),
    ("Wasse r", "Wasser"),
    ("Bürobedar f", "Bürobedarf"),
    ("Gegenständen f ür", "Gegenständen für"),
    ("Unternehmer f ür", "Unternehmer für"),
    ("einer s onstigen", "einer sonstigen"),
    ("Gegenständen o hne", "Gegenständen ohne"),
]


def upgrade() -> None:
    for alt, neu in ERSETZUNGEN:
        op.execute(
            "UPDATE konto SET bezeichnung = replace(bezeichnung, "
            f"'{alt}', '{neu}') WHERE mandant_id IS NULL "
            f"AND bezeichnung LIKE '%{alt}%';"
        )


def downgrade() -> None:
    # Der Rueckweg stellt die kaputten Namen wieder her. Er existiert der
    # Vollstaendigkeit halber; einen Grund, ihn zu gehen, gibt es nicht.
    for alt, neu in ERSETZUNGEN:
        op.execute(
            "UPDATE konto SET bezeichnung = replace(bezeichnung, "
            f"'{neu}', '{alt}') WHERE mandant_id IS NULL "
            f"AND bezeichnung LIKE '%{neu}%';"
        )

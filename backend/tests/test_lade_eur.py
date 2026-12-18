"""Tests der Überschneidungsprüfung im EÜR-Lader.

Die Prüfung ist der Grund, warum ein Konto nicht versehentlich in zwei
Formularzeilen zählt. Mit der Besteuerungsart (S6.7) ist sie heikler geworden:
Zeile 12 und Zeile 15 tragen **absichtlich dieselben Erlöskonten**, nur in
verschiedenen Besteuerungswelten. Eine stumpfe Prüfung über alle Zuordnungen
würde die Korrektur für unladbar erklären; eine, die den Filter einfach
ignoriert, würde eine echte Dopplung innerhalb einer Welt durchlassen.

Geprüft wird deshalb je Welt — und dieser Test hält beide Richtungen fest.
"""
from __future__ import annotations

import pytest

from app.seed.lade_bwa import BEREICHE_ART
from app.seed.lade_eur import _lies_datei, _pruefe_luecken, _pruefe_ueberschneidung


def _map(zeile, von, bis, filter_=None, quelle="SALDO", richtung=None):
    return {
        "jahr": 2025,
        "zeile": zeile,
        "von_konto": von,
        "bis_konto": bis,
        "quelle": quelle,
        "richtung": richtung,
        "vorzeichen": 1,
        "besteuerungsart_filter": filter_,
    }


def test_gleiche_konten_in_verschiedenen_welten_sind_erlaubt():
    """Der Fall aus dem Formular: Erlöse gehen bei § 19 UStG in Zeile 12,
    sonst in Zeile 15. Nie beides zugleich."""
    _pruefe_ueberschneidung(
        [
            _map("12", "8000", "8099", "KLEINUNTERNEHMER"),
            _map("15", "8000", "8099", "REGELBESTEUERUNG"),
        ]
    )


def test_gleiche_konten_ohne_filter_werden_abgelehnt():
    """Die Gegenprobe. Ohne Filter würde derselbe Umsatz zweimal gezählt —
    der Gewinn wäre um den vollen Betrag zu hoch."""
    with pytest.raises(SystemExit, match="ueberschneiden"):
        _pruefe_ueberschneidung(
            [_map("12", "8000", "8099"), _map("15", "8000", "8099")]
        )


def test_eine_zuordnung_ohne_filter_kollidiert_mit_jeder_welt():
    """Ohne Filter heisst „gilt immer" — also auch in der Welt, in der die
    andere Zuordnung gilt. Das ist der Fall, den eine naive Gruppierung nach
    Filterwert übersehen würde: Die beiden Werte sind verschieden, und
    trotzdem treffen beide zu."""
    with pytest.raises(SystemExit, match="KLEINUNTERNEHMER"):
        _pruefe_ueberschneidung(
            [
                _map("12", "8000", "8099", "KLEINUNTERNEHMER"),
                _map("55", "8050", "8199"),
            ]
        )


def test_teilweise_ueberlappung_wird_erkannt():
    """Nicht nur identische Bereiche — auch ein überlappender Rand."""
    with pytest.raises(SystemExit, match="ueberschneiden"):
        _pruefe_ueberschneidung(
            [_map("15", "8000", "8099"), _map("16", "8090", "8199")]
        )


def test_verschiedene_richtungen_derselben_konten_sind_erlaubt():
    """Zahlung und Erstattung laufen über dasselbe Konto, nur in
    verschiedene Richtungen. Das ist keine Dopplung, sondern der Grund,
    warum es die Quelle ZAHLUNGSSTROM gibt."""
    _pruefe_ueberschneidung(
        [
            _map("18", "1780", "1789", quelle="ZAHLUNGSSTROM", richtung="H"),
            _map("58", "1780", "1789", quelle="ZAHLUNGSSTROM", richtung="S"),
        ]
    )


# Konten, deren Betrag den Gewinn NICHT mindern darf (§ 4 Abs. 5 EStG). Sie
# stehen hier namentlich und nicht als Suchmuster über die Kontobezeichnung:
# Die Einordnung ist eine fachliche, keine sprachliche. Der Beweis steht eine
# Liste weiter unten — „Nicht abziehbare Vorsteuer" heißt umsatzsteuerlich
# nicht abziehbar und ist einkommensteuerlich sehr wohl Betriebsausgabe.
NICHT_ABZIEHBAR = [
    # Bis zum Abgleich mit dem amtlichen Vordruck (25.09.2026) stand 4289 in
    # der Mietzeile und senkte den Gewinn. Die Anleitung zu Zeile 65 fuehrt den
    # nicht abziehbaren Teil des Arbeitszimmers in der Spalte „nicht abziehbar".
    ("4289", "Arbeitszimmer (nicht abziehbarer Anteil)"),
    ("4397", "Verspätungszuschläge und Zwangsgelder"),
    ("4635", "Geschenke nicht abzugsfähig ohne § 37b EStG"),
    ("4636", "Geschenke nicht abzugsfähig mit § 37b EStG"),
    ("4637", "Pauschale Steuer für Geschenke, nicht abzugsfähig"),
    ("4652", "Sonstige eingeschränkt abziehbare BA (nicht abziehbarer Anteil)"),
    ("4654", "Nicht abzugsfähige Bewirtungskosten"),
    ("4655", "Nicht abzugsfähige BA aus Werbe- und Repräsentationskosten"),
    ("4672", "Reisekosten Unternehmer (nicht abziehbarer Anteil)"),
    ("4679", "Fahrten Wohnung–Betriebsstätte (nicht abziehbarer Anteil)"),
]

# Die Gegenprobe. Ohne sie wäre der Test darüber mit einer leeren
# Zuordnungsdatei zu erfüllen — und „nichts ist zugeordnet" wäre grün.
BLEIBT_ZUGEORDNET = [
    ("4650", "Bewirtungskosten, der abziehbare Partner von 4654"),
    ("4653", "Aufmerksamkeiten"),
    ("4630", "Geschenke abzugsfähig, der Partner von 4635"),
    ("4300", "Nicht abziehbare VORSTEUER — Betriebsausgabe nach § 9b Abs. 1 EStG"),
    ("4306", "Nicht abziehbare Vorsteuer 19 % — dito"),
    ("4670", "Reisekosten Unternehmer, der Partner von 4672"),
    ("4678", "Fahrten Wohnung–Betriebsstätte (abziehbarer Anteil)"),
]


def _ausgelieferte_mappings():
    import csv
    from pathlib import Path

    pfad = Path(__file__).resolve().parents[1] / "app" / "seed" / "eur_2025.csv"
    for zeile in pfad.read_text(encoding="utf-8").splitlines():
        if not zeile.startswith("MAP;"):
            continue
        z = next(csv.reader([zeile], delimiter=";"))
        yield {
            "zeile": z[2],
            "von": z[3],
            "bis": z[4],
            "spalte": (z[9] if len(z) > 9 and z[9] else "ABZIEHBAR"),
        }


def _zeilen_fuer(konto: str, spalte: str = "ABZIEHBAR") -> list[str]:
    """In welchen Formularzeilen landet dieses Konto — in der angegebenen
    Spalte? Vorgabe ist die abziehbare, also die, die in die Summe geht."""
    return [
        m["zeile"]
        for m in _ausgelieferte_mappings()
        if m["spalte"] == spalte
        and len(m["von"]) == len(konto)
        and m["von"] <= konto <= m["bis"]
    ]


@pytest.mark.parametrize("konto,was", NICHT_ABZIEHBAR, ids=[k for k, _ in NICHT_ABZIEHBAR])
def test_nicht_abziehbare_konten_landen_in_keiner_zeile(konto, was):
    """Eine nicht abziehbare Betriebsausgabe mindert den Gewinn nicht — sie
    steht in keiner Zeile der Spalte, die in die Summe geht.

    (Seit Migration 0034 stehen einige von ihnen in der Spalte „nicht
    abziehbar" ihrer Zeile; das prueft der Test darunter. Hier zaehlt allein,
    dass keines in eine ABZIEHBARE Spalte gerutscht ist.)

    Bis zum 20.09.2026 taten diese neun Konten genau das. `services/abzug.py`
    teilte eine Bewirtung korrekt in 70 % (4650) und 30 % (4654) — und die
    EÜR sammelte über die Zuordnung `4650;4659` beide Teile in derselben
    Zeile wieder ein. Dasselbe bei Geschenken über `4600;4649`.

    Der Fehler war unsichtbar: Die Kontrollrechnung ging auf, das Formular sah
    vollständig aus, und der ausgewiesene Gewinn war zu niedrig. Aufgefallen
    ist es erst bei einer Erhebung, die Kontenbereiche gegen Kontenbedeutungen
    gehalten hat.

    Ohne Zuordnung verschwinden die Beträge nicht: `eur.ohne_zeile` führt sie
    mit Nummer, Bezeichnung und Betrag auf. Sichtbare Lücke statt stiller
    Falschzuordnung.
    """
    zeilen = _zeilen_fuer(konto)
    assert zeilen == [], (
        f"Konto {konto} ({was}) ist der Anlage-EÜR-Zeile {zeilen} zugeordnet. "
        "Eine nicht abziehbare Betriebsausgabe gehört in keine Zeile der "
        "Betriebsausgaben — sonst ist der ausgewiesene Gewinn zu niedrig."
    )


# Die Spalte „nicht abziehbar" (Migration 0034): nur die Konten, deren Zeile
# die Anleitung zum Vordruck 2025 eindeutig nennt.
IN_SPALTE_NICHT_ABZIEHBAR = [
    ("4654", "63", "Bewirtung, 30 % — Zeile 63"),
    ("4635", "62", "Geschenke über der Freigrenze — Zeile 62"),
    ("4636", "62", "dito, mit § 37b"),
    ("4637", "62", "Pauschale Steuer für Geschenke, nicht abzugsfähig"),
    ("4289", "65", "Arbeitszimmer — Anleitung zu Zeile 65"),
    ("4652", "67", "Sonstige eingeschränkt abziehbare BA (nicht abziehbarer Anteil)"),
]

# Bewusst NICHT in der Spalte: Die Anleitung nennt ihre Zeile nicht eindeutig.
NOCH_OHNE_ZEILE = ["4397", "4655", "4672", "4679"]


@pytest.mark.parametrize(
    "konto,zeile,was", IN_SPALTE_NICHT_ABZIEHBAR, ids=[k for k, _, _ in IN_SPALTE_NICHT_ABZIEHBAR]
)
def test_nicht_abziehbares_steht_in_der_amtlichen_spalte(konto, zeile, was):
    assert _zeilen_fuer(konto, "NICHT_ABZIEHBAR") == [zeile], was


@pytest.mark.parametrize("konto", NOCH_OHNE_ZEILE)
def test_unklare_nicht_abziehbare_bleiben_ohne_zeile(konto):
    """Geraten wird nicht: Wo die Anleitung die Zeile nicht eindeutig nennt,
    bleibt das Konto sichtbar im Block der nicht zugeordneten Konten."""
    assert _zeilen_fuer(konto, "NICHT_ABZIEHBAR") == []
    assert _zeilen_fuer(konto) == []


@pytest.mark.parametrize("konto,was", BLEIBT_ZUGEORDNET, ids=[k for k, _ in BLEIBT_ZUGEORDNET])
def test_abziehbare_konten_sind_weiterhin_zugeordnet(konto, was):
    """Gegenprobe zum Test darüber.

    Beim Aufschneiden der Kontenbereiche ist die naheliegende Gefahr, zu viel
    herauszuschneiden. Besonders bei 4300/4301/4306: Sie heißen „Nicht
    abziehbare Vorsteuer", und das ist eine UMSATZSTEUERLICHE Aussage.
    Einkommensteuerlich ist diese Vorsteuer Betriebsausgabe (§ 9b Abs. 1
    EStG). Wer die Liste oben aus der Kontobezeichnung erzeugen wollte, würde
    genau hier den nächsten stillen Fehler einbauen — nur mit umgekehrtem
    Vorzeichen.
    """
    assert _zeilen_fuer(konto) != [], (
        f"Konto {konto} ({was}) ist keiner Zeile mehr zugeordnet. Beim "
        "Aufschneiden der Bereiche wurde zu viel entfernt."
    )


def test_die_ausgelieferte_zuordnung_ist_ueberschneidungsfrei():
    """Was im Seed steht, muss die eigene Prüfung bestehen — in beiden Welten."""
    import csv
    from pathlib import Path

    pfad = Path(__file__).resolve().parents[1] / "app" / "seed" / "eur_2025.csv"
    mappings = []
    for zeile in pfad.read_text(encoding="utf-8").splitlines():
        if not zeile.startswith("MAP;"):
            continue
        z = next(csv.reader([zeile], delimiter=";"))
        mappings.append(
            {
                "jahr": int(z[1]),
                "zeile": z[2],
                "von_konto": z[3],
                "bis_konto": z[4],
                "quelle": z[5] or "SALDO",
                "richtung": z[6] or None,
                "vorzeichen": int(z[7]) if len(z) > 7 and z[7] else 1,
                "besteuerungsart_filter": (z[8] or None) if len(z) > 8 else None,
            }
        )
    assert mappings, "Die Zuordnungsdatei enthält keine MAP-Zeilen"
    assert any(m["besteuerungsart_filter"] == "KLEINUNTERNEHMER" for m in mappings), (
        "Zeile 12 braucht eine Zuordnung — sonst landen die Erlöse einer "
        "Kleinunternehmerin wieder in Zeile 15"
    )
    _pruefe_ueberschneidung(mappings)


# ---------------------------------------------------------------------------
# Lueckenpruefung: kein Konto faellt beim Aufschneiden eines Bereichs still
# heraus. Der Ueberschneidungscheck oben verhindert das Doppeltzaehlen; dieser
# hier das Gegenstueck.
# ---------------------------------------------------------------------------


def _luecke(von, bis):
    return {"von_konto": von, "bis_konto": bis, "grund": "Test"}


def _bereich(von, bis):
    return {"von_konto": von, "bis_konto": bis}


def test_lueckenloser_bereich_meldet_fehlendes_konto():
    """Der Kern: ein Erfolgskonto im zugesicherten Bereich, das weder gemappt
    noch als Luecke deklariert ist, bricht den Lader ab und wird beim Namen
    genannt."""
    with pytest.raises(SystemExit, match="4290"):
        _pruefe_luecken(
            erfolgskonten=["4280", "4290"],
            mappings=[_map("46", "4280", "4280")],  # 4290 fehlt
            luecken=[],
            lueckenlos=[_bereich("4200", "4299")],
        )


def test_bewusste_luecke_im_lueckenlosen_bereich_ist_erlaubt():
    """Eine ausdrücklich deklarierte Luecke ist kein Fehler — genau dafür gibt
    es sie. 4290 zählt nicht, aber es ist gewollt und dokumentiert."""
    _pruefe_luecken(
        erfolgskonten=["4280", "4290"],
        mappings=[_map("46", "4280", "4280")],
        luecken=[_luecke("4290", "4290")],
        lueckenlos=[_bereich("4200", "4299")],
    )


def test_konto_ausserhalb_lueckenloser_bereiche_wird_ignoriert():
    """Ohne LUECKENLOS keine harte Prüfung. Klasse 2 und die noch nicht
    gebauten Teile des Formulars sollen nicht den Lader stoppen — sie
    erscheinen weiter im Block der nicht zugeordneten Konten."""
    _pruefe_luecken(
        erfolgskonten=["2000", "8600"],  # unzugeordnet, aber ausserhalb
        mappings=[],
        luecken=[],
        lueckenlos=[_bereich("4000", "4999")],
    )


def test_luecke_und_zuordnung_zugleich_ist_widerspruch():
    """Ein Konto kann nicht zugleich zählen und bewusst ausgelassen sein. Wer
    beides deklariert, hat sich vertan — und soll es erfahren, nicht raten."""
    with pytest.raises(SystemExit, match="4650"):
        _pruefe_luecken(
            erfolgskonten=["4650"],
            mappings=[_map("54", "4650", "4650")],
            luecken=[_luecke("4650", "4650")],
            lueckenlos=[_bereich("4000", "4999")],
        )


def _erfolgskonten_wie_db() -> list[str]:
    """Reproduziert die Erfolgskonten so, wie sie beim Lauf des Laders in der
    Datenbank stehen: SKR03-Grundbestand plus die Kontenart-Korrektur, die
    `lade_bwa` VOR `lade_eur` anwendet (Reihenfolge im Deploy-Skript). Ohne
    diese Korrektur wären die Klassen 2 und 3 noch NEUTRAL und fielen aus der
    Prüfung — der Test liefe an der Wirklichkeit vorbei."""
    import csv
    from pathlib import Path

    pfad = Path(__file__).resolve().parents[1] / "app" / "seed" / "skr03_konten.csv"
    art: dict[str, str] = {}
    with pfad.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            art[row["nummer"]] = row["art"]
    for von, bis, neu in BEREICHE_ART:
        for nr in list(art):
            if len(nr) == len(von) and von <= nr <= bis:
                art[nr] = neu
    return sorted(nr for nr, a in art.items() if a in ("ERTRAG", "AUFWAND"))


def _seed_pfad():
    from pathlib import Path

    return Path(__file__).resolve().parents[1] / "app" / "seed" / "eur_2025.csv"


def test_die_ausgelieferte_zuordnung_ist_lueckenlos():
    """Der ausgelieferte Seed muss die eigene Lueckenpruefung bestehen: jedes
    Erfolgskonto der Betriebsausgaben (4000-4999) ist entweder einer Zeile
    zugeordnet oder als bewusste Luecke deklariert. Bricht dieser Test, ist
    beim Pflegen der Zuordnung ein Konto durchgefallen."""
    _, mappings, luecken, lueckenlos = _lies_datei(_seed_pfad())
    assert lueckenlos, "Der Seed sichert keinen Bereich als lueckenlos zu"
    assert luecken, "Der Seed deklariert keine bewussten Luecken"
    _pruefe_luecken(_erfolgskonten_wie_db(), mappings, luecken, lueckenlos)


def test_verschobene_carve_grenze_faellt_auf():
    """Der Fall, den STAND.md wörtlich benennt: „dass 4200-4299 nach dem
    4287/4288-Schnitt lückenlos bleibt, ist von Hand hergestellt und nicht
    maschinell abgesichert." Wird das 4287-Mapping entfernt (die Grenze
    verschiebt sich), fällt 4287 in keine Zeile — und der Lader muss es
    melden, nicht stillschweigend hinnehmen."""
    _, mappings, luecken, lueckenlos = _lies_datei(_seed_pfad())
    ohne_4287 = [
        m for m in mappings if not (m["von_konto"] == "4287" and m["bis_konto"] == "4287")
    ]
    assert len(ohne_4287) == len(mappings) - 1, "4287-Mapping im Seed nicht gefunden"
    with pytest.raises(SystemExit, match="4287"):
        _pruefe_luecken(_erfolgskonten_wie_db(), ohne_4287, luecken, lueckenlos)


# ---------------------------------------------------------------------------
# Abgleich mit dem amtlichen Vordruck 2025 (BMF-Schreiben vom 29.08.2025)
#
# Bis zum 25.09.2026 stammten die Zeilennummern aus der Projektspezifikation
# und waren im Ausgabenteil fast durchweg falsch. Die Tests halten den
# Abgleich fest: an Ankern, die der Vordruck selbst nennt, und an jeder
# Umhaengung, die dabei vorgenommen wurde — einzeln, mit Begruendung.
# ---------------------------------------------------------------------------

# Nummer → Wort, das in der amtlichen Bezeichnung vorkommen muss. Jede Nummer
# ist im Vordruck oder in der Anleitung ausdruecklich belegt.
AMTLICHE_ANKER = [
    ("12", "Kleinunternehmer"),
    ("15", "Umsatzsteuerpflichtige Betriebseinnahmen"),
    ("17", "Vereinnahmte Umsatzsteuer"),
    ("20", "Private Kfz-Nutzung"),
    ("21", "Sonstige Sach-, Nutzungs- und Leistungsentnahmen"),
    ("23", "Summe Betriebseinnahmen"),  # „Übertrag aus Zeile 23"
    ("27", "Waren"),  # „Summe Zeilen 24 bis 27"
    ("29", "Bezogene Fremdleistungen"),
    ("30", "eigenes Personal"),
    ("32", "immaterielle"),
    ("33", "bewegliche Wirtschaftsgüter"),  # „AfA (enthalten in Zeile 33)"
    ("36", "geringwertige Wirtschaftsgüter"),  # „In Zeile 36 sind … GWG"
    ("37", "Sammelposten"),  # „In Zeile 37 ist die Auflösung eines Sammelpostens"
    ("38", "Restbuchwerte"),  # Anleitung zu Zeile 38
    ("43", "Telekommunikation"),
    ("51", "Arbeitsmittel"),
    ("57", "Vorsteuerbeträge"),
    ("58", "An das Finanzamt gezahlte"),
    ("62", "Geschenke"),
    ("63", "Bewirtungsaufwendungen"),
    ("64", "Verpflegungsmehraufwendungen"),  # „in Zeile 64 zu erfassen"
    ("65", "Arbeitszimmer"),
    ("66", "Tagespauschale"),
    ("75", "Summe Betriebsausgaben"),  # „Übertrag aus Zeile 75"
    ("90", "Übertrag"),  # „Summe/Differenz Zeilen 76 bis 89"
]


def _zeilen_im_seed() -> dict[str, dict]:
    zeilen, _, _, _ = _lies_datei(_seed_pfad())
    return {z["zeile"]: z for z in zeilen}


@pytest.mark.parametrize("nummer,wort", AMTLICHE_ANKER, ids=[n for n, _ in AMTLICHE_ANKER])
def test_zeile_entspricht_dem_amtlichen_vordruck(nummer, wort):
    z = _zeilen_im_seed().get(nummer)
    assert z is not None, f"Zeile {nummer} fehlt"
    assert wort in z["bezeichnung"], f"Zeile {nummer} heißt „{z['bezeichnung']}“"


def test_jede_zeile_ist_gegen_den_vordruck_geprueft():
    """Wer eine Zeile neu anlegt, muss sie gegen den Vordruck pruefen — oder
    sie steht ohne `ja` da und die Auswertung warnt wieder. Beides ist
    erlaubt; still geprueft aussehen ist es nicht."""
    for nummer, z in _zeilen_im_seed().items():
        assert z["verifiziert"] is True, f"Zeile {nummer} ohne Prüfvermerk"
        assert "BMF v. 29.08.2025" in z["fundstelle"], f"Zeile {nummer}: Fundstelle"


def test_die_alten_falschen_nummern_sind_weg():
    """Die Nummern aus der Spezifikation, die es im Vordruck 2025 so nicht gibt
    oder die dort etwas anderes bedeuten: 26 (Waren), 28 (Personal), 91
    (dort: Ergebnisanteile aus Beteiligungen), 92 (dort: korrigierter Gewinn)."""
    zeilen = _zeilen_im_seed()
    for alt in ("26", "28", "91", "92"):
        assert alt not in zeilen, f"Zeile {alt} ist eine Nummer aus der Spezifikation"


# Konto → Zeile, nur die Umhaengungen des Abgleichs. Begruendet entweder durch
# woertliche Uebereinstimmung der SKR03-Bezeichnung mit der amtlichen Zeile
# oder durch einen ausdruecklichen Satz der Anleitung.
UMHAENGUNGEN = [
    ("4910", "51", "Porto — Vordruck: „Arbeitsmittel (z. B. Bürobedarf, Porto, …)“"),
    ("4930", "51", "Bürobedarf — dito"),
    ("4940", "51", "Fachliteratur — dito"),
    ("4920", "43", "Telefon"),
    ("4945", "45", "Fortbildungskosten"),
    ("4950", "46", "Rechts- und Beratungskosten"),
    ("4955", "46", "Buchführungskosten"),
    ("4909", "29", "Fremdleistungen — Zeile 29 hatte vorher keine Zuordnung"),
    ("3100", "29", "Fremdleistungen"),
    ("4660", "30", "Reisekosten Arbeitnehmer — Anleitung zu Zeile 44"),
    ("4822", "32", "AfA immaterielle — hierhin bucht der AfA-Lauf Software"),
    ("4831", "31", "AfA Gebäude"),
    ("4833", "65", "AfA Arbeitszimmer — Anleitung zu Zeile 65"),
    ("4855", "36", "GWG"),
    ("4862", "37", "Sammelposten"),
    ("2310", "38", "Anlagenabgänge Sachanlagen (Restbuchwert)"),
    ("4630", "62", "Geschenke abzugsfähig — Anleitung: auch bei vollem Abzug"),
    ("4650", "63", "Bewirtungskosten"),
    ("4674", "64", "Verpflegungsmehraufwand Unternehmer"),
    ("4681", "64", "Verpflegung doppelte Haushaltsführung — Anleitung zu Zeile 40"),
    ("4651", "67", "Sonstige eingeschränkt abziehbare BA (abziehbarer Anteil)"),
    ("4212", "40", "Miete doppelte Haushaltsführung"),
    ("4570", "68", "Mietleasing Kfz"),
    ("4510", "69", "Kfz-Steuer"),
    ("4520", "69", "Fahrzeug-Versicherungen"),
    ("4560", "69", "Mautgebühren"),
    ("4530", "70", "Laufende Fahrzeug-Betriebskosten"),
    ("4590", "71", "Kosten für zum Privatvermögen gehörende Fahrzeuge"),
    ("4600", "54", "Werbekosten"),
    ("4969", "52", "Abfallbeseitigung"),
    ("4806", "50", "Wartungskosten für Hard- und Software"),
    ("4360", "49", "Versicherungen"),
    ("4960", "47", "Mieten für Einrichtungen (bewegliche Wirtschaftsgüter)"),
]


@pytest.mark.parametrize(
    "konto,zeile,grund", UMHAENGUNGEN, ids=[f"{k}-{z}" for k, z, _ in UMHAENGUNGEN]
)
def test_konto_steht_in_der_amtlichen_zeile(konto, zeile, grund):
    assert _zeilen_fuer(konto) == [zeile], (
        f"{konto} ({grund}) landet in {_zeilen_fuer(konto)}, erwartet Zeile {zeile}"
    )

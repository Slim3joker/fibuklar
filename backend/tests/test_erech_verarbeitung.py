"""Tests der E-Rechnungs-Verarbeitung: Ablage, Auslesen, Buchungsvorschlag."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from conftest import sqlalchemy_url

os.environ.setdefault("FELD_ENCRYPTION_KEY", "SmNGY0ZmSjJqRXFYbXJUdVBjZ2lWZ1ZzWUFqZmNXbHM=")
os.environ["DATABASE_URL"] = sqlalchemy_url()

from app.core import sicherheit as sec  # noqa: E402
from app.services import buchen as buch  # noqa: E402
from app.services import erech_verarbeitung as dienst  # noqa: E402

BEISPIELE = Path(__file__).parent / "beispiele"

benoetigt_minio = pytest.mark.skipif(
    not os.environ.get("MINIO_ENDPOINT"), reason="Belegarchiv nicht konfiguriert"
)


def _laden(name: str) -> bytes:
    pfad = BEISPIELE / name
    if not pfad.exists():
        pytest.skip(f"Beispieldatei {name} nicht vorhanden")
    return pfad.read_bytes()


@pytest.fixture()
def db():
    motor = create_engine(sqlalchemy_url(), future=True)
    Sitzung = sessionmaker(bind=motor, expire_on_commit=False, future=True)
    s = Sitzung()
    try:
        yield s
        s.commit()
    finally:
        s.rollback()
        s.close()
        motor.dispose()


@pytest.fixture()
def mandant(db):
    email = f"erech-{sec.secrets.token_hex(6)}@example.de"
    benutzer_id = db.execute(
        text("INSERT INTO benutzer (email, passwort_hash) VALUES (:e, 'x') RETURNING id"),
        {"e": email},
    ).scalar_one()
    mandant_id = buch.mandant_anlegen(db, benutzer_id, "E-Rechnungs-Test", None, 2026)
    db.commit()
    return benutzer_id, mandant_id


def _einzigartig(xml: bytes) -> bytes:
    """Macht die Beispieldatei je Testlauf eindeutig, damit die
    Dublettenerkennung über den Hash nicht zwischen Läufen greift."""
    marker = f"<!-- testlauf {sec.secrets.token_hex(8)} -->".encode()
    return xml.replace(b"?>", b"?>" + marker, 1)


# ---------------------------------------------------------------------------
# Der Kernablauf
# ---------------------------------------------------------------------------
@benoetigt_minio
def test_facturx_ergibt_vollstaendigen_vorschlag(db, mandant):
    """Der Kopf des Vorschlags.

    Bis zum 31.08.2026 stand hier das Gegenteil: Der Vorschlag nahm per max()
    den Steuersatz mit der größten Bemessung und warnte, der Rest sei
    gesondert zu erfassen. Das war als Zwischenstand gekennzeichnet und ist
    mit S2.4 abgelöst — die Aufteilung prüft der Test darunter.
    """
    _, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="rechnung.xml",
    )
    db.commit()

    assert v.ist_erechnung is True
    assert v.rechnungsnummer == "RE-20201121/508"
    assert v.verkaeufer == "Bei Spiel GmbH"
    assert v.betrag_brutto == "571.04"
    assert v.gegenkonto == "1200"
    assert v.gegenkonto_seite == "H"
    assert "Bei Spiel GmbH" in v.buchungstext
    assert not any("mehrere Steuersätze" in w for w in v.warnungen), (
        "Mehrere Steuersätze sind kein Mangel mehr, der gemeldet werden müsste — "
        "sie werden aufgeteilt"
    )


@benoetigt_minio
def test_original_liegt_als_beleg_im_archiv(db, mandant):
    """Das Original ist der Beleg — nicht die extrahierten Daten."""
    _, mandant_id = mandant
    inhalt = _einzigartig(_laden("kosit-cii.xml"))
    v = dienst.verarbeiten(
        db, mandant_id=mandant_id, inhalt=inhalt, dateiname="xr.xml"
    )
    db.commit()

    beleg = db.execute(
        text("SELECT typ, datei_hash FROM beleg WHERE id = :b"), {"b": v.beleg_id}
    ).first()
    assert beleg is not None
    assert beleg[0] == "XRECHNUNG"
    import hashlib

    assert beleg[1] == hashlib.sha256(inhalt).hexdigest()


@benoetigt_minio
def test_ustid_liegt_verschluesselt_in_der_db(db, mandant):
    """Die USt-IdNr des Verkäufers ist eine Steuerkennung und wird wie alle
    verschlüsselt abgelegt (SECURITY.md §1)."""
    _, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="r.xml",
    )
    db.commit()

    roh = db.execute(
        text("SELECT verkaeufer_ustid_enc FROM erech_rechnung WHERE id = :id"),
        {"id": v.erech_id},
    ).scalar()
    assert roh is not None
    assert b"DE136695976" not in bytes(roh), "USt-IdNr steht im Klartext"
    assert sec.feld_entschluesseln(roh) == "DE136695976"


@benoetigt_minio
def test_dieselbe_rechnung_zweimal_wird_abgewiesen(db, mandant):
    _, mandant_id = mandant
    inhalt = _einzigartig(_laden("kosit-ubl.xml"))
    dienst.verarbeiten(db, mandant_id=mandant_id, inhalt=inhalt, dateiname="a.xml")
    db.commit()
    with pytest.raises(buch.BuchungsFehler, match="bereits eingelesen"):
        dienst.verarbeiten(db, mandant_id=mandant_id, inhalt=inhalt, dateiname="b.xml")


@benoetigt_minio
def test_steuersaetze_und_positionen_werden_gespeichert(db, mandant):
    _, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="r.xml",
    )
    db.commit()

    saetze = db.execute(
        text("SELECT count(*) FROM erech_steuersatz WHERE rechnung_id = :r"),
        {"r": v.erech_id},
    ).scalar()
    positionen = db.execute(
        text("SELECT count(*) FROM erech_position WHERE rechnung_id = :r"),
        {"r": v.erech_id},
    ).scalar()
    assert saetze == 2
    assert positionen == 3


@benoetigt_minio
def test_offene_rechnungen_und_gebucht_vermerken(db, mandant):
    from datetime import date
    from decimal import Decimal

    benutzer_id, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="r.xml",
    )
    db.commit()

    offene = dienst.offene_rechnungen(db, mandant_id)
    assert any(o["id"] == str(v.erech_id) for o in offene)

    buchung_id = buch.buchen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        soll_konto="4980",
        haben_konto="1200",
        brutto=Decimal("571.04"),
        steuerschluessel="9",
        datum=date(2026, 3, 15),
        buchungstext="Bei Spiel GmbH RE-20201121/508",
        beleg_id=v.beleg_id,
    ).buchung_id
    dienst.als_gebucht_vermerken(
        db, mandant_id=mandant_id, erech_id=v.erech_id, buchung_id=buchung_id
    )
    db.commit()

    offene_danach = dienst.offene_rechnungen(db, mandant_id)
    assert not any(o["id"] == str(v.erech_id) for o in offene_danach)


@benoetigt_minio
def test_altes_rechnungsdatum_wird_nicht_als_buchungsdatum_vorgeschlagen(db, mandant):
    """Der Fund aus dem Ende-zu-Ende-Test: Die Beispielrechnung datiert von
    2020, der Mandant hat nur ein Wirtschaftsjahr 2026. Der Vorschlag darf das
    Rechnungsdatum dann nicht als Buchungsdatum übernehmen — die Buchung würde
    scheitern, und fachlich zählt bei der EÜR ohnehin der Zahlungszeitpunkt."""
    from datetime import date

    _, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="alt.xml",
    )
    db.commit()

    assert v.rechnungsdatum == "2020-11-21", "Das Rechnungsdatum bleibt erhalten"
    assert v.buchungsdatum == date.today().isoformat(), (
        "Als Buchungsdatum muss heute vorgeschlagen werden"
    )
    assert any("kein Wirtschaftsjahr angelegt" in w for w in v.warnungen)
    assert any("§ 11 EStG" in w for w in v.warnungen)


# ---------------------------------------------------------------------------
# Steuerschlüssel-Vorbelegung: kein lesbarer Satz ist nicht dasselbe wie null
#
# Geprüft wird direkt an `_schluessel_finden`, obwohl die Funktion modulprivat
# ist. Zwei Gründe: Erstens sitzt genau dort die Unterscheidung, um die es
# geht — ein Test über `verarbeiten` würde sie nur mittelbar treffen.
# Zweitens gibt es unter tests/beispiele keine Rechnung ohne Steueraufteilung;
# der Fall liesse sich nur mit einer eigens gebauten MINIMUM-Datei erzeugen,
# und der Test würde dann bei jedem Parser-Umbau aus dem falschen Grund rot.
# Die Funktion nimmt die db-Session ohnehin als ersten Parameter, der Aufruf
# ist also nicht künstlicher als der Rest der Datei.
# ---------------------------------------------------------------------------
def _normal(text_: str) -> str:
    """Umlaute und Groß-/Kleinschreibung raus. Die Tests unten prüfen die
    AUSSAGE der Warnung, nicht ihre Schreibweise — eine korrigierte Umlaut-
    Schreibweise darf sie nicht rot machen."""
    for alt, neu in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text_ = text_.replace(alt, neu)
    return text_.lower()


def test_ohne_lesbaren_steuersatz_kommt_kein_schluessel_sondern_eine_warnung(db):
    """Ein fehlender Steuersatz wurde stillschweigend zu Schlüssel "0" gemacht.

    `_schluessel_finden` gab bei `satz is None` den Schlüssel "0" ("Ohne
    Umsatzsteuer") zurück — kommentarlos, ohne Warnung. Eine Rechnung MIT
    Umsatzsteuer, deren Steueraufteilung nicht auslesbar ist (die Profile
    MINIMUM und BASIC WL führen überhaupt keine, und ein fehlerhaft erzeugtes
    Dokument liefert hier ebenfalls None), stand damit als steuerfrei im
    Vorschlag: Vorsteuerabzug verloren, Voranmeldung zu niedrig. Das Tückische
    war nicht der falsche Wert, sondern dass nichts fehlte — der Vorschlag sah
    vollständig aus, und der Nutzer hatte keinen Anlass hinzusehen.
    """
    from datetime import date

    # Kategorie S heisst ausdrücklich Regelsatz: Diese Rechnung HAT
    # Umsatzsteuer, nur der Satz ist nicht lesbar. Der gefährlichste Fall.
    schluessel, bezeichnung, warnung = dienst._schluessel_finden(
        db, "S", None, date(2026, 3, 15)
    )
    assert schluessel is None, "Ein geratener Schlüssel ist schlimmer als gar keiner"
    assert bezeichnung is None
    assert warnung, "Ohne Warnung bemerkt niemand die Lücke"
    w = _normal(warnung)
    assert "selbst waehlen" in w, "Die Warnung muss zum Selbstwählen auffordern"
    assert "keine umsatzsteuer" in w, (
        "Die Warnung muss klarstellen, dass ein fehlender Satz nicht steuerfrei heisst"
    )
    assert "regelsatz" in w, "Die gelesene Steuerkategorie gehört in die Warnung"

    # Auch ganz ohne Kategorieangabe darf nichts vorbelegt werden.
    schluessel, bezeichnung, warnung = dienst._schluessel_finden(
        db, None, None, date(2026, 3, 15)
    )
    assert schluessel is None
    assert bezeichnung is None
    assert "selbst waehlen" in _normal(warnung or "")


def test_ausdruecklicher_nullsatz_liefert_weiterhin_schluessel_null(db):
    """Die Reparatur oben darf den ausgewiesenen Nullsatz nicht mitreissen.

    Die naheliegende Übervorsicht wäre, auch bei `satz == 0` keinen Schlüssel
    mehr vorzubelegen und zu warnen. Das wäre falsch: Ein ausdrücklich mit
    0 % ausgewiesener Umsatz ist eine Angabe des Rechnungsstellers, kein Loch
    in den Daten. Würde er wie ein fehlender Satz behandelt, bekäme der Nutzer
    bei jeder steuerfreien Rechnung eine Warnung, die nichts bedeutet — und
    gewöhnt sich damit an, Warnungen wegzuklicken. Dann wirkt auch die
    Warnung aus dem Test darüber nicht mehr.
    """
    from datetime import date
    from decimal import Decimal

    schluessel, bezeichnung, warnung = dienst._schluessel_finden(
        db, "Z", Decimal("0.00"), date(2026, 3, 15)
    )
    assert schluessel == "0"
    assert bezeichnung == "Ohne Umsatzsteuer"
    assert warnung is None, "Ein ausgewiesener Nullsatz ist Information, kein Mangel"


def test_neunzehn_prozent_bleibt_beim_vorsteuerschluessel(db):
    """Der Normalfall muss die Unterscheidung unbeschadet überstehen.

    Die None-Prüfung sitzt unmittelbar vor der Suche in den Stammdaten. Ein zu
    weit gefasster Wächter — `if not satz` statt `if satz is None`, oder ein
    vorgezogenes `return None, None, ...` — würde die Suche gar nicht mehr
    erreichen. Dann käme für jede gewöhnliche 19-%-Eingangsrechnung kein
    Vorschlag mehr, der Nutzer müsste den Schlüssel jedes Mal von Hand wählen,
    und die Vorbelegung wäre praktisch tot, ohne dass irgendetwas rot wird.

    Festgehalten wird ausserdem die Seite: Auf der Eingangsseite gehört der
    Vorsteuerschlüssel 9 hin, nicht der Umsatzsteuerschlüssel 3 — beide führen
    19 %, und genau solch eine Verwechslung hat der Spec-Review schon einmal
    in der Steuerschlüssel-Tabelle gefunden.
    """
    from datetime import date
    from decimal import Decimal

    schluessel, bezeichnung, warnung = dienst._schluessel_finden(
        db, "S", Decimal("19.00"), date(2026, 3, 15)
    )
    assert schluessel == "9", "19 % Vorsteuer ist Schlüssel 9 (verifizierte Stammdaten)"
    assert bezeichnung and "Vorsteuer" in bezeichnung, (
        "Eingangsseite: abziehbare Vorsteuer, nicht der Umsatzsteuerschlüssel"
    )
    assert warnung is None, "Der Normalfall braucht keine Warnung"


# ---------------------------------------------------------------------------
# S2.4 — je Steuersatz eine eigene Position
#
# Der Fall, für den die n-Positionen-Buchung aus S1.2 gebaut wurde: eine
# Rechnung mit 19 % und 7 % ist EIN Geschäftsvorfall. Vorher brauchte sie zwei
# Buchungen, weil der Vorschlag nur einen Steuersatz tragen konnte.
# ---------------------------------------------------------------------------
@benoetigt_minio
def test_zwei_steuersaetze_ergeben_zwei_zeilen(db, mandant):
    """Beide Blöcke der Rechnung stehen als eigene Zeile im Vorschlag.

    Die Beispielrechnung führt 160,00 € zu 7 % und 336,00 € zu 19 %. Jede
    Zeile trägt ihren Bruttobetrag, damit sie so gebucht werden kann, wie sie
    dasteht — und daneben Bemessung und Steuer, damit der Nutzer den Block auf
    der Rechnung wiederfindet, ohne nachzurechnen.
    """
    _, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="rechnung.xml",
    )
    db.commit()

    assert len(v.zeilen) == 2
    nach_satz = {z.satz: z for z in v.zeilen}
    assert set(nach_satz) == {"7.00", "19.00"}

    sieben = nach_satz["7.00"]
    assert (sieben.bemessung, sieben.steuerbetrag, sieben.betrag) == (
        "160.00", "11.20", "171.20"
    )
    assert sieben.steuerschluessel == "8", "7 % gehört auf den 7-%-Vorsteuerschlüssel"
    assert sieben.soll_haben == "S"

    neunzehn = nach_satz["19.00"]
    assert (neunzehn.bemessung, neunzehn.steuerbetrag, neunzehn.betrag) == (
        "336.00", "63.84", "399.84"
    )
    assert neunzehn.steuerschluessel == "9"

    # Das Gegenkonto trägt die Summe der Zeilen — und die muss hier dem
    # ausgewiesenen Rechnungsbetrag entsprechen.
    assert v.gegenkonto_betrag == "571.04" == v.betrag_brutto


@benoetigt_minio
def test_vorschlag_laesst_sich_unveraendert_buchen(db, mandant):
    """Der eigentliche Beweis: Der Vorschlag ist buchbar, nicht nur anschaulich.

    Der Nutzer ergänzt je Zeile das Aufwandskonto — mehr nicht. Was dabei
    herauskommt, muss aufgehen, und die aus dem Brutto zurückgerechneten
    Nettobeträge müssen wieder die Bemessungsgrundlagen der Rechnung ergeben.
    Täten sie das nicht, stünde in der Buchhaltung ein anderer Betrag als auf
    dem Beleg — und der Beleg ist das, was der Prüfer sieht.
    """
    from decimal import Decimal

    benutzer_id, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="rechnung.xml",
    )
    db.commit()

    # 7 % auf Fachliteratur, 19 % auf Bürobedarf — die Zuordnung ist die
    # Entscheidung des Menschen, genau deshalb steht sie nicht im Vorschlag.
    konten = {"7.00": "4940", "19.00": "4930"}
    zeilen = [
        buch.ZeileEingabe(
            konten[z.satz], z.soll_haben, Decimal(z.betrag), z.steuerschluessel
        )
        for z in v.zeilen
    ]
    zeilen.append(
        buch.ZeileEingabe(
            v.gegenkonto,
            v.gegenkonto_seite,
            Decimal(v.gegenkonto_betrag),
            None,
        )
    )

    ergebnis = buch.buchen_zeilen(
        db,
        mandant_id=mandant_id,
        benutzer_id=benutzer_id,
        zeilen=zeilen,
        datum=__import__("datetime").date(2026, 3, 15),
        buchungstext=v.buchungstext,
        beleg_id=v.beleg_id,
    )
    db.commit()

    positionen = db.execute(
        text(
            "SELECT konto_nr, soll_haben, betrag FROM buchungsposition"
            " WHERE buchung_id = :b ORDER BY position_nr"
        ),
        {"b": ergebnis.buchung_id},
    ).all()

    assert [(z[0], z[1], z[2]) for z in positionen] == [
        ("4940", "S", Decimal("160.00")),
        ("1571", "S", Decimal("11.20")),
        ("4930", "S", Decimal("336.00")),
        ("1576", "S", Decimal("63.84")),
        ("1200", "H", Decimal("571.04")),
    ], "Die Nettobeträge müssen die Bemessungsgrundlagen der Rechnung sein"

    soll = sum(z[2] for z in positionen if z[1] == "S")
    haben = sum(z[2] for z in positionen if z[1] == "H")
    assert soll == haben == Decimal("571.04")


@benoetigt_minio
def test_gutschrift_dreht_die_buchungsrichtung(db, mandant):
    """Eine Gutschrift mindert den Aufwand, sie erhöht ihn nicht.

    Der Rechnungstyp steht als UNTDID-Code im Dokument, der Parser wertet ihn
    schon aus (381 = Gutschrift, Richtungsfaktor -1). Der Vorschlag wendet ihn
    jetzt an, statt nur zu warnen: Zeilen ins Haben, Gegenkonto ins Soll. Die
    Warnung bleibt trotzdem stehen — eine gedrehte Buchung gehört angesehen.
    """
    _, mandant_id = mandant
    gutschrift = _einzigartig(_laden("mustang-facturx.xml")).replace(
        b"<ram:TypeCode>380</ram:TypeCode>", b"<ram:TypeCode>381</ram:TypeCode>", 1
    )
    v = dienst.verarbeiten(
        db, mandant_id=mandant_id, inhalt=gutschrift, dateiname="gutschrift.xml"
    )
    db.commit()

    assert v.zeilen, "Auch die Gutschrift bekommt Zeilen"
    assert all(z.soll_haben == "H" for z in v.zeilen)
    assert v.gegenkonto_seite == "S"
    assert any("Gutschrift" in w for w in v.warnungen)


@benoetigt_minio
def test_gleiche_warnung_erscheint_nur_einmal(db, mandant):
    """Zwei Blöcke derselben Kategorie erzeugten dieselbe Warnung zweimal.

    Doppelte Warnungen sind keine doppelte Information. Wer sie zweimal liest,
    liest sie beim nächsten Mal gar nicht mehr.
    """
    _, mandant_id = mandant
    v = dienst.verarbeiten(
        db,
        mandant_id=mandant_id,
        inhalt=_einzigartig(_laden("mustang-facturx.xml")),
        dateiname="rechnung.xml",
    )
    db.commit()
    assert len(v.warnungen) == len(set(v.warnungen))

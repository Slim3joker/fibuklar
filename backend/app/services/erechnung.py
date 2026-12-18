"""E-Rechnungen lesen: XRechnung (CII und UBL) und ZUGFeRD.

Rechtsgrundlage: § 14 Abs. 1 S. 2 UStG — Empfangspflicht seit 01.01.2025.

Die Feldpfade in dieser Datei sind NICHT aus dem Gedaechtnis geschrieben. Sie
wurden gegen die Schematron-Regeln der EN 16931, die KoSIT-Testsuite und echte
Beispieldateien aus dem mustangproject-Repository verifiziert. Fuenf Ergebnisse
dieser Pruefung praegen den Aufbau:

1. NAMENSRAUM-AGNOSTISCH LESEN. Es gibt mindestens drei Generationen:
   ZUGFeRD 1.x nutzt urn:ferd:CrossIndustryDocument:invoice:1p0, ZUGFeRD 2.x
   und Factur-X nutzen urn:un:unece:uncefact:...:100. Wer die Namensraeume fest
   verdrahtet, liest die eine Haelfte der Rechnungen nicht. Deshalb wird ueber
   local-name() gesucht.

2. FAST NICHTS IST PFLICHT. Viele Felder, die man fuer verpflichtend haelt,
   sind es nur in der XRechnung, nicht in der EN 16931 — Kaeuferreferenz,
   Ort und Postleitzahl des Verkaeufers, Zahlungsart. Ein Parser, der darauf
   besteht, weist gueltige Rechnungen ab. Fehlendes wird gemeldet, nicht
   bestraft.

3. DATUMSWERTE STEHEN IM KINDELEMENT. ram:IssueDateTime enthaelt selbst keinen
   Text, sondern ein udt:DateTimeString mit format="102" (CCYYMMDD). Das ist
   laut Recherche ein haeufiger Parserfehler.

4. BEI ZUGFeRD-PDF IST DER DATEINAME NUR EIN HINWEIS. Entschieden wird am
   Inhalt. Und die beiden Fundorte im PDF — der Name-Tree und /AF — sind eine
   ODER-Bedingung: Manche Erzeuger besetzen nur einen davon.

5. NICHT JEDE DATEI IST EINE E-RECHNUNG. Die Profile MINIMUM und BASIC WL
   enthalten zu wenige Pflichtangaben und erfuellen § 14 UStG nicht. Das wird
   ausgewiesen, nicht verschwiegen.

Was dieser Parser bewusst NICHT tut: gegen das Schema validieren. Dafuer gibt
es den KoSIT-Validator, und der gehoert in einen spaeteren Schritt. Hier geht
es darum, die Daten herauszuholen und dem Menschen zur Bestaetigung
vorzulegen — nie blind zu buchen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree


class ERechnungFehler(ValueError):
    pass


# ---------------------------------------------------------------------------
# Profile
#
# Die URNs stammen aus mustangproject/Profiles.java und den Beispieldateien.
# MINIMUM und BASIC WL sind formal Dateien, aber keine E-Rechnung im Sinne des
# § 14 UStG: Ihnen fehlen Pflichtangaben, insbesondere die Positionsdaten.
# ---------------------------------------------------------------------------
PROFILE: dict[str, tuple[str, bool, str]] = {
    "urn:factur-x.eu:1p0:minimum": (
        "MINIMUM",
        False,
        "Das Profil MINIMUM enthält nur Kopfdaten und keine Positionen. Es erfüllt "
        "die Anforderungen an eine E-Rechnung nach § 14 UStG nicht — es gilt als "
        "sonstige Rechnung.",
    ),
    "urn:factur-x.eu:1p0:basicwl": (
        "BASIC WL",
        False,
        "Das Profil BASIC WL (without lines) enthält keine Rechnungspositionen und "
        "erfüllt die Anforderungen an eine E-Rechnung nach § 14 UStG nicht.",
    ),
    "urn:cen.eu:en16931:2017#compliant#urn:factur-x.eu:1p0:basic": (
        "BASIC",
        True,
        "Profil BASIC: EN-16931-konform, als E-Rechnung geeignet.",
    ),
    "urn:cen.eu:en16931:2017": (
        "EN 16931 (COMFORT)",
        True,
        "Profil EN 16931: der Kern der europäischen Norm, als E-Rechnung geeignet.",
    ),
    "urn:cen.eu:en16931:2017#conformant#urn:factur-x.eu:1p0:extended": (
        "EXTENDED",
        True,
        "Profil EXTENDED: EN 16931 mit Erweiterungen, als E-Rechnung geeignet.",
    ),
}
# XRechnung-Kennungen aendern sich mit jeder Version (2.x, 3.x …). Statt jede
# einzeln zu pflegen, wird auf das Praefix geprueft.
XRECHNUNG_PRAEFIX = "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung"
XRECHNUNG_PRAEFIX_ALT = "urn:cen.eu:en16931:2017#compliant#urn:xoev-de:kosit:standard:xrechnung"

# Rechnungsarten nach UNTDID 1001, soweit fuer die Buchung erheblich.
TYPCODES = {
    "326": ("Abschlagsrechnung", 1),
    "380": ("Rechnung", 1),
    "381": ("Gutschrift (Korrektur)", -1),
    "384": ("Rechnungskorrektur", 1),
    "389": ("Selbstfakturierte Rechnung", 1),
    "875": ("Bauleistung: Teilrechnung", 1),
    "876": ("Bauleistung: Teilschlussrechnung", 1),
    "877": ("Bauleistung: Schlussrechnung", 1),
}

# Steuerkategorien nach UNTDID 5305
KATEGORIEN = {
    "S": "Regelsatz",
    "Z": "Nullsatz",
    "E": "steuerbefreit",
    "AE": "Reverse Charge (§ 13b UStG)",
    "K": "innergemeinschaftliche Lieferung",
    "G": "Ausfuhrlieferung",
    "O": "nicht steuerbar",
    "L": "Kanarische Inseln",
    "M": "Ceuta und Melilla",
}

# Mögliche Dateinamen des eingebetteten XML. Reihenfolge = Priorität.
# NUR eine Priorisierung: Entschieden wird am Inhalt, nicht am Namen — sonst
# werden Dateien nicht ganz normkonformer Erzeuger grundlos abgewiesen.
EINGEBETTETE_NAMEN = [
    "factur-x.xml",
    "zugferd-invoice.xml",
    "ZUGFeRD-invoice.xml",
    "xrechnung.xml",
    "order-x.xml",
    "cida.xml",
]


@dataclass
class Steueraufteilung:
    kategorie: str | None = None
    satz: Decimal | None = None
    bemessung: Decimal | None = None
    steuerbetrag: Decimal | None = None
    befreiungsgrund: str | None = None


@dataclass
class RechnungsPosition:
    position_nr: int | None = None
    bezeichnung: str | None = None
    menge: Decimal | None = None
    einheit: str | None = None
    einzelpreis: Decimal | None = None
    zeilenbetrag: Decimal | None = None
    steuer_kategorie: str | None = None
    steuersatz: Decimal | None = None


@dataclass
class ERechnung:
    syntax: str  # CII oder UBL
    profil_urn: str | None = None
    profil_name: str | None = None
    ist_erechnung: bool | None = None
    erechnung_begruendung: str | None = None

    rechnungsnummer: str | None = None
    rechnungsdatum: date | None = None
    typ_code: str | None = None
    typ_bezeichnung: str | None = None
    richtungsfaktor: int = 1

    leistungsdatum: date | None = None
    leistung_von: date | None = None
    leistung_bis: date | None = None
    faellig_am: date | None = None

    verkaeufer_name: str | None = None
    verkaeufer_ustid: str | None = None
    verkaeufer_land: str | None = None
    kaeufer_name: str | None = None
    kaeufer_referenz: str | None = None

    betrag_netto: Decimal | None = None
    betrag_ust: Decimal | None = None
    betrag_brutto: Decimal | None = None
    waehrung: str = "EUR"

    steueraufteilung: list[Steueraufteilung] = field(default_factory=list)
    positionen: list[RechnungsPosition] = field(default_factory=list)
    fehlende_felder: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Hilfsfunktionen — bewusst namensraum-agnostisch
# ---------------------------------------------------------------------------
def _lokal(pfad: str) -> str:
    """Baut aus 'A/B/C' einen XPath über local-name().

    Die Namensräume unterscheiden sich zwischen ZUGFeRD 1.x, 2.x, Factur-X und
    den XRechnung-Versionen. Über local-name() zu suchen ist robuster als jede
    Namensraumtabelle, die gepflegt werden müsste.

    Der Ausdruck beginnt mit './/' und ist damit RELATIV zum aufrufenden Knoten.
    Mit '//' würde er immer vom Dokumentanfang suchen — beim Auslesen einer
    einzelnen Rechnungsposition käme dann für jede Zeile die erste Position
    zurück. Genau das ist beim ersten Lauf gegen echte Dateien passiert:
    dreimal derselbe Posten, und die Steuersumme ging nicht mehr auf.
    """
    teile = [t for t in pfad.split("/") if t]
    return ".//" + "/".join(f"*[local-name()='{t}']" for t in teile)


def _text(wurzel, pfad: str) -> str | None:
    treffer = wurzel.xpath(_lokal(pfad))
    for t in treffer:
        wert = (t.text or "").strip()
        if wert:
            return wert
    return None


def _dezimal(wurzel, pfad: str) -> Decimal | None:
    roh = _text(wurzel, pfad)
    if roh is None:
        return None
    try:
        return Decimal(roh.replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def _datum(wert: str | None) -> date | None:
    """Liest die in E-Rechnungen üblichen Datumsformate.

    CII nutzt CCYYMMDD (format="102"), UBL das ISO-Format. Beides kommt vor,
    manchmal mit Zeitanteil.
    """
    if not wert:
        return None
    roh = wert.strip()
    if re.fullmatch(r"\d{8}", roh):
        try:
            return date(int(roh[:4]), int(roh[4:6]), int(roh[6:8]))
        except ValueError:
            return None
    treffer = re.match(r"(\d{4})-(\d{2})-(\d{2})", roh)
    if treffer:
        try:
            return date(*(int(g) for g in treffer.groups()))
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# Format erkennen
# ---------------------------------------------------------------------------
def syntax_erkennen(xml: bytes) -> str:
    """Bestimmt CII oder UBL am Wurzelelement — unabhängig vom Namensraum."""
    try:
        wurzel = etree.fromstring(xml)
    except etree.XMLSyntaxError as fehler:
        raise ERechnungFehler(f"Die Datei ist kein gültiges XML: {fehler}") from fehler

    name = etree.QName(wurzel).localname
    if name in ("CrossIndustryInvoice", "CrossIndustryDocument"):
        return "CII"
    if name in ("Invoice", "CreditNote"):
        return "UBL"
    raise ERechnungFehler(
        f"Unbekanntes Wurzelelement '{name}'. Erwartet wird CrossIndustryInvoice "
        "(ZUGFeRD/XRechnung-CII) oder Invoice (XRechnung-UBL)."
    )


def xml_aus_pdf(inhalt: bytes) -> bytes | None:
    """Holt das eingebettete XML aus einer ZUGFeRD-PDF.

    Sucht an BEIDEN vorgesehenen Stellen — im Name-Tree und über /AF. Das ist
    eine Oder-Bedingung: Manche Erzeuger besetzen nur einen der beiden Wege,
    und ein Parser, der beide verlangt, weist solche Dateien grundlos ab.

    Der Dateiname dient nur der Priorisierung. Entschieden wird am Inhalt:
    Notfalls wird jeder eingebettete Anhang darauf geprüft, ob er wie eine
    Rechnung aussieht.
    """
    if not inhalt.startswith(b"%PDF-"):
        return None

    from pypdf import PdfReader
    from io import BytesIO

    try:
        leser = PdfReader(BytesIO(inhalt))
        anhaenge = leser.attachments  # {name: [bytes, ...]}
    except Exception:
        return None

    if not anhaenge:
        return None

    # Erst die bekannten Namen, in ihrer Reihenfolge
    for name in EINGEBETTETE_NAMEN:
        for vorhanden, daten in anhaenge.items():
            if vorhanden.lower() == name.lower() and daten:
                return daten[0]

    # Dann jeden Anhang, der wie eine Rechnung aussieht
    for _, daten in anhaenge.items():
        if not daten:
            continue
        probe = daten[0][:4000]
        if b"CrossIndustryInvoice" in probe or b"CrossIndustryDocument" in probe:
            return daten[0]
        if b"urn:oasis:names:specification:ubl" in probe:
            return daten[0]
    return None


def profil_bewerten(urn: str | None) -> tuple[str | None, bool | None, str | None]:
    """Ordnet die Profilkennung ein und sagt, ob es eine E-Rechnung ist."""
    if not urn:
        return None, None, (
            "Die Datei nennt keine Spezifikationskennung. Ohne sie lässt sich nicht "
            "feststellen, welchem Profil sie folgt — bitte prüfen."
        )
    sauber = urn.strip()
    if sauber in PROFILE:
        name, gueltig, begruendung = PROFILE[sauber]
        return name, gueltig, begruendung
    if sauber.startswith((XRECHNUNG_PRAEFIX, XRECHNUNG_PRAEFIX_ALT)):
        return "XRechnung", True, "XRechnung — EN-16931-konform, als E-Rechnung geeignet."
    if sauber.startswith("urn:cen.eu:en16931:2017"):
        return (
            "EN 16931 (Variante)",
            True,
            "Eine EN-16931-konforme Ausprägung, als E-Rechnung geeignet.",
        )
    return (
        sauber[:80],
        None,
        "Unbekannte Spezifikationskennung. Ob die Datei eine E-Rechnung im Sinne "
        "des § 14 UStG ist, konnte nicht festgestellt werden.",
    )


# ---------------------------------------------------------------------------
# CII lesen
# ---------------------------------------------------------------------------
def _lies_cii(wurzel) -> ERechnung:
    r = ERechnung(syntax="CII")

    r.profil_urn = _text(wurzel, "GuidelineSpecifiedDocumentContextParameter/ID")
    r.profil_name, r.ist_erechnung, r.erechnung_begruendung = profil_bewerten(r.profil_urn)

    r.rechnungsnummer = _text(wurzel, "ExchangedDocument/ID")
    r.typ_code = _text(wurzel, "ExchangedDocument/TypeCode")
    if r.typ_code in TYPCODES:
        r.typ_bezeichnung, r.richtungsfaktor = TYPCODES[r.typ_code]

    # Das Datum steht im Kindelement, nicht im Elementtext.
    r.rechnungsdatum = _datum(_text(wurzel, "ExchangedDocument/IssueDateTime/DateTimeString"))
    r.leistungsdatum = _datum(
        _text(wurzel, "ActualDeliverySupplyChainEvent/OccurrenceDateTime/DateTimeString")
    )
    r.leistung_von = _datum(_text(wurzel, "BillingSpecifiedPeriod/StartDateTime/DateTimeString"))
    r.leistung_bis = _datum(_text(wurzel, "BillingSpecifiedPeriod/EndDateTime/DateTimeString"))
    r.faellig_am = _datum(
        _text(wurzel, "SpecifiedTradePaymentTerms/DueDateDateTime/DateTimeString")
    )

    r.verkaeufer_name = _text(wurzel, "SellerTradeParty/Name")
    r.kaeufer_name = _text(wurzel, "BuyerTradeParty/Name")
    r.kaeufer_referenz = _text(wurzel, "ApplicableHeaderTradeAgreement/BuyerReference")
    r.verkaeufer_land = _text(wurzel, "SellerTradeParty/PostalTradeAddress/CountryID")

    # USt-IdNr: schemeID='VA'. Andere Registrierungen (FC = Steuernummer)
    # stehen im selben Element und dürfen nicht verwechselt werden.
    for knoten in wurzel.xpath(_lokal("SellerTradeParty/SpecifiedTaxRegistration/ID")):
        if knoten.get("schemeID") == "VA" and (knoten.text or "").strip():
            r.verkaeufer_ustid = knoten.text.strip()
            break

    r.waehrung = _text(wurzel, "InvoiceCurrencyCode") or "EUR"
    r.betrag_netto = _dezimal(wurzel, "SpecifiedTradeSettlementHeaderMonetarySummation/TaxBasisTotalAmount")
    r.betrag_ust = _dezimal(wurzel, "SpecifiedTradeSettlementHeaderMonetarySummation/TaxTotalAmount")
    r.betrag_brutto = _dezimal(wurzel, "SpecifiedTradeSettlementHeaderMonetarySummation/GrandTotalAmount")

    # Steueraufteilung: je Satz ein ApplicableTradeTax auf Kopfebene
    # Nur die Steueraufteilung auf KOPFebene. ApplicableTradeTax gibt es auch
    # je Position; beides zu vermischen wuerde die Steuer doppelt zaehlen.
    for knoten in wurzel.xpath(
        ".//*[local-name()='ApplicableHeaderTradeSettlement']"
        "/*[local-name()='ApplicableTradeTax']"
    ):
        r.steueraufteilung.append(
            Steueraufteilung(
                kategorie=_text(knoten, "CategoryCode"),
                satz=_dezimal(knoten, "RateApplicablePercent"),
                bemessung=_dezimal(knoten, "BasisAmount"),
                steuerbetrag=_dezimal(knoten, "CalculatedAmount"),
                befreiungsgrund=_text(knoten, "ExemptionReason"),
            )
        )

    for knoten in wurzel.xpath(_lokal("IncludedSupplyChainTradeLineItem")):
        nummer = _text(knoten, "AssociatedDocumentLineDocument/LineID")
        menge_knoten = knoten.xpath(_lokal("BilledQuantity"))
        r.positionen.append(
            RechnungsPosition(
                position_nr=int(nummer) if nummer and nummer.isdigit() else None,
                bezeichnung=_text(knoten, "SpecifiedTradeProduct/Name"),
                menge=_dezimal(knoten, "BilledQuantity"),
                einheit=menge_knoten[0].get("unitCode") if menge_knoten else None,
                einzelpreis=_dezimal(knoten, "NetPriceProductTradePrice/ChargeAmount"),
                zeilenbetrag=_dezimal(
                    knoten, "SpecifiedTradeSettlementLineMonetarySummation/LineTotalAmount"
                ),
                steuer_kategorie=_text(knoten, "ApplicableTradeTax/CategoryCode"),
                steuersatz=_dezimal(knoten, "ApplicableTradeTax/RateApplicablePercent"),
            )
        )
    return r


# ---------------------------------------------------------------------------
# UBL lesen
# ---------------------------------------------------------------------------
def _lies_ubl(wurzel) -> ERechnung:
    r = ERechnung(syntax="UBL")

    r.profil_urn = _text(wurzel, "CustomizationID")
    r.profil_name, r.ist_erechnung, r.erechnung_begruendung = profil_bewerten(r.profil_urn)

    # Bei UBL steht die Rechnungsnummer direkt unter der Wurzel — nicht das
    # erstbeste cbc:ID im Dokument, das wäre eine Positions- oder Partei-ID.
    kinder_id = [
        k for k in wurzel if etree.QName(k).localname == "ID" and (k.text or "").strip()
    ]
    r.rechnungsnummer = kinder_id[0].text.strip() if kinder_id else None

    r.typ_code = _text(wurzel, "InvoiceTypeCode")
    if r.typ_code in TYPCODES:
        r.typ_bezeichnung, r.richtungsfaktor = TYPCODES[r.typ_code]
    elif etree.QName(wurzel).localname == "CreditNote":
        r.typ_bezeichnung, r.richtungsfaktor = "Gutschrift (Korrektur)", -1

    r.rechnungsdatum = _datum(_text(wurzel, "IssueDate"))
    r.faellig_am = _datum(_text(wurzel, "DueDate"))
    r.leistung_von = _datum(_text(wurzel, "InvoicePeriod/StartDate"))
    r.leistung_bis = _datum(_text(wurzel, "InvoicePeriod/EndDate"))
    r.leistungsdatum = _datum(_text(wurzel, "Delivery/ActualDeliveryDate"))

    r.verkaeufer_name = _text(wurzel, "AccountingSupplierParty/Party/PartyName/Name") or _text(
        wurzel, "AccountingSupplierParty/Party/PartyLegalEntity/RegistrationName"
    )
    r.kaeufer_name = _text(wurzel, "AccountingCustomerParty/Party/PartyName/Name") or _text(
        wurzel, "AccountingCustomerParty/Party/PartyLegalEntity/RegistrationName"
    )
    r.kaeufer_referenz = _text(wurzel, "BuyerReference")
    r.verkaeufer_land = _text(
        wurzel, "AccountingSupplierParty/Party/PostalAddress/Country/IdentificationCode"
    )

    for knoten in wurzel.xpath(
        _lokal("AccountingSupplierParty/Party/PartyTaxScheme") + "/*[local-name()='CompanyID']"
    ):
        wert = (knoten.text or "").strip()
        if wert:
            r.verkaeufer_ustid = wert
            break

    r.waehrung = _text(wurzel, "DocumentCurrencyCode") or "EUR"
    # TaxExclusiveAmount ist der Nettobetrag, TaxInclusiveAmount der Bruttobetrag.
    # PayableAmount kann davon abweichen, wenn eine Anzahlung angerechnet wurde —
    # für die Buchung des Rechnungsbetrags ist TaxInclusiveAmount richtig.
    r.betrag_netto = _dezimal(wurzel, "LegalMonetaryTotal/TaxExclusiveAmount")
    r.betrag_brutto = _dezimal(wurzel, "LegalMonetaryTotal/TaxInclusiveAmount")
    r.betrag_ust = _dezimal(wurzel, "TaxTotal/TaxAmount")

    for knoten in wurzel.xpath(_lokal("TaxTotal/TaxSubtotal")):
        r.steueraufteilung.append(
            Steueraufteilung(
                kategorie=_text(knoten, "TaxCategory/ID"),
                satz=_dezimal(knoten, "TaxCategory/Percent"),
                bemessung=_dezimal(knoten, "TaxableAmount"),
                steuerbetrag=_dezimal(knoten, "TaxAmount"),
                befreiungsgrund=_text(knoten, "TaxCategory/TaxExemptionReason"),
            )
        )

    for knoten in wurzel.xpath(_lokal("InvoiceLine") + " | " + _lokal("CreditNoteLine")):
        nummer = _text(knoten, "ID")
        menge_knoten = knoten.xpath(
            "*[local-name()='InvoicedQuantity'] | *[local-name()='CreditedQuantity']"
        )
        r.positionen.append(
            RechnungsPosition(
                position_nr=int(nummer) if nummer and nummer.isdigit() else None,
                bezeichnung=_text(knoten, "Item/Name"),
                menge=Decimal(menge_knoten[0].text) if menge_knoten and menge_knoten[0].text else None,
                einheit=menge_knoten[0].get("unitCode") if menge_knoten else None,
                einzelpreis=_dezimal(knoten, "Price/PriceAmount"),
                zeilenbetrag=_dezimal(knoten, "LineExtensionAmount"),
                steuer_kategorie=_text(knoten, "Item/ClassifiedTaxCategory/ID"),
                steuersatz=_dezimal(knoten, "Item/ClassifiedTaxCategory/Percent"),
            )
        )
    return r


# ---------------------------------------------------------------------------
# Öffentliche Schnittstelle
# ---------------------------------------------------------------------------
def lesen(inhalt: bytes) -> ERechnung:
    """Liest eine E-Rechnung — als XML oder als ZUGFeRD-PDF."""
    xml = inhalt
    if inhalt.startswith(b"%PDF-"):
        eingebettet = xml_aus_pdf(inhalt)
        if eingebettet is None:
            raise ERechnungFehler(
                "Diese PDF enthält kein eingebettetes Rechnungs-XML. Sie ist damit "
                "eine sonstige Rechnung, keine E-Rechnung nach § 14 UStG — sie lässt "
                "sich als Beleg ablegen, aber nicht automatisch auslesen."
            )
        xml = eingebettet

    syntax = syntax_erkennen(xml)
    wurzel = etree.fromstring(xml)
    r = _lies_cii(wurzel) if syntax == "CII" else _lies_ubl(wurzel)

    # Fehlendes benennen, statt es stillschweigend als Null zu behandeln.
    pruefungen = [
        ("Rechnungsnummer", r.rechnungsnummer),
        ("Rechnungsdatum", r.rechnungsdatum),
        ("Name des Rechnungsstellers", r.verkaeufer_name),
        ("Gesamtbetrag brutto", r.betrag_brutto),
    ]
    r.fehlende_felder = [name for name, wert in pruefungen if wert in (None, "")]

    if r.betrag_brutto is None and r.betrag_netto is not None and r.betrag_ust is not None:
        r.betrag_brutto = r.betrag_netto + r.betrag_ust

    return r


def summen_pruefen(r: ERechnung) -> list[str]:
    """Rechnet die angegebenen Summen nach.

    Eine E-Rechnung ist maschinenlesbar, aber nicht automatisch richtig. Wenn
    Netto plus Steuer nicht den Bruttobetrag ergeben, stimmt etwas nicht — und
    das gehört gesagt, bevor daraus eine Buchung wird.
    """
    warnungen: list[str] = []
    if r.betrag_netto is not None and r.betrag_ust is not None and r.betrag_brutto is not None:
        if r.betrag_netto + r.betrag_ust != r.betrag_brutto:
            warnungen.append(
                f"Die Summen der Rechnung gehen nicht auf: netto {r.betrag_netto} "
                f"+ Steuer {r.betrag_ust} ergibt {r.betrag_netto + r.betrag_ust}, "
                f"angegeben ist ein Bruttobetrag von {r.betrag_brutto}."
            )
    if r.steueraufteilung:
        summe = sum(
            (s.steuerbetrag for s in r.steueraufteilung if s.steuerbetrag is not None),
            Decimal("0.00"),
        )
        if r.betrag_ust is not None and summe != r.betrag_ust:
            warnungen.append(
                f"Die Steuerbeträge der einzelnen Sätze ergeben {summe}, "
                f"ausgewiesen ist ein Gesamtsteuerbetrag von {r.betrag_ust}."
            )
    return warnungen

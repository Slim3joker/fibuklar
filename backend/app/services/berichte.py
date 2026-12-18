"""Die einzelnen Auswertungen als PDF.

Trennung mit Absicht: `pdf.py` weiss, wie ein Dokument aussieht, und kennt
keinen Kontenrahmen. Hier steht, was in welchem Bericht steht — und sonst
nichts über Layout.

Gerechnet wird hier ebenfalls nicht. Jeder Bericht ruft denselben Dienst auf,
den auch die Bildschirmansicht benutzt. Ein PDF, das eigene Summen bildet,
wäre die zweite Wahrheit neben dem Bildschirm, und niemand merkt, wenn beide
auseinanderlaufen.

**Bewusst nicht enthalten: die Umsatzsteuer-Voranmeldung.** `KORREKTUREN.md`
(Befund GOBD-08) koppelt das UStVA-PDF an die Festschreibung des Zeitraums —
„UStVA-PDF erst nach Festschreibung". Die Tabelle `festschreibung` und die
Funktion „Monat festschreiben" gibt es noch nicht. Ein UStVA-PDF jetzt
auszuliefern hiesse, ein Dokument zum Abschreiben in die Hand zu geben, das
auf noch änderbaren Zahlen beruht — genau das, was der Befund verhindern
soll. Die Bildschirmansicht bleibt davon unberührt: Sie ist erkennbar eine
Vorschau, ein Ausdruck ist es nicht.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import anlage as anl
from app.services import auswertung as bwa_dienst
from app.services import eur as eur_dienst
from app.services import pdf
from app.services import storno as storno_dienst

# Spaltenbreiten sind Anteile an der nutzbaren Seitenbreite und muessen je
# Tabelle 1,0 ergeben.
_KONTO = 0.10


def _mandant_name(db: Session, mandant_id: UUID) -> str:
    name = db.execute(
        text("SELECT name FROM mandant WHERE id = :m"), {"m": mandant_id}
    ).scalar()
    return name or "Unbekannter Mandant"


def _jetzt() -> datetime:
    return datetime.now()


# ---------------------------------------------------------------------------
# Summen- und Saldenliste (S5.1)
# ---------------------------------------------------------------------------
def saldenliste(db: Session, mandant_id: UUID, jahr: int | None = None) -> bytes:
    daten = storno_dienst.saldenliste(db, mandant_id, jahr)

    zeilen = [
        [
            z["konto_nr"],
            z["bezeichnung"],
            str(z["anzahl"]),
            pdf.betrag(z["soll"]),
            pdf.betrag(z["haben"]),
            pdf.betrag(z["saldo"]),
        ]
        for z in daten["zeilen"]
    ]
    summenzeile = len(zeilen)
    zeilen.append(
        [
            "",
            "Summe",
            "",
            pdf.betrag(daten["summe_soll"]),
            pdf.betrag(daten["summe_haben"]),
            pdf.betrag(daten["differenz"]),
        ]
    )

    hinweise = [
        "Der Saldo ist Soll minus Haben. Ein negativer Saldo steht im Haben.",
    ]
    # Die Differenz MUSS null sein. Ist sie es nicht, ist die doppelte
    # Buchfuehrung verletzt, und das gehoert nicht in eine Fussnote.
    unverifiziert = []
    if Decimal(daten["differenz"]) != 0:
        unverifiziert.append(
            f"Soll und Haben gehen um {pdf.betrag(daten['differenz'])} € "
            "auseinander. Die doppelte Buchführung ist verletzt (§ 238 HGB) — "
            "diese Auswertung ist nicht verwendbar, bevor das geklärt ist."
        )

    return pdf.rendern(
        pdf.Auswertung(
            titel="Summen- und Saldenliste",
            mandant=_mandant_name(db, mandant_id),
            zeitraum=f"Wirtschaftsjahr {daten['jahr']}" if daten["jahr"] else "Alle Jahre",
            kopfangaben=[
                ("Kontenrahmen", "SKR03"),
                ("Konten mit Bewegung", str(len(daten["zeilen"]))),
            ],
            tabellen=[
                pdf.Tabelle(
                    spalten=[
                        pdf.Spalte("Konto", _KONTO),
                        pdf.Spalte("Bezeichnung", 0.40),
                        pdf.Spalte("Bew.", 0.08, rechts=True),
                        pdf.Spalte("Soll", 0.14, rechts=True),
                        pdf.Spalte("Haben", 0.14, rechts=True),
                        pdf.Spalte("Saldo", 0.14, rechts=True),
                    ],
                    zeilen=zeilen,
                    fett={summenzeile},
                )
            ],
            hinweise=hinweise,
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=_jetzt(),
    )


# ---------------------------------------------------------------------------
# Kontenblatt (S5.2)
# ---------------------------------------------------------------------------
def kontenblatt(
    db: Session, mandant_id: UUID, konto_nr: str, jahr: int | None = None
) -> bytes:
    daten = storno_dienst.kontenblatt(db, mandant_id, konto_nr, jahr)

    zeilen = []
    for b in daten["bewegungen"]:
        vermerk = ""
        if b["ist_stornobuchung"]:
            vermerk = " (Storno)"
        elif b["storniert"]:
            vermerk = " (storniert)"
        zeilen.append(
            [
                str(b["beleg_nr"]),
                pdf.datum(b["datum"]),
                b["text"] + vermerk,
                pdf.betrag(b["betrag"]) if b["soll_haben"] == "S" else "",
                pdf.betrag(b["betrag"]) if b["soll_haben"] == "H" else "",
            ]
        )
    summenzeile = len(zeilen)
    zeilen.append(
        ["", "", "Summe", pdf.betrag(daten["summe_soll"]), pdf.betrag(daten["summe_haben"])]
    )
    zeilen.append(
        [
            "",
            "",
            f"Saldo ({'Haben' if daten['saldo_seite'] == 'H' else 'Soll'})",
            pdf.betrag(daten["saldo"]) if daten["saldo_seite"] == "S" else "",
            pdf.betrag(daten["saldo"]) if daten["saldo_seite"] == "H" else "",
        ]
    )

    unverifiziert = []
    if not daten["verifiziert"]:
        unverifiziert.append(
            f"Die Bezeichnung von Konto {konto_nr} stammt aus einer maschinellen "
            "Auswertung der SKR03-Unterlagen und ist nicht geprüft."
        )

    return pdf.rendern(
        pdf.Auswertung(
            titel=f"Kontenblatt {konto_nr} — {daten['bezeichnung']}",
            mandant=_mandant_name(db, mandant_id),
            zeitraum=f"Wirtschaftsjahr {jahr}" if jahr else "Alle Jahre",
            kopfangaben=[
                ("Kontoart", daten["art"]),
                ("Bewegungen", str(len(daten["bewegungen"]))),
            ],
            tabellen=[
                pdf.Tabelle(
                    spalten=[
                        pdf.Spalte("Beleg", 0.09, rechts=True),
                        pdf.Spalte("Datum", 0.13),
                        pdf.Spalte("Buchungstext", 0.46),
                        pdf.Spalte("Soll", 0.16, rechts=True),
                        pdf.Spalte("Haben", 0.16, rechts=True),
                    ],
                    zeilen=zeilen,
                    fett={summenzeile, summenzeile + 1},
                )
            ],
            hinweise=[
                "Stornierte Buchungen bleiben stehen und sind gekennzeichnet. "
                "Eine Korrektur erfolgt nach GoBD ausschließlich als Stornobuchung "
                "mit Bezug auf den Originalvorgang, nicht durch Löschen.",
            ],
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=_jetzt(),
    )


# ---------------------------------------------------------------------------
# BWA (S5.3 bis S5.5)
# ---------------------------------------------------------------------------
def bwa(db: Session, mandant_id: UUID, jahr: int, monat: int) -> bytes:
    a = bwa_dienst.bwa(db, mandant_id=mandant_id, jahr=jahr, monat=monat)

    # Der Dienst liefert den Zeitraum als Angabenbuendel fuer die Oberflaeche,
    # nicht als Text. Fuer den Kopf des Berichts wird daraus ein Satz.
    # Bewusst nicht `z`: Weiter unten laeuft die Schleife ueber die
    # BWA-Zeilen mit demselben Namen, und die wuerde ihn ueberschreiben.
    zr = a.zeitraum
    zeitraum = f"{pdf.datum(zr.get('von'))} bis {pdf.datum(zr.get('bis'))}"

    zeilen = []
    fett = set()
    for z in a.zeilen:
        if z.ist_summe:
            fett.add(len(zeilen))
        zeilen.append(
            [
                z.bezeichnung,
                pdf.betrag(z.periode),
                pdf.betrag(z.vormonat) if z.vormonat is not None else "—",
                pdf.betrag(z.kumuliert),
                pdf.betrag(z.vorjahr) if z.vorjahr is not None else "—",
                f"{z.quote} %" if z.quote is not None else "",
            ]
        )

    unverifiziert = []
    if not a.gliederung_verifiziert:
        unverifiziert.append(
            "Die BWA-Gliederung ist nicht gegen das amtliche BMF-Schema geprüft. "
            "Die Zuordnung der Konten zu den Blöcken stammt aus der "
            "Projektspezifikation."
        )

    tabellen = [
        pdf.Tabelle(
            spalten=[
                pdf.Spalte("Position", 0.34),
                pdf.Spalte("Monat", 0.14, rechts=True),
                pdf.Spalte("Vormonat", 0.14, rechts=True),
                pdf.Spalte("Kumuliert", 0.14, rechts=True),
                pdf.Spalte("Vorjahr", 0.14, rechts=True),
                pdf.Spalte("Quote", 0.10, rechts=True),
            ],
            zeilen=zeilen,
            fett=fett,
        )
    ]
    if a.nicht_zugeordnet:
        tabellen.append(
            pdf.Tabelle(
                titel="Konten ohne Zuordnung",
                spalten=[
                    pdf.Spalte("Konto", _KONTO),
                    pdf.Spalte("Bezeichnung", 0.60),
                    pdf.Spalte("Betrag", 0.30, rechts=True),
                ],
                zeilen=[
                    [n.get("konto_nr", ""), n.get("bezeichnung", ""), pdf.betrag(n.get("betrag"))]
                    for n in a.nicht_zugeordnet
                ],
            )
        )

    return pdf.rendern(
        pdf.Auswertung(
            titel="Betriebswirtschaftliche Auswertung",
            mandant=_mandant_name(db, mandant_id),
            zeitraum=zeitraum,
            kopfangaben=[
                ("Berichtsmonat", str(zr.get("bezeichnung", f"{monat:02d}/{jahr}"))),
                ("Gewinnermittlung", "§ 4 Abs. 3 EStG (Einnahmen-Überschuss)"),
            ],
            tabellen=tabellen,
            hinweise=list(a.hinweise),
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=_jetzt(),
    )


# ---------------------------------------------------------------------------
# Anlage EÜR (Sprint 7) — der Bericht, um den es in der User Story geht
# ---------------------------------------------------------------------------
def anlage_eur(db: Session, mandant_id: UUID, jahr: int) -> bytes:
    a = eur_dienst.berechnen(db, mandant_id=mandant_id, jahr=jahr)

    zeilen = []
    fett = set()
    trennlinien = set()
    letzter_block = None
    for z in a.zeilen:
        if letzter_block is not None and z.block != letzter_block:
            trennlinien.add(len(zeilen))
        letzter_block = z.block
        if z.ist_summe:
            fett.add(len(zeilen))
        # Die Spalte „nicht abziehbar" steht wie im Vordruck VOR dem
        # abziehbaren Betrag und bleibt leer, wo die Zeile keine hat.
        zeilen.append(
            [
                z.zeile,
                z.bezeichnung,
                pdf.betrag(z.nicht_abziehbar) if z.nicht_abziehbar is not None else "",
                pdf.betrag(z.betrag),
            ]
        )

    tabellen = [
        pdf.Tabelle(
            spalten=[
                pdf.Spalte("Zeile", 0.08, rechts=True),
                pdf.Spalte("Bezeichnung laut Formular", 0.56),
                pdf.Spalte("nicht abziehbar", 0.16, rechts=True),
                pdf.Spalte("Betrag", 0.20, rechts=True),
            ],
            zeilen=zeilen,
            fett=fett,
            trennlinie_vor=trennlinien,
        )
    ]

    if a.nicht_zugeordnet:
        tabellen.append(
            pdf.Tabelle(
                titel="Konten ohne Formularzeile — fehlen im Überschuss",
                spalten=[
                    pdf.Spalte("Konto", _KONTO),
                    pdf.Spalte("Bezeichnung", 0.60),
                    pdf.Spalte("Saldo", 0.30, rechts=True),
                ],
                zeilen=[
                    [
                        n.get("konto_nr", ""),
                        n.get("bezeichnung", ""),
                        pdf.betrag(n.get("saldo") or n.get("betrag")),
                    ]
                    for n in a.nicht_zugeordnet
                ],
            )
        )

    # Die Kontrollrechnung gehoert ins Dokument, nicht nur auf den Bildschirm:
    # Sie ist der einzige Hinweis darauf, ob die Zuordnung vollstaendig war.
    k = a.kontrolle
    if k:
        tabellen.append(
            pdf.Tabelle(
                titel="Kontrollrechnung",
                spalten=[pdf.Spalte("Position", 0.70), pdf.Spalte("Betrag", 0.30, rechts=True)],
                zeilen=[
                    [
                        "Ergebnis aller Erfolgskonten",
                        pdf.betrag(k.get("ergebnis_alle_erfolgskonten")),
                    ],
                    [
                        "Wirkung der Umsatzsteuerzeilen",
                        pdf.betrag(k.get("wirkung_umsatzsteuerzeilen")),
                    ],
                    [
                        "Nicht abziehbar (hinzugerechnet)",
                        pdf.betrag(k.get("nicht_abziehbar")),
                    ],
                    ["Nicht zugeordnet (Ertrag − Aufwand)", pdf.betrag(k.get("nicht_zugeordnet"))],
                    ["Erwarteter Gewinn", pdf.betrag(k.get("erwarteter_gewinn"))],
                    ["Ausgewiesener Gewinn", pdf.betrag(k.get("ausgewiesener_gewinn"))],
                    ["Differenz", pdf.betrag(k.get("differenz"))],
                ],
                fett={6},
            )
        )

    unverifiziert = []
    if not a.verifiziert:
        unverifiziert.append(
            f"Die Zeilennummern für den Veranlagungszeitraum {jahr} sind NICHT gegen "
            "das amtliche Formular geprüft. Gleiche jede Zeile mit der amtlichen "
            "Anleitung ab, bevor du sie in ELSTER überträgst."
        )
    if not a.zuordnung_verifiziert:
        unverifiziert.append(eur_dienst.zuordnungs_vorbehalt(jahr))
    if k and not k.get("stimmt", True):
        unverifiziert.append(
            f"Die Kontrollrechnung geht um {pdf.betrag(k.get('differenz'))} € nicht "
            "auf. Das deutet auf einen Fehler in der Zuordnung hin."
        )

    return pdf.rendern(
        pdf.Auswertung(
            titel=f"Anlage EÜR {a.veranlagungszeitraum}",
            mandant=_mandant_name(db, mandant_id),
            zeitraum=f"Veranlagungszeitraum {a.veranlagungszeitraum}",
            kopfangaben=[
                ("Gewinnermittlung", "§ 4 Abs. 3 EStG (Einnahmen-Überschuss-Rechnung)"),
                ("Gewinn", f"{pdf.betrag(a.gewinn)} €"),
            ],
            tabellen=tabellen,
            hinweise=list(a.hinweise),
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=_jetzt(),
    )


# ---------------------------------------------------------------------------
# Anlagenverzeichnis / Anlage AVEÜR (S5.5.5)
# ---------------------------------------------------------------------------
def anlagenverzeichnis(db: Session, mandant_id: UUID) -> bytes:
    gueter = anl.verzeichnis(db, mandant_id)

    zeilen = []
    summe_ak = Decimal("0.00")
    summe_afa = Decimal("0.00")
    summe_rbw = Decimal("0.00")
    for g in gueter:
        summe_ak += Decimal(g["ak_netto"])
        summe_afa += Decimal(g["kumulierte_afa"])
        summe_rbw += Decimal(g["restbuchwert"])
        abgang = pdf.datum(g["abgang_datum"]) if g["abgang_datum"] else ""
        zeilen.append(
            [
                g["inventarnummer"] or "",
                g["bezeichnung"],
                pdf.datum(g["anschaffungsdatum"]),
                pdf.betrag(g["ak_netto"]),
                str(g["nutzungsdauer_jahre"] or ""),
                g["methode_bezeichnung"] or g["methode"],
                pdf.betrag(g["kumulierte_afa"]),
                pdf.betrag(g["restbuchwert"]),
                abgang,
            ]
        )
    summenzeile = len(zeilen)
    zeilen.append(
        ["", "Summe", "", pdf.betrag(summe_ak), "", "", pdf.betrag(summe_afa),
         pdf.betrag(summe_rbw), ""]
    )

    unverifiziert = []
    if any(not g["verifiziert"] for g in gueter):
        unverifiziert.append(
            "Für mindestens ein Anlagegut ist die AfA-Methode oder die "
            "Nutzungsdauer nicht gegen die amtliche AfA-Tabelle geprüft."
        )

    return pdf.rendern(
        pdf.Auswertung(
            titel="Anlagenverzeichnis (Anlage AVEÜR)",
            mandant=_mandant_name(db, mandant_id),
            zeitraum=f"Stand {datetime.now().strftime('%d.%m.%Y')}",
            kopfangaben=[
                (
                    "Rechtsgrundlage",
                    "§ 4 Abs. 3 Satz 5 EStG — laufend zu führendes Verzeichnis",
                ),
                ("Anlagegüter", str(len(gueter))),
            ],
            # Neun Spalten passen im Hochformat nicht lesbar nebeneinander.
            quer=True,
            tabellen=[
                pdf.Tabelle(
                    spalten=[
                        pdf.Spalte("Inv.-Nr.", 0.08),
                        pdf.Spalte("Bezeichnung", 0.24),
                        pdf.Spalte("Anschaffung", 0.10),
                        pdf.Spalte("AK/HK netto", 0.11, rechts=True),
                        pdf.Spalte("ND", 0.05, rechts=True),
                        pdf.Spalte("Methode", 0.15),
                        pdf.Spalte("AfA kumuliert", 0.11, rechts=True),
                        pdf.Spalte("Restbuchwert", 0.11, rechts=True),
                        pdf.Spalte("Abgang", 0.05),
                    ],
                    zeilen=zeilen,
                    fett={summenzeile},
                )
            ],
            hinweise=[
                "Das Verzeichnis ist nach § 4 Abs. 3 Satz 5 EStG laufend zu führen "
                "und enthält Anschaffungsdatum und Anschaffungs- oder "
                "Herstellungskosten jedes Wirtschaftsguts.",
                "ND = Nutzungsdauer in Jahren. Der Restbuchwert ist AK/HK abzüglich "
                "der bis heute gebuchten Abschreibung.",
            ],
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=_jetzt(),
    )


# ---------------------------------------------------------------------------
# Eigenbeleg der Abschlussbuchung (S6.13)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EigenbelegDaten:
    """Alles, was auf dem Eigenbeleg steht — schon gerechnet.

    Die Betraege kommen fertig aus dem Abschluss-Dienst. Dieses Modul rechnet
    nichts, es setzt nur. Sonst stuende auf dem Beleg womoeglich ein anderer
    Betrag als in der Buchung — und der Beleg soll die Buchung belegen, nicht
    eine zweite Rechnung sein.
    """

    mandant_name: str
    art_bezeichnung: str
    paragraph: str
    rechtsgrundlage: str
    jahr: int
    buchungsdatum: str  # ISO
    buchungstext: str
    # (Bezeichnung, Wert) — die Herleitung des Betrags, Zeile fuer Zeile.
    berechnung: list[tuple[str, str]]
    soll_konto: str
    soll_bezeichnung: str
    haben_konto: str
    haben_bezeichnung: str
    betrag: str
    eur_zeile: str
    verifiziert: bool
    hinweise: list[str] = field(default_factory=list)


def eigenbeleg_abschlussbuchung(
    daten: EigenbelegDaten, *, erstellt_am: datetime | None = None
) -> bytes:
    """Der Pflicht-Eigenbeleg einer Abschlussbuchung ohne Zahlungsfluss.

    S6.13 verlangt zu jeder Abschlussbuchung einen Beleg — es gibt aber keine
    Rechnung und keinen Kontoauszug. Also erzeugt die App das Dokument selbst.
    Der Vorbehaltskasten erscheint, solange die zugrunde liegende Pauschale
    nicht gegen die amtliche Quelle geprueft ist (`verifiziert = false`): Ein
    Beleg sieht amtlich aus, und genau das macht eine ungepruefte Zahl darauf
    gefaehrlich.
    """
    unverifiziert: list[str] = []
    if not daten.verifiziert:
        unverifiziert.append(
            f"Betrag, Konten und Formularzeile dieser Pauschale ({daten.paragraph}) "
            "sind noch nicht gegen DATEV und die amtliche Anleitung zur Anlage EÜR "
            "geprüft."
        )

    berechnung_tabelle = pdf.Tabelle(
        titel="Ermittlung des Betrags",
        spalten=[pdf.Spalte("Position", 0.70), pdf.Spalte("Betrag", 0.30, rechts=True)],
        zeilen=[[bez, wert] for bez, wert in daten.berechnung]
        + [["Anzusetzen", f"{pdf.betrag(daten.betrag)} €"]],
        fett={len(daten.berechnung)},
    )

    buchungssatz = pdf.Tabelle(
        titel="Buchungssatz",
        spalten=[
            pdf.Spalte("Soll", 0.10, rechts=True),
            pdf.Spalte("Haben", 0.10, rechts=True),
            pdf.Spalte("Konto", 0.55),
            pdf.Spalte("Betrag", 0.25, rechts=True),
        ],
        zeilen=[
            [
                daten.soll_konto,
                "",
                f"{daten.soll_bezeichnung} (Aufwand)",
                f"{pdf.betrag(daten.betrag)} €",
            ],
            [
                "",
                daten.haben_konto,
                f"{daten.haben_bezeichnung} (Gegenkonto, ohne Zahlungsfluss)",
                f"{pdf.betrag(daten.betrag)} €",
            ],
        ],
    )

    return pdf.rendern(
        pdf.Auswertung(
            titel="Eigenbeleg — Abschlussbuchung ohne Zahlungsfluss",
            mandant=daten.mandant_name,
            zeitraum=f"Wirtschaftsjahr {daten.jahr}",
            kopfangaben=[
                ("Vorgang", daten.art_bezeichnung),
                ("Rechtsgrundlage", daten.rechtsgrundlage),
                ("Buchungsdatum", pdf.datum(daten.buchungsdatum)),
                ("Buchungstext", daten.buchungstext),
                ("Anlage EÜR", f"Zeile {daten.eur_zeile}"),
            ],
            tabellen=[berechnung_tabelle, buchungssatz],
            hinweise=[
                "Selbst erzeugter Eigenbeleg nach § 146 AO / GoBD: Zu dieser Buchung "
                "gibt es keine Fremdrechnung, weil ihr kein Zahlungsfluss zugrunde "
                "liegt. Der Beleg dokumentiert die Ermittlung und ist unveränderbar "
                "archiviert (SHA-256).",
                *daten.hinweise,
            ],
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=erstellt_am or _jetzt(),
    )


@dataclass
class EigenbelegAfaDaten:
    """Alles, was auf dem AfA-Eigenbeleg steht — schon gerechnet.

    Wie bei `EigenbelegDaten`: Dieses Modul rechnet nichts, es setzt nur. Der
    Beleg soll die Buchung belegen und nicht eine zweite Rechnung daneben
    aufmachen.
    """

    mandant_name: str
    jahr: int
    buchungsdatum: str  # ISO
    buchungstext: str

    inventarnummer: str
    bezeichnung: str
    anschaffungsdatum: str  # ISO
    ak_netto: str
    nutzungsdauer_jahre: int
    methode_bezeichnung: str
    rechtsgrundlage: str
    monate: int
    betrag: str
    restbuchwert_danach: str

    soll_konto: str
    soll_bezeichnung: str
    haben_konto: str
    haben_bezeichnung: str

    methode_verifiziert: bool
    hinweise: list[str] = field(default_factory=list)


def eigenbeleg_afa(
    daten: EigenbelegAfaDaten, *, erstellt_am: datetime | None = None
) -> bytes:
    """Der Pflicht-Eigenbeleg einer Abschreibungsbuchung (S5.5.4).

    Warum es diesen Beleg ueberhaupt braucht: Der AfA-Lauf bucht Aufwand ohne
    Zahlungsfluss. Die Eingangsrechnung des Anschaffungsjahres belegt die
    Anschaffung — sie belegt nicht, warum im dritten Jahr genau dieser Betrag
    als Aufwand erscheint. Eine Buchung ohne Zahlungsfluss und ohne Beleg ist
    ein GoBD-Mangel (§ 146 AO).

    Warum ein eigener Beleg neben `eigenbeleg_abschlussbuchung` und keine
    gemeinsame Vorlage: Dort steht „Gegenkonto, ohne Zahlungsfluss" und der
    Vorbehalt spricht von „dieser Pauschale". Beides trifft hier nicht zu —
    das Habenkonto ist das Anlagekonto, und hinter der AfA steht keine
    Pauschale, sondern eine Nutzungsdauer. Ein Beleg, dessen Text nicht auf
    den Vorgang passt, ist fuer einen Pruefer schlimmer als keiner: Er sieht
    amtlich aus und sagt etwas anderes, als er belegt.

    Bewusst NICHT auf dem Beleg: die Zeile der Anlage EUeR. Die Zuordnung der
    Abschreibungskonten traegt in `eur_2025.csv` selbst den Vermerk „ZU
    PRUEFEN" — die Spezifikation nennt den Abschreibungsblock als Zeilen 31
    bis 38, ohne die einzelnen Zeilen zuzuordnen. Eine ungepruefte
    Formularzeile auf ein Dokument zu drucken, das amtlich aussieht, ist genau
    der Fehler, den dieses Projekt vermeidet.
    """
    unverifiziert: list[str] = []
    if not daten.methode_verifiziert:
        unverifiziert.append(
            "Nutzungsdauer und Rechtsgrundlage der Methode "
            f"„{daten.methode_bezeichnung}“ sind noch nicht gegen die "
            "amtliche AfA-Tabelle geprüft."
        )

    anlagegut = pdf.Tabelle(
        titel="Anlagegut",
        spalten=[pdf.Spalte("Angabe", 0.40), pdf.Spalte("Wert", 0.60)],
        zeilen=[
            ["Inventarnummer", daten.inventarnummer],
            ["Bezeichnung", daten.bezeichnung],
            ["Anschaffung", pdf.datum(daten.anschaffungsdatum)],
            ["Anschaffungskosten (netto)", f"{pdf.betrag(daten.ak_netto)} €"],
            ["Nutzungsdauer", f"{daten.nutzungsdauer_jahre} Jahre"],
            ["Methode", daten.methode_bezeichnung],
        ],
    )

    # Die Monate stehen als eigene Zeile und nicht im Fliesstext: Bei einer
    # unterjaehrigen Anschaffung ist die zeitanteilige Kuerzung (§ 7 Abs. 1
    # S. 4 EStG) der haeufigste Punkt, an dem ein Pruefer nachrechnet.
    berechnung = pdf.Tabelle(
        titel="Ermittlung des Betrags",
        spalten=[pdf.Spalte("Position", 0.70), pdf.Spalte("Betrag", 0.30, rechts=True)],
        zeilen=[
            ["Anschaffungskosten (netto)", f"{pdf.betrag(daten.ak_netto)} €"],
            ["Nutzungsdauer", f"{daten.nutzungsdauer_jahre} Jahre"],
            [
                "Angesetzte Monate in diesem Jahr",
                f"{daten.monate} von 12",
            ],
            ["Abschreibung", f"{pdf.betrag(daten.betrag)} €"],
            ["Restbuchwert danach", f"{pdf.betrag(daten.restbuchwert_danach)} €"],
        ],
        fett={3},
    )

    buchungssatz = pdf.Tabelle(
        titel="Buchungssatz",
        spalten=[
            pdf.Spalte("Soll", 0.10, rechts=True),
            pdf.Spalte("Haben", 0.10, rechts=True),
            pdf.Spalte("Konto", 0.55),
            pdf.Spalte("Betrag", 0.25, rechts=True),
        ],
        zeilen=[
            [
                daten.soll_konto,
                "",
                f"{daten.soll_bezeichnung} (Aufwand)",
                f"{pdf.betrag(daten.betrag)} €",
            ],
            [
                "",
                daten.haben_konto,
                f"{daten.haben_bezeichnung} (Anlagekonto)",
                f"{pdf.betrag(daten.betrag)} €",
            ],
        ],
    )

    return pdf.rendern(
        pdf.Auswertung(
            titel="Eigenbeleg — Abschreibung (AfA)",
            mandant=daten.mandant_name,
            zeitraum=f"Wirtschaftsjahr {daten.jahr}",
            kopfangaben=[
                ("Vorgang", "Absetzung für Abnutzung"),
                ("Rechtsgrundlage", daten.rechtsgrundlage),
                ("Buchungsdatum", pdf.datum(daten.buchungsdatum)),
                ("Buchungstext", daten.buchungstext),
            ],
            tabellen=[anlagegut, berechnung, buchungssatz],
            hinweise=[
                "Selbst erzeugter Eigenbeleg nach § 146 AO / GoBD: Der Abschreibung "
                "liegt kein Zahlungsfluss zugrunde. Die Eingangsrechnung des "
                "Anschaffungsjahres belegt die Anschaffung, nicht den Aufwand dieses "
                "Jahres — dafür steht dieser Beleg. Er dokumentiert die Ermittlung "
                "und ist unveränderbar archiviert (SHA-256).",
                *daten.hinweise,
            ],
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=erstellt_am or _jetzt(),
    )


@dataclass
class EigenbelegWertabgabeDaten:
    """Alles, was auf dem Eigenbeleg einer unentgeltlichen Wertabgabe steht.

    Wie bei den anderen Eigenbelegen: Dieses Modul rechnet nichts, es setzt nur.
    Bemessungsgrundlage, Steuer und Bruttobetrag kommen fertig aus dem Dienst.
    """

    mandant_name: str
    jahr: int
    buchungsdatum: str  # ISO
    buchungstext: str

    art_bezeichnung: str
    paragraph: str
    rechtsgrundlage: str
    # Wie der Nutzer den Wert ermittelt hat. Freitext, darf leer sein — dann
    # fehlt der Nachweis und der Beleg sagt das ausdruecklich.
    ermittlung: str | None

    # Was der Nutzer eingetippt hat, und in welcher Lesart. Steht auf dem Beleg,
    # weil die Umrechnung sonst nicht nachvollziehbar waere: Aus dem fertigen
    # Buchungssatz sieht niemand mehr, ob 119,00 brutto eingegeben oder aus
    # 100,00 netto errechnet wurden — der Pruefer soll nachrechnen koennen,
    # ohne raten zu muessen.
    eingabeart: str  # BRUTTO oder NETTO
    eingegeben: str

    bemessungsgrundlage: str
    steuersatz: str | None  # None = nicht umsatzsteuerbar
    umsatzsteuer: str
    betrag: str

    soll_konto: str
    soll_bezeichnung: str
    haben_konto: str
    haben_bezeichnung: str
    eur_zeile: str

    verifiziert: bool
    hinweise: list[str] = field(default_factory=list)


def _ermittlungszeilen(daten: "EigenbelegWertabgabeDaten") -> list[list[str]]:
    """Die Herleitung, in der Reihenfolge, in der sie entstanden ist.

    Die erste Zeile ist immer das, was der Mensch eingegeben hat — dann liest
    sich der Beleg von der Eingabe zum Buchungssatz und nicht umgekehrt. Bei
    einer Entnahme ohne Umsatzsteuer sind Eingabe und Bemessungsgrundlage
    dasselbe; die Zeile wird dann nicht zweimal gedruckt.
    """
    steuerzeile = [
        "Umsatzsteuer"
        + (f" ({daten.steuersatz} %)" if daten.steuersatz else " (nicht steuerbar)"),
        f"{pdf.betrag(daten.umsatzsteuer)} €",
    ]
    if not daten.steuersatz:
        return [
            ["Eingegeben", f"{pdf.betrag(daten.eingegeben)} €"],
            steuerzeile,
            ["Bemessungsgrundlage", f"{pdf.betrag(daten.bemessungsgrundlage)} €"],
            ["Gebuchter Betrag", f"{pdf.betrag(daten.betrag)} €"],
        ]
    if daten.eingabeart == "BRUTTO":
        return [
            ["Eingegeben (brutto)", f"{pdf.betrag(daten.eingegeben)} €"],
            ["darin enthaltene " + steuerzeile[0], steuerzeile[1]],
            ["Bemessungsgrundlage (§ 10 Abs. 4 UStG)", f"{pdf.betrag(daten.bemessungsgrundlage)} €"],
            ["Gebuchter Betrag", f"{pdf.betrag(daten.betrag)} €"],
        ]
    return [
        ["Eingegeben (netto)", f"{pdf.betrag(daten.eingegeben)} €"],
        ["Bemessungsgrundlage (§ 10 Abs. 4 UStG)", f"{pdf.betrag(daten.bemessungsgrundlage)} €"],
        ["zuzüglich " + steuerzeile[0], steuerzeile[1]],
        ["Gebuchter Betrag", f"{pdf.betrag(daten.betrag)} €"],
    ]


def eigenbeleg_wertabgabe(
    daten: EigenbelegWertabgabeDaten, *, erstellt_am: datetime | None = None
) -> bytes:
    """Der Pflicht-Eigenbeleg einer unentgeltlichen Wertabgabe (S6.11).

    Warum ein eigener Beleg und nicht `eigenbeleg_abschlussbuchung`: Dort heisst
    die Sollseite „Aufwand" und die Habenseite „Gegenkonto, ohne Zahlungsfluss".
    Hier ist es umgekehrt — die Sollseite ist ein Privatkonto, die Habenseite
    eine Betriebseinnahme, und dazwischen steht Umsatzsteuer. Ein Beleg, dessen
    Text nicht auf den Vorgang passt, ist fuer einen Pruefer schlimmer als
    keiner (dieselbe Ueberlegung wie beim AfA-Eigenbeleg).

    Die Zeile der Anlage EUeR steht hier anders als beim AfA-Beleg **mit** auf
    dem Dokument: Bei der Wertabgabe ist sie die eigentliche Pointe — ohne die
    Zuordnung zu Zeile 20 oder 21 bliebe die Betriebseinnahme im Formular
    unsichtbar. Der Vorbehaltskasten weist darauf hin, dass sie ungeprueft ist.

    Ohne Ermittlungsangabe wird der Beleg nicht verweigert, sagt es aber laut:
    Der Wert einer Entnahme ist eine Schaetzung, und eine Schaetzung ohne
    festgehaltene Grundlage ist in der Pruefung wertlos (§ 162 AO).
    """
    unverifiziert: list[str] = []
    if not daten.verifiziert:
        unverifiziert.append(
            f"Konto, Steuerschlüssel und Formularzeile dieser Entnahmeart "
            f"({daten.paragraph}) sind noch nicht gegen DATEV und die amtliche "
            "Anleitung zur Anlage EÜR geprüft."
        )

    ermittlung = pdf.Tabelle(
        titel="Ermittlung des Werts",
        spalten=[pdf.Spalte("Position", 0.70), pdf.Spalte("Betrag", 0.30, rechts=True)],
        zeilen=_ermittlungszeilen(daten),
        fett={3},
    )

    buchungssatz = pdf.Tabelle(
        titel="Buchungssatz",
        spalten=[
            pdf.Spalte("Soll", 0.10, rechts=True),
            pdf.Spalte("Haben", 0.10, rechts=True),
            pdf.Spalte("Konto", 0.55),
            pdf.Spalte("Betrag", 0.25, rechts=True),
        ],
        zeilen=[
            [
                daten.soll_konto,
                "",
                f"{daten.soll_bezeichnung} (Privatkonto)",
                f"{pdf.betrag(daten.betrag)} €",
            ],
            [
                "",
                daten.haben_konto,
                f"{daten.haben_bezeichnung} (Betriebseinnahme)",
                f"{pdf.betrag(daten.betrag)} €",
            ],
        ],
    )

    hinweise = [
        "Selbst erzeugter Eigenbeleg nach § 146 AO / GoBD: Einer unentgeltlichen "
        "Wertabgabe liegt weder eine Rechnung noch ein Zahlungsfluss zugrunde. "
        "Dieser Beleg dokumentiert die Ermittlung und ist unveränderbar "
        "archiviert (SHA-256).",
    ]
    if daten.ermittlung:
        hinweise.append(f"Wie der Wert ermittelt wurde: {daten.ermittlung}")
    else:
        hinweise.append(
            "Zur Ermittlung des Werts wurde nichts festgehalten. Der Wert einer "
            "Entnahme ist eine Schätzung — ohne festgehaltene Grundlage lässt sie "
            "sich in einer Prüfung nicht verteidigen (§ 162 AO). Bitte nachtragen: "
            "Die Angabe lässt sich nur über ein Storno und eine neue Buchung "
            "ergänzen."
        )
    hinweise.extend(daten.hinweise)

    return pdf.rendern(
        pdf.Auswertung(
            titel="Eigenbeleg — Unentgeltliche Wertabgabe",
            mandant=daten.mandant_name,
            zeitraum=f"Wirtschaftsjahr {daten.jahr}",
            kopfangaben=[
                ("Vorgang", daten.art_bezeichnung),
                ("Rechtsgrundlage", daten.rechtsgrundlage),
                ("Buchungsdatum", pdf.datum(daten.buchungsdatum)),
                ("Buchungstext", daten.buchungstext),
                ("Anlage EÜR", f"Zeile {daten.eur_zeile}"),
            ],
            tabellen=[ermittlung, buchungssatz],
            hinweise=hinweise,
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=erstellt_am or _jetzt(),
    )


@dataclass
class EigenbelegAbgangDaten:
    """Alles, was auf dem Eigenbeleg eines Anlagenabgangs steht — schon
    gerechnet. Wie bei den anderen Eigenbelegen rechnet dieses Modul nichts."""

    mandant_name: str
    jahr: int
    buchungsdatum: str  # ISO — der Abgangstag
    buchungstext: str

    inventarnummer: str
    bezeichnung: str
    anschaffungsdatum: str  # ISO
    ak_netto: str
    kumulierte_afa: str
    restbuchwert: str
    grund_bezeichnung: str

    soll_konto: str
    soll_bezeichnung: str
    haben_konto: str
    haben_bezeichnung: str

    methode_verifiziert: bool
    hinweise: list[str] = field(default_factory=list)


def eigenbeleg_anlagenabgang(
    daten: EigenbelegAbgangDaten, *, erstellt_am: datetime | None = None
) -> bytes:
    """Der Pflicht-Eigenbeleg zum Restbuchwert eines ausgeschiedenen
    Anlageguts (§ 4 Abs. 3 Satz 4 EStG, § 146 AO).

    Die Verkaufsrechnung oder der Entsorgungsnachweis belegen, DASS das Gut
    ausgeschieden ist — sie belegen nicht, warum genau dieser Betrag als
    Betriebsausgabe erscheint. Das tut dieser Beleg: Anschaffungskosten minus
    die bis zum Ausscheiden gebuchte AfA.

    Ein eigener Beleg und keine gemeinsame Vorlage mit dem AfA-Beleg: Dort steht
    „Abschreibung" und eine Nutzungsdauer. Hier endet die Nutzung, und der Rest
    wird auf einmal Aufwand. Ein Beleg, der etwas anderes sagt, als er belegt,
    ist fuer einen Pruefer schlimmer als keiner.
    """
    unverifiziert: list[str] = []
    if not daten.methode_verifiziert:
        unverifiziert.append(
            "Die Abschreibungsmethode dieses Anlageguts ist noch nicht gegen die "
            "amtliche AfA-Tabelle geprüft — und mit ihr die bis zum Abgang "
            "gebuchte AfA."
        )

    anlagegut = pdf.Tabelle(
        titel="Anlagegut",
        spalten=[pdf.Spalte("Angabe", 0.40), pdf.Spalte("Wert", 0.60)],
        zeilen=[
            ["Inventarnummer", daten.inventarnummer],
            ["Bezeichnung", daten.bezeichnung],
            ["Anschaffung", pdf.datum(daten.anschaffungsdatum)],
            ["Ausgeschieden am", pdf.datum(daten.buchungsdatum)],
            ["Grund", daten.grund_bezeichnung],
        ],
    )

    berechnung = pdf.Tabelle(
        titel="Ermittlung des Restbuchwerts",
        spalten=[pdf.Spalte("Position", 0.70), pdf.Spalte("Betrag", 0.30, rechts=True)],
        zeilen=[
            ["Anschaffungskosten (netto)", f"{pdf.betrag(daten.ak_netto)} €"],
            ["abzüglich AfA bis zum Ausscheiden", f"{pdf.betrag(daten.kumulierte_afa)} €"],
            ["Restbuchwert", f"{pdf.betrag(daten.restbuchwert)} €"],
        ],
        fett={2},
    )

    buchungssatz = pdf.Tabelle(
        titel="Buchungssatz",
        spalten=[
            pdf.Spalte("Soll", 0.10, rechts=True),
            pdf.Spalte("Haben", 0.10, rechts=True),
            pdf.Spalte("Konto", 0.55),
            pdf.Spalte("Betrag", 0.25, rechts=True),
        ],
        zeilen=[
            [
                daten.soll_konto,
                "",
                f"{daten.soll_bezeichnung} (Betriebsausgabe)",
                f"{pdf.betrag(daten.restbuchwert)} €",
            ],
            [
                "",
                daten.haben_konto,
                f"{daten.haben_bezeichnung} (Anlagekonto)",
                f"{pdf.betrag(daten.restbuchwert)} €",
            ],
        ],
    )

    return pdf.rendern(
        pdf.Auswertung(
            titel="Eigenbeleg — Abgang aus dem Anlagevermögen",
            mandant=daten.mandant_name,
            zeitraum=f"Wirtschaftsjahr {daten.jahr}",
            kopfangaben=[
                ("Vorgang", f"Ausscheiden eines Anlageguts ({daten.grund_bezeichnung})"),
                ("Rechtsgrundlage", "§ 4 Abs. 3 Satz 4 EStG"),
                ("Buchungsdatum", pdf.datum(daten.buchungsdatum)),
                ("Buchungstext", daten.buchungstext),
            ],
            tabellen=[anlagegut, berechnung, buchungssatz],
            hinweise=[
                "Selbst erzeugter Eigenbeleg nach § 146 AO / GoBD: Er dokumentiert "
                "die Ermittlung des Restbuchwerts, der beim Ausscheiden als "
                "Betriebsausgabe anzusetzen ist, und ist unveränderbar archiviert "
                "(SHA-256). Der Erlös bzw. Entnahmewert ist gesondert gebucht und "
                "hier nicht enthalten.",
                *daten.hinweise,
            ],
            unverifiziert_wegen=unverifiziert,
        ),
        erstellt_am=erstellt_am or _jetzt(),
    )

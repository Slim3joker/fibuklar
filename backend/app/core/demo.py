"""Sperren der oeffentlichen Demo (UMGEBUNG=demo).

WARUM ES DAS GIBT

Die Demo steht im offenen Netz, mit erfundenen Daten und einem Knopf, der ohne
Passwort anmeldet. Das ist nur vertretbar, wenn ein Besucher damit nichts
anstellen kann, was ueber das Ansehen und Ausprobieren der Buchhaltung
hinausgeht. Diese Datei sagt, was gesperrt ist — als reine Funktion, damit
sich jede Sperre einzeln testen laesst.

WAS GESPERRT IST

- Datei-Uploads (multipart): Belege, Bankdateien, E-Rechnungen. Ein offener
  Upload ist Speicherplatz und Angriffsflaeche fuer jeden, der vorbeikommt.
- Registrierung und 2FA-Einrichtung: In der Demo entstehen keine Konten.
- Die regulaere Anmeldung: In die Demo kommt man nur ueber den Direkteinstieg.
  So gibt es keine Passwortliste, die sich durchprobieren liesst.
- Die Agent-Schnittstelle: Sie ist fuer Maschinen mit Zugangsschluessel
  gedacht und hat in einer Vorfuehrung nichts verloren.

WAS NICHT GESPERRT IST

Buchen, Stornieren, Berichte, Auswertungen: Genau das soll man ausprobieren.
Die Demo-Daten werden nachts neu aufgesetzt (`app/wartung/demo_zuruecksetzen.py`).
"""
from __future__ import annotations

GESPERRTE_PFADE: tuple[str, ...] = (
    "/api/auth/registrieren",
    "/api/auth/2fa",
    "/api/auth/anmelden",
    "/api/agent",
)

MELDUNG = "In der Demo nicht verfügbar."


def demo_sperre(pfad: str, inhaltstyp: str | None) -> bool:
    """True, wenn die Anfrage in der Demo abzuweisen ist."""
    if pfad.startswith(GESPERRTE_PFADE):
        return True
    return bool(inhaltstyp) and inhaltstyp.lower().startswith("multipart/")

"""Konfiguration aus der Umgebung.

Keine Vorgabewerte fuer Geheimnisse: Fehlt ein Schluessel, startet die
Anwendung nicht. Ein stiller Rueckfall auf einen Standardwert waere die Art
Fehler, die man erst nach dem Datenleck bemerkt.
"""
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Einstellungen(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    datenbank_url: str = Field(alias="DATABASE_URL")

    minio_endpoint: str = Field(default="", alias="MINIO_ENDPOINT")
    minio_access_key: str = Field(default="", alias="MINIO_ACCESS_KEY")
    minio_secret_key: str = Field(default="", alias="MINIO_SECRET_KEY")
    minio_bucket: str = Field(default="fibuklar-belege", alias="MINIO_BUCKET")
    minio_secure: bool = Field(default=False, alias="MINIO_SECURE")

    feld_encryption_key: str = Field(default="", alias="FELD_ENCRYPTION_KEY")
    # Abgeloeste Feldschluessel, durch Komma getrennt, neuester zuerst. Sie
    # entschluesseln noch, verschluesseln aber nicht mehr — ohne sie waere
    # eine Rotation ein Alles-oder-nichts-Moment: In der Sekunde, in der der
    # neue Schluessel gesetzt ist, waere jedes Bestandsfeld unlesbar, bis das
    # Umschluesseln durchgelaufen ist. Mit ihnen laeuft die Anwendung
    # waehrenddessen weiter.
    #
    # Nach `app/wartung/schluessel_rotieren.py` sind sie leer zu raeumen: Ein
    # liegengebliebener Altschluessel ist ein zweiter Schluessel zu denselben
    # Daten, und ihn aufzubewahren macht die Rotation wirkungslos.
    feld_encryption_key_alt: str = Field(default="", alias="FELD_ENCRYPTION_KEY_ALT")
    session_secret: str = Field(default="", alias="SESSION_SECRET")

    # SECURITY.md §2, Entscheidung SITZUNG-04 in KORREKTUREN.md: Eine Anmeldung
    # hält einen Arbeitstag. Bis 12.10.2026 standen hier 30 Minuten und 12
    # Stunden; wer die Buchhaltung über den Tag verteilt macht, meldete sich
    # damit nach jeder Pause neu an, samt zweitem Faktor. Für ein öffentliches
    # Angebot lassen sich beide Werte über die Umgebung wieder enger stellen.
    session_idle_minuten: int = Field(default=24 * 60, alias="SESSION_IDLE_MINUTES")
    session_absolut_stunden: int = Field(default=24, alias="SESSION_ABSOLUTE_HOURS")

    # Sensible Aktionen verlangen eine Bestaetigung, die nicht aelter ist als dies
    reauth_gueltig_minuten: int = 15

    # Sperre nach wiederholten Fehlversuchen
    max_fehlversuche: int = 5
    sperre_minuten: int = 15

    umgebung: str = Field(default="entwicklung", alias="UMGEBUNG")

    # Direkteinstieg beim Entwickeln: die E-Mail-Adresse des Kontos, mit dem
    # sich die Anmeldeseite auf Knopfdruck anmeldet — ohne Passwort und ohne
    # zweiten Faktor.
    #
    # Es gibt sie, weil der Anmeldeweg beim Ausprobieren im Weg steht: zwei
    # Schritte, TOTP-Code vom Handy, und das bei jedem Neustart. Wer das
    # zwanzigmal am Tag macht, baut sich sonst eine Abkuerzung, die keiner
    # mehr zurueckbaut.
    #
    # Sie ist NICHT das Abschalten der Anmeldung. Der Weg selbst bleibt, wie
    # er ist; hier kommt nur eine zweite Tuer daneben, die es in einem
    # Produktionsbetrieb nicht gibt: `api/entwicklung.py` wird dort gar nicht
    # eingehaengt, `geheimnisse_pruefen` bricht den Start ab, wenn dieser Wert
    # trotzdem gesetzt ist, und `auth.direkt_anmelden` weist noch einmal ab.
    entwicklung_direktanmeldung: str = Field(
        default="", alias="ENTWICKLUNG_DIREKTANMELDUNG"
    )

    @property
    def ist_produktion(self) -> bool:
        return self.umgebung.lower() in {"produktion", "production", "prod"}

    @property
    def ist_demo(self) -> bool:
        """Die oeffentliche Vorfuehrung mit erfundenen Daten (UMGEBUNG=demo).

        Sie ist KEINE Produktion und nicht die Entwicklung: Der Direkteinstieg
        (ein Knopf statt Passwort und zweitem Faktor) gehoert zu ihr, weil es
        in der Demo nichts zu schuetzen gibt — und gerade deshalb darf sie nur
        an einer Datenbank starten, die als Wegwerf-Datenbank erkennbar ist
        (`geheimnisse_pruefen`). Die Sperren fuer Uploads, Registrierung und
        Agent-Zugang stehen in `app/core/demo.py`.
        """
        return self.umgebung.lower() == "demo"

    @property
    def feld_schluessel(self) -> list[str]:
        """Alle Feldschluessel, der aktuelle zuerst.

        Die Reihenfolge ist die Zusage an `sicherheit._fernet`: Verschluesselt
        wird immer mit dem ersten, entschluesselt mit jedem. Wer sie dreht,
        verschluesselt neue Daten mit einem abgeloesten Schluessel.
        """
        alt = [t.strip() for t in self.feld_encryption_key_alt.split(",")]
        return [s for s in [self.feld_encryption_key.strip(), *alt] if s]

    @field_validator("datenbank_url")
    @classmethod
    def _url_pruefen(cls, wert: str) -> str:
        if not wert:
            raise ValueError("DATABASE_URL fehlt")
        return wert

    def geheimnisse_pruefen(self) -> None:
        """Wird beim Start aufgerufen. In Produktion sind fehlende Geheimnisse
        ein Startabbruch, in der Entwicklung nur eine Warnung."""
        fehlend = [
            name
            for name, wert in (
                ("FELD_ENCRYPTION_KEY", self.feld_encryption_key),
                ("SESSION_SECRET", self.session_secret),
            )
            if not wert
        ]
        # Der Direkteinstieg ist eine Entwicklungshilfe. Stuende er in einer
        # produktiven Umgebung, waere die Anmeldung einen HTTP-Aufruf weit —
        # deshalb kein Ueberlesen und keine Warnung, sondern ein Startabbruch.
        if self.entwicklung_direktanmeldung and self.ist_produktion:
            raise RuntimeError(
                "ENTWICKLUNG_DIREKTANMELDUNG ist gesetzt, aber UMGEBUNG steht "
                f"auf '{self.umgebung}'. Dieser Direkteinstieg umgeht Passwort "
                "und zweiten Faktor und darf in Produktion nicht existieren. "
                "Entweder die Variable leeren oder UMGEBUNG richtigstellen."
            )

        # Die Demo ist die einzige Umgebung, in der der Direkteinstieg an ein
        # offenes Netz haengen darf. Dafuer zwei Bedingungen, beide als
        # Startabbruch: Die Datenbank traegt "demo" im Namen (eine Demo, die
        # versehentlich an der echten Buchfuehrung haengt, startet nicht), und
        # die Geheimnisse sind gesetzt (kein Rueckfall auf Entwicklungswerte).
        if self.ist_demo:
            datenbankname = self.datenbank_url.rsplit("/", 1)[-1].split("?", 1)[0]
            if "demo" not in datenbankname.lower():
                raise RuntimeError(
                    "UMGEBUNG=demo startet nur an einer Datenbank, deren Name "
                    f"'demo' enthaelt (gefunden: '{datenbankname}'). Die Demo "
                    "bietet einen Zugang ohne Passwort und darf nie an echten "
                    "Daten haengen."
                )
            if fehlend:
                raise RuntimeError(
                    "Fehlende Geheimnisse in der Demo: " + ", ".join(fehlend)
                )
            if not self.entwicklung_direktanmeldung:
                raise RuntimeError(
                    "UMGEBUNG=demo braucht ENTWICKLUNG_DIREKTANMELDUNG: Es ist "
                    "der einzige Weg in die Demo."
                )

        if fehlend and self.ist_produktion:
            raise RuntimeError(
                "Fehlende Geheimnisse in Produktion: " + ", ".join(fehlend)
            )
        if fehlend:
            import warnings

            warnings.warn(
                "Ohne " + ", ".join(fehlend) + " laeuft nur die Entwicklung. "
                "Erzeugen: python -c \"from cryptography.fernet import Fernet; "
                'print(Fernet.generate_key().decode())"',
                stacklevel=2,
            )


@lru_cache
def einstellungen() -> Einstellungen:
    return Einstellungen()  # type: ignore[call-arg]

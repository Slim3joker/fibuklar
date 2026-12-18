# Backend-Abbild fuer FibuKlar
#
# Python 3.12 wie in der Spezifikation festgelegt — nicht die neueste Version.
# Bei einer Buchhaltung zaehlt, dass die eingesetzten Bibliotheken erprobt sind,
# nicht dass die Laufzeit die aktuellste ist.
FROM python:3.12-slim

# Systemabhaengigkeiten. Bewusst schlank gehalten: jedes zusaetzliche Paket
# ist auch eine zusaetzliche Angriffsflaeche, die gepflegt werden will.
#
# Hier steht ausser libpq5 nichts, und das ist kein Zufall: Die PDF-Ausgabe
# laeuft ueber ReportLab, ein reines Python-Rad. WeasyPrint — im Plan
# vorgesehen — braeuchte an dieser Stelle Pango, Cairo, GDK-Pixbuf,
# fontconfig und eine Schriftfamilie. Begruendung in docs/KORREKTUREN.md
# unter PDF-01.
#
# tesseract-ocr liest Fotos und Scans (services/beleg_ocr.py), mit den
# Sprachdaten fuer Deutsch; Englisch bringt das Grundpaket mit. Fehlt das
# Programm, laeuft die Anwendung weiter und liest solche Belege nur nicht.
# KORREKTUREN.md, OCR-01.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 curl \
       tesseract-ocr tesseract-ocr-deu \
    && rm -rf /var/lib/apt/lists/*

# Nicht als root laufen. Wer den Prozess uebernimmt, soll nicht auch gleich
# den Container besitzen.
RUN useradd --create-home --uid 10001 fibuklar

WORKDIR /app

# Erst nur die Abhaengigkeitsliste kopieren: Solange sie sich nicht aendert,
# nutzt Docker beim naechsten Bau die zwischengespeicherte Schicht.
COPY pyproject.toml ./

# EINE Liste, nicht zwei. Hier stand frueher die Liste noch einmal von Hand
# abgeschrieben — und sie war auseinandergelaufen, in beide Richtungen:
#
#   reportlab stand in pyproject.toml und NICHT hier. app/services/pdf.py
#   importiert reportlab auf Modulebene, berichte.py importiert pdf,
#   api/anlagen.py importiert berichte, main.py bindet den Router ein. Das
#   Abbild konnte seit dem 01.09.2026 seine eigene Anwendung nicht mehr
#   importieren: `uvicorn app.main:app` endete mit ModuleNotFoundError.
#
#   lxml, pypdf und email-validator standen hier und NICHT in pyproject.toml.
#   Ein frisches `pip install -e ".[dev]"` lieferte also eine Umgebung, in der
#   die E-Rechnung nicht laeuft.
#
# Der Commit, der reportlab eingefuehrt hat, HAT diese Datei angefasst — aber
# nur den Kommentar ueber die apt-Pakete, mit der richtigen Begruendung, dass
# ReportLab kein Pango braucht. Die pip-Liste darunter blieb stehen. Die Datei
# sah behandelt aus; behandelt war die falsche Haelfte.
#
# tomllib ist seit Python 3.11 in der Standardbibliothek — kein zusaetzliches
# Paket noetig, und das Auslesen laeuft vor dem ersten pip install.
RUN pip install --no-cache-dir --upgrade pip \
    && python -c "import tomllib; d=tomllib.load(open('pyproject.toml','rb')); \
print('\n'.join(d['project']['dependencies']))" > /tmp/anforderungen.txt \
    && cat /tmp/anforderungen.txt \
    && pip install --no-cache-dir -r /tmp/anforderungen.txt

COPY --chown=fibuklar:fibuklar app ./app
COPY --chown=fibuklar:fibuklar alembic ./alembic
COPY --chown=fibuklar:fibuklar alembic.ini ./

USER fibuklar

EXPOSE 8400

# Die Betriebsanzeige dient auch dem Container als Lebenszeichen. Ohne
# Healthcheck merkt niemand, wenn der Prozess zwar laeuft, aber nicht mehr
# antwortet.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8400/api/gesundheit || exit 1

# Kein --reload: das ist ein Entwicklungswerkzeug und laedt bei jeder
# Dateiaenderung neu.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8400"]

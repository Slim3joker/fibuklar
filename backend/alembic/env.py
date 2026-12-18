"""Alembic-Umgebung.

Die Datenbank-URL kommt bewusst aus der Umgebung und nicht aus alembic.ini —
sonst landet frueher oder spaeter ein Produktions-Passwort im Repository.
"""
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# .env laden, falls vorhanden — ohne zusaetzliche Abhaengigkeit
_env_pfad = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
if os.path.exists(_env_pfad):
    with open(_env_pfad, encoding="utf-8") as fh:
        for zeile in fh:
            zeile = zeile.strip()
            if not zeile or zeile.startswith("#") or "=" not in zeile:
                continue
            schluessel, wert = zeile.split("=", 1)
            os.environ.setdefault(schluessel.strip(), wert.strip())

# B-08: Migrationen laufen als EIGENTUEMER, die Anwendung nicht. Seit die
# Anwendung ohne Tabelleneigentum verbindet, wuerde `DATABASE_URL` hier zu
# „must be owner of table ..." fuehren. Der Rueckfall auf DATABASE_URL
# bleibt, damit eine Installation ohne getrennte Benutzer weiter laeuft.
_url = os.environ.get("DATABASE_URL_EIGENTUEMER") or os.environ.get("DATABASE_URL")
if not _url:
    raise RuntimeError(
        "DATABASE_URL_EIGENTUEMER oder DATABASE_URL fehlt. "
        "backend/.env.example nach backend/.env kopieren und ausfuellen."
    )
config.set_main_option("sqlalchemy.url", _url)

# MVP0 nutzt handgeschriebene Migrations, kein autogenerate.
# Deshalb bewusst kein target_metadata: autogenerate soll gar nicht erst
# verfuehrerisch sein. Eine Fibu-Datenbank vertraegt keine geratene Migration.
target_metadata = None


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from alembic import context

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Do NOT import app.db during offline --sql generation unless needed, because app.db
# eagerly connects to DATABASE_URL at import time. Resolve URL safely here.
def _get_url() -> str:
    explicit = config.get_main_option("sqlalchemy.url")
    if explicit:
        return explicit
    raw = os.getenv("ALEMBIC_DATABASE_URL") or os.getenv("DATABASE_URL") or ""
    if raw:
        if raw.startswith("postgres://"):
            raw = raw.replace("postgres://", "postgresql+psycopg2://", 1)
        elif raw.startswith("postgresql://") and not raw.startswith("postgresql+"):
            raw = raw.replace("postgresql://", "postgresql+psycopg2://", 1)
        return raw
    # Fallback PostgreSQL URL for offline --sql DDL rendering
    return "postgresql+psycopg2://localhost/maitred_dev"


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (--sql generation without live DB connection)."""
    url = _get_url()
    context.configure(
        url=url,
        target_metadata=None,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _get_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

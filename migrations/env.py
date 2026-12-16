"""
Alembic async environment configuration for TRACE-TEL.

Reads DATABASE_URL from environment (populated from .env by pydantic-settings).
Supports both online (direct migration run) and offline (SQL script generation) modes.
"""
from logging.config import fileConfig
import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config
from sqlalchemy.engine import Connection

from app.config import settings
from app.db.base import _make_async_url

# Alembic Config object — provides access to values in alembic.ini
config = context.config

# Interpret the config file for logging
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# ---------------------------------------------------------------------------
# SQLAlchemy MetaData for 'autogenerate' support.
# Import the declarative Base once models are defined in Sub-Task 2.
# ---------------------------------------------------------------------------
try:
    from app.db.base import Base  # type: ignore[import]
    target_metadata = Base.metadata
except ImportError:
    # Models not yet defined (Sub-Task 1 — scaffold only)
    target_metadata = None

# ---------------------------------------------------------------------------
# Use the same validated database configuration as the FastAPI application.
# ---------------------------------------------------------------------------
config.set_main_option(
    "sqlalchemy.url",
    _make_async_url(
        settings.MIGRATION_DATABASE_URL or settings.DATABASE_URL
    ).replace("%", "%%"),
)


def run_migrations_offline() -> None:
    """
    Run migrations in 'offline' mode.
    Configures the context with just a URL and not an Engine.
    Calls to context.execute() emit the SQL to the script output.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """
    Run migrations online using the same async driver as the application.
    """
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

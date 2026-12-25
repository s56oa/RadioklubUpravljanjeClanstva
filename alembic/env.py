from logging.config import fileConfig

from alembic import context

# Uvozi engine in metadata iz aplikacije
from app.database import engine, DATABASE_URL
from app.models import Base  # noqa: F401 – zagotovi registracijo vseh modelov

config = context.config

# Samo pri zagonu iz ukazne vrstice: znotraj aplikacije bi fileConfig odstranil njen dnevnik
# (data/app.log) in izklopil vse obstoječe loggerje.
if config.config_file_name is not None and not config.attributes.get("znotraj_aplikacije"):
    fileConfig(config.config_file_name)

# Nastavi URL iz aplikacijske konfiguracije
config.set_main_option("sqlalchemy.url", DATABASE_URL)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Zaženi migracije brez aktivne DB povezave (offline način)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Zaženi migracije z aktivno DB povezavo (online način)."""
    with engine.connect() as connection:
        # Med migracijami (batch_alter_table = kopiranje tabel) morajo biti tuji ključi izklopljeni.
        # Neposredno prek DBAPI povezave, da SQLAlchemy ne odpre implicitne transakcije
        # (ta bi preprečila Alembicov begin_transaction() in commit ob koncu).
        if connection.dialect.name == "sqlite":
            connection.connection.execute("PRAGMA foreign_keys=OFF")
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()
        if connection.dialect.name == "sqlite":
            # Povezava se vrne v pool aplikacije – povrni uveljavljanje tujih ključev
            connection.connection.execute("PRAGMA foreign_keys=ON")


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

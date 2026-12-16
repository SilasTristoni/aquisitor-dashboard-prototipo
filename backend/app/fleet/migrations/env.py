from alembic import context
from app.core.database import engine

with engine.connect() as connection:
    if connection.dialect.name != "postgresql":
        raise RuntimeError("Use a dedicated PostgreSQL database for the server")
    context.configure(connection=connection, version_table="fleet_version")
    with context.begin_transaction():
        context.run_migrations()

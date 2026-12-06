import os

from alembic import context
from sqlalchemy import create_engine


def run_migrations():
    engine = create_engine(os.environ["MIGRATION_DATABASE_URL"], pool_pre_ping=True)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run_migrations()

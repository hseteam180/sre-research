from alembic import context

from database import Base, Database

database = Database()
with database.engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
database.engine.dispose()

from alembic import context
from database import db

with db.begin() as conn:
    context.configure(connection=conn)
    context.run_migrations()

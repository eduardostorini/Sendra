"""Initial Sendra schema.

Revision ID: 0001
"""
from alembic import op
from app.extensions import db
import app.models  # noqa: F401

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


# Flask also registers models from later revisions before Alembic runs.
initial_tables = [
    db.metadata.tables[name] for name in (
        "contacts", "tags", "contact_tags", "contact_activities", "contact_notes",
        "contact_imports", "contact_import_errors", "contact_exports",
        "contact_saved_views", "contact_preferences", "background_jobs",
    )
]


def upgrade():
    db.metadata.create_all(bind=op.get_bind(), tables=initial_tables)


def downgrade():
    db.metadata.drop_all(bind=op.get_bind(), tables=initial_tables)

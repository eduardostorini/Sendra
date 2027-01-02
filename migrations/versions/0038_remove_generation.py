"""Retire generation jobs and preferences."""
from alembic import op
from importlib import import_module

revision = "0038"
down_revision = "0037"


def upgrade():
    op.execute("DROP TABLE IF EXISTS ai_jobs")
    op.execute("DROP TABLE IF EXISTS ai_preferences")


def downgrade():
    import_module("migrations.versions.0037_ai").upgrade()

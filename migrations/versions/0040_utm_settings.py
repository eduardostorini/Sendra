"""Workspace UTM preferences."""
from alembic import op
import sqlalchemy as sa

revision = "0040"
down_revision = "0039"


def upgrade():
    op.create_table("utm_settings", sa.Column("workspace_id", sa.String(36), primary_key=True),
                    sa.Column("config", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("utm_settings")

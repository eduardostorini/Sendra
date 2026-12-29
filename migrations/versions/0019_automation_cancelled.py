"""Preserve cancelled automations and their execution history."""
from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"


def upgrade():
    op.add_column("automations", sa.Column("cancelled_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("automations", "cancelled_at")

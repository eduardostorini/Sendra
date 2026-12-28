"""Shared time zone for the drip schedule and sender quotas."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    settings = op.create_table(
        "drip_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("timezone", sa.String(80), nullable=False),
    )
    op.bulk_insert(settings, [{"id": 1, "timezone": "America/Sao_Paulo"}])


def downgrade():
    op.drop_table("drip_settings")

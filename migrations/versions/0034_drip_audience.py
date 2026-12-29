"""Persist drip inclusion and exclusion lists, preserving single-list sequences."""
from alembic import op
import sqlalchemy as sa

revision = "0034"
down_revision = "0033"


def upgrade():
    op.add_column("drip_sequences", sa.Column("audience", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("drip_sequences", "audience")

"""Tracking domain verification results."""
from alembic import op
import sqlalchemy as sa

revision = "0025"
down_revision = "0024"


def upgrade():
    op.create_table("tracking_domains",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("domain", sa.String(253), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.UniqueConstraint("workspace_id", "domain", name="uq_tracking_workspace_domain"))
    op.create_index("ix_tracking_domains_domain", "tracking_domains", ["domain"])


def downgrade():
    op.drop_table("tracking_domains")

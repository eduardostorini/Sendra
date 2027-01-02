"""Optional per-batch campaign delivery intervals."""
from alembic import op
import sqlalchemy as sa

revision = "0039"
down_revision = "0038"


def upgrade():
    op.create_table("campaign_paces",
        sa.Column("batch", sa.String(36), primary_key=True),
        sa.Column("campaign_id", sa.Integer, sa.ForeignKey("email_drafts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("per_minute", sa.Integer, nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_table("campaign_paces")

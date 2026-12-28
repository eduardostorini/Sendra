"""Track delivery once per campaign and contact."""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("campaign_deliveries"):
        return
    op.create_table(
        "campaign_deliveries",
        sa.Column("campaign_id", sa.Integer(), sa.ForeignKey("email_drafts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("address", sa.String(320), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("batch", sa.String(36), nullable=False, index=True),
    )


def downgrade():
    op.drop_table("campaign_deliveries")

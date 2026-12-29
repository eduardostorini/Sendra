"""Sender-specific delivery settings and sequence tracking."""
from alembic import op
import sqlalchemy as sa

revision = "0022"
down_revision = "0021"


def upgrade():
    op.add_column("drip_accounts", sa.Column("mail_settings", sa.JSON(), nullable=False, server_default="{}"))
    op.add_column("drip_accounts", sa.Column("next_send", sa.DateTime(timezone=True)))
    op.create_table("drip_messages",
        sa.Column("token", sa.String(32), primary_key=True),
        sa.Column("sequence_id", sa.Integer(), sa.ForeignKey("drip_sequences.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("links", sa.JSON(), nullable=False),
        sa.Column("opened", sa.Boolean(), nullable=False),
        sa.Column("clicked", sa.Boolean(), nullable=False))


def downgrade():
    op.drop_table("drip_messages")
    op.drop_column("drip_accounts", "next_send")
    op.drop_column("drip_accounts", "mail_settings")

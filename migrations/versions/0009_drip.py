"""Daily email sequences and per-contact progress."""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("drip_accounts"):
        op.create_table(
            "drip_accounts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("address", sa.String(320), nullable=False),
            sa.Column("sender", sa.String(180), nullable=False),
            sa.Column("daily_limit", sa.Integer(), nullable=False),
            sa.Column("day", sa.Date()),
            sa.Column("used", sa.Integer(), nullable=False),
        )
    if not inspector.has_table("drip_sequences"):
        op.create_table(
            "drip_sequences",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("list_id", sa.Integer(), nullable=False),
            sa.Column("steps", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
        )
    if not inspector.has_table("drip_enrollments"):
        op.create_table(
            "drip_enrollments",
            sa.Column("sequence_id", sa.Integer(), sa.ForeignKey("drip_sequences.id"), primary_key=True),
            sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("address", sa.String(320), nullable=False),
            sa.Column("step", sa.Integer(), nullable=False),
            sa.Column("due", sa.Date(), nullable=False, index=True),
            sa.Column("status", sa.String(16), nullable=False),
        )


def downgrade():
    op.drop_table("drip_enrollments")
    op.drop_table("drip_sequences")
    op.drop_table("drip_accounts")

"""Automatic automation checks and per-contact progress."""
from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"


def upgrade():
    op.add_column("automations", sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("automations", sa.Column("activated_at", sa.DateTime(timezone=True)))
    op.add_column("automations", sa.Column("checked_at", sa.DateTime(timezone=True)))
    op.create_table("automation_runs",
        sa.Column("automation_id", sa.Integer(), sa.ForeignKey("automations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("node_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_automation_due", "automation_runs", ["automation_id", "status", "due_at"])


def downgrade():
    op.drop_table("automation_runs")
    op.drop_column("automations", "checked_at")
    op.drop_column("automations", "activated_at")
    op.drop_column("automations", "enabled")

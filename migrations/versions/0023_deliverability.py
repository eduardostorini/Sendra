"""Workspace deliverability history and delivery telemetry."""
from alembic import op
import sqlalchemy as sa

revision = "0023"
down_revision = "0022"


def table(name, *columns):
    op.create_table("delivery_" + name,
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("workspace_id", sa.String(36), nullable=False, index=True),
        sa.Column("created", sa.DateTime(), nullable=False), *columns)


def upgrade():
    table("monitor", sa.Column("config", sa.JSON(), nullable=False), sa.Column("last_run", sa.DateTime()),
          sa.Column("paused", sa.Boolean(), nullable=False), sa.UniqueConstraint("workspace_id"))
    table("assets", sa.Column("kind", sa.String(12), nullable=False),
          sa.Column("name", sa.String(253), nullable=False), sa.Column("options", sa.JSON(), nullable=False),
          sa.Column("result", sa.JSON(), nullable=False), sa.Column("checked", sa.DateTime()),
          sa.UniqueConstraint("workspace_id", "kind", "name"))
    table("runs", sa.Column("status", sa.String(20), nullable=False), sa.Column("total", sa.Integer(), nullable=False),
          sa.Column("done", sa.Integer(), nullable=False), sa.Column("log", sa.JSON(), nullable=False),
          sa.Column("results", sa.JSON(), nullable=False), sa.Column("finished", sa.DateTime()))
    table("records", sa.Column("kind", sa.String(24), nullable=False),
          sa.Column("subject", sa.String(320), nullable=False), sa.Column("data", sa.JSON(), nullable=False),
          sa.Column("active", sa.Boolean(), nullable=False))
    op.create_index("ix_delivery_history", "delivery_records", ["workspace_id", "kind", "created"])
    table("outcomes", sa.Column("token", sa.String(64), nullable=False, unique=True),
          sa.Column("domain", sa.String(253), nullable=False), sa.Column("server", sa.String(253), nullable=False),
          sa.Column("provider", sa.String(160), nullable=False), sa.Column("campaign", sa.String(240), nullable=False),
          sa.Column("ip", sa.String(45)), sa.Column("state", sa.String(20), nullable=False),
          sa.Column("reason", sa.String(160)), sa.Column("response", sa.Text()),
          sa.Column("complaint", sa.Boolean(), nullable=False))
    op.create_index("ix_delivery_filters", "delivery_outcomes", ["workspace_id", "created", "domain", "server"])


def downgrade():
    for name in ("outcomes", "records", "runs", "assets", "monitor"):
        op.drop_table("delivery_" + name)

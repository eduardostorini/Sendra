"""Scheduling controls, worker timestamps and administrative history."""
from alembic import op
import sqlalchemy as sa

revision = "0027"
down_revision = "0026"


def upgrade():
    for table in ("campaign_deliveries", "drip_enrollments"):
        for field in ("scheduled_at", "queued_at", "started_at", "finished_at"):
            op.add_column(table, sa.Column(field, sa.DateTime(timezone=True)))
        op.add_column(table, sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
        op.add_column(table, sa.Column("last_error", sa.String(160)))
        op.create_index("ix_" + table + "_schedule", table, ["status", "scheduled_at"])
        op.create_index("ix_" + table + "_finished", table, ["finished_at"])
        op.create_index("ix_" + table + "_address", table, ["address"])
    op.add_column("drip_enrollments", sa.Column("event_token", sa.String(32)))
    op.create_index("ix_drip_enrollments_event_token", "drip_enrollments", ["event_token"])
    op.create_table("queue_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("campaign", sa.Integer, nullable=False),
        sa.Column("recipient", sa.String(36)),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("message", sa.String(600), nullable=False),
        sa.Column("stamp", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_queue_history","queue_events",["workspace_id","id"])
    op.create_index("ix_queue_job","queue_events",["workspace_id","kind","campaign","recipient"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        op.execute("CREATE INDEX ix_queue_contact_search ON contacts USING gin (lower(email) gin_trgm_ops)")
        for table in ("campaign_deliveries", "drip_enrollments"):
            op.execute(f"CREATE INDEX ix_{table}_search ON {table} USING gin (lower(address) gin_trgm_ops)")
        op.execute("""UPDATE campaign_deliveries SET scheduled_at=now(), queued_at=now()
                      WHERE status IN ('Queued','Paused') AND scheduled_at IS NULL""")
        op.execute("""UPDATE campaign_deliveries AS d SET finished_at=o.created AT TIME ZONE 'UTC',
                   attempts=1 FROM delivery_outcomes o WHERE o.token=d.token AND d.status IN ('Sent','Failed')""")


def downgrade():
    op.drop_table("queue_events")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_queue_contact_search", table_name="contacts")
        for table in ("campaign_deliveries", "drip_enrollments"):
            op.drop_index("ix_"+table+"_search", table_name=table)
    op.drop_index("ix_drip_enrollments_event_token", table_name="drip_enrollments")
    op.drop_column("drip_enrollments", "event_token")
    for table in ("campaign_deliveries", "drip_enrollments"):
        for suffix in ("schedule","finished","address"):
            op.drop_index("ix_"+table+"_"+suffix, table_name=table)
        for field in ("scheduled_at","queued_at","started_at","finished_at","attempts","last_error"):
            op.drop_column(table, field)

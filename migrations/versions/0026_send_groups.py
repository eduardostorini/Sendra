"""Deduplicate campaign delivery addresses within each send group."""
from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"


def upgrade():
    op.create_table("send_groups",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.UniqueConstraint("workspace_id", "name", name="uq_send_group_name"))
    for table in ("email_drafts", "campaign_deliveries"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("send_group_id", sa.Integer, nullable=True))
            batch.create_foreign_key("fk_" + table + "_send_group", "send_groups", ["send_group_id"], ["id"])
    op.create_index("ix_email_drafts_send_group_id", "email_drafts", ["send_group_id"])
    op.execute("""CREATE UNIQUE INDEX uq_group_recipient
        ON campaign_deliveries (send_group_id, lower(trim(address)))
        WHERE send_group_id IS NOT NULL AND status NOT IN ('Failed', 'Cancelled')""")


def downgrade():
    op.drop_index("uq_group_recipient", table_name="campaign_deliveries")
    op.drop_index("ix_email_drafts_send_group_id", table_name="email_drafts")
    for table in ("campaign_deliveries", "email_drafts"):
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint("fk_" + table + "_send_group", type_="foreignkey")
            batch.drop_column("send_group_id")
    op.drop_table("send_groups")

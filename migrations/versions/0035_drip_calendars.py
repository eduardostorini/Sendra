"""Workspace calendars and persisted drip pacing."""
from alembic import op
import sqlalchemy as sa

revision = "0035"
down_revision = "0034"


def upgrade():
    op.create_table("drip_calendars",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("windows", sa.JSON(), nullable=False),
        sa.UniqueConstraint("workspace_id", "name", name="uq_drip_calendar_name"))
    with op.batch_alter_table("drip_sequences") as batch:
        batch.add_column(sa.Column("calendar_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("next_slot", sa.DateTime(timezone=True), nullable=True))
        batch.create_foreign_key("fk_drip_calendar", "drip_calendars", ["calendar_id"], ["id"])


def downgrade():
    with op.batch_alter_table("drip_sequences") as batch:
        batch.drop_constraint("fk_drip_calendar", type_="foreignkey")
        batch.drop_column("next_slot")
        batch.drop_column("calendar_id")
    op.drop_table("drip_calendars")

"""Store visual automation drafts."""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("automations"):
        op.create_table(
            "automations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("workspace_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("graph", sa.JSON(), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
        )


def downgrade():
    op.drop_table("automations")

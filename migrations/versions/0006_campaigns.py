"""Separate campaign drafts from standalone emails."""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    # Version 0004 creates tables from the current models on fresh installations.
    if "is_campaign" not in {col["name"] for col in sa.inspect(op.get_bind()).get_columns("email_drafts")}:
        op.add_column("email_drafts", sa.Column("is_campaign", sa.Boolean(), nullable=False,
                                                server_default=sa.false()))


def downgrade():
    op.drop_column("email_drafts", "is_campaign")

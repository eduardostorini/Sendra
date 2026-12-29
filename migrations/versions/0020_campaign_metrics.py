"""Campaign cancellation and unique recipient events."""
from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"


def upgrade():
    # Revision 0004 uses the current EmailDraft model on a fresh installation.
    columns = sa.inspect(op.get_bind()).get_columns("email_drafts")
    if not any(column["name"] == "cancelled" for column in columns):
        op.add_column("email_drafts", sa.Column("cancelled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("campaign_deliveries", sa.Column("token", sa.String(32)))
    op.create_index("ix_campaign_token", "campaign_deliveries", ["token"], unique=True)
    op.add_column("campaign_deliveries", sa.Column("links", sa.JSON()))
    for field in ("opened", "clicked", "replied", "bounced"):
        op.add_column("campaign_deliveries", sa.Column(field, sa.Boolean()))


def downgrade():
    op.drop_index("ix_campaign_token", table_name="campaign_deliveries")
    for field in ("opened", "clicked", "replied", "bounced", "links", "token"):
        op.drop_column("campaign_deliveries", field)
    op.drop_column("email_drafts", "cancelled")

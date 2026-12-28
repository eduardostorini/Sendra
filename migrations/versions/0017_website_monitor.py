"""Public website keys, browser associations and page views."""
from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"


def upgrade():
    op.create_table("websites",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("token", sa.String(36), unique=True, nullable=False))
    op.create_table("website_visitors",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("websites.workspace_id", ondelete="CASCADE"), nullable=False),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id", ondelete="SET NULL")))
    op.create_table("website_views",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("websites.workspace_id", ondelete="CASCADE"), nullable=False),
        sa.Column("visitor_id", sa.String(64), sa.ForeignKey("website_visitors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id", ondelete="SET NULL")),
        sa.Column("url", sa.String(1500), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("visible", sa.Boolean(), nullable=False))
    op.create_index("ix_website_views_visitor_id", "website_views", ["visitor_id"])
    op.create_index("ix_views_workspace_created", "website_views", ["workspace_id", "created_at"])
    op.create_index("ix_views_workspace_seen", "website_views", ["workspace_id", "last_seen"])


def downgrade():
    op.drop_table("website_views")
    op.drop_table("website_visitors")
    op.drop_table("websites")

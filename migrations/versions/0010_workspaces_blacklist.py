"""Workspaces and global email suppression list."""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    # Revision 0001 creates current model tables on fresh installations.
    from app.modules.contacts.models import GlobalSuppression, Workspace
    bind = op.get_bind()
    Workspace.__table__.create(bind, checkfirst=True)
    GlobalSuppression.__table__.create(bind, checkfirst=True)
    columns = sa.inspect(bind).get_columns("contact_imports")
    if not any(column["name"] == "blacklisted" for column in columns):
        op.add_column("contact_imports", sa.Column("blacklisted", sa.Integer(), nullable=False, server_default="0"))
    op.execute("INSERT INTO workspaces (id, name, created_at) VALUES ('default', 'Acme Workspace', CURRENT_TIMESTAMP)")


def downgrade():
    op.drop_column("contact_imports", "blacklisted")
    op.drop_index("ix_global_suppressions_value", table_name="global_suppressions")
    op.drop_table("global_suppressions")
    op.drop_table("workspaces")

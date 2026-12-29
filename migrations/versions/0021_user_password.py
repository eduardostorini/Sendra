"""Keep existing directory records while accepting password registrations."""
from alembic import op
import sqlalchemy as sa

revision = "0021"
down_revision = "0020"


def upgrade():
    op.add_column("account_users", sa.Column("password_hash", sa.String(255)))


def downgrade():
    op.drop_column("account_users", "password_hash")

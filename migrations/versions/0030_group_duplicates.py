"""Count duplicate addresses excluded from confirmed send group batches."""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"


def upgrade():
    op.add_column("send_groups", sa.Column("duplicates_avoided", sa.BigInteger(),
                                           nullable=False, server_default="0"))


def downgrade():
    op.drop_column("send_groups", "duplicates_avoided")

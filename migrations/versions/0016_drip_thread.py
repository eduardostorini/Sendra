"""Remember the last delivered message per drip recipient."""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"


def upgrade():
    op.add_column("drip_enrollments", sa.Column("thread", sa.JSON()))


def downgrade():
    op.drop_column("drip_enrollments", "thread")

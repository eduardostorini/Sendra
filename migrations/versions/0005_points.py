"""Scoring rules and contact threshold history."""

from alembic import op

from app.modules.points.models import PointEntry, PointRule, PointRun, PointTrigger

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

tables = (PointRule.__table__, PointTrigger.__table__, PointEntry.__table__, PointRun.__table__)


def upgrade():
    for table in tables:
        table.create(bind=op.get_bind(), checkfirst=True)


def downgrade():
    for table in reversed(tables):
        table.drop(bind=op.get_bind(), checkfirst=True)

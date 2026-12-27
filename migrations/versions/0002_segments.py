"""Add contact segments and membership.

Revision ID: 0002
"""
from alembic import op
from app.modules.segments.models import Membership, Segment, SegmentAttributes

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    # The initial migration creates current metadata on fresh installations.
    for model in (Segment, Membership, SegmentAttributes):
        model.__table__.create(bind=op.get_bind(), checkfirst=True)


def downgrade():
    for model in (SegmentAttributes, Membership, Segment):
        model.__table__.drop(bind=op.get_bind(), checkfirst=True)

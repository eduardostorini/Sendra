"""Prospeo API settings, operations, attribution and expiring staging."""

from alembic import op
from app.prospecting.models import TABLES

revision = "0029"
down_revision = "0028"


def upgrade():
    for model in TABLES:
        model.__table__.create(bind=op.get_bind())


def downgrade():
    for model in reversed(TABLES):
        model.__table__.drop(bind=op.get_bind())

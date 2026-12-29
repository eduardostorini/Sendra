"""Workspace pressure settings, durable reservations and decision history."""
from alembic import op
from app.saturation import Policy, Profile, Event

revision = "0028"
down_revision = "0027"


def upgrade():
    for model in (Policy, Profile, Event):
        model.__table__.create(bind=op.get_bind())


def downgrade():
    for model in (Event, Profile, Policy):
        model.__table__.drop(bind=op.get_bind())

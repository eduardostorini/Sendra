"""Keep tracking preferences on each sent drip email."""
from alembic import op
import sqlalchemy as sa

revision = "0036"
down_revision = "0035"


def upgrade():
    for name in ("track_opens", "track_clicks"):
        op.add_column("drip_messages", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    for name in ("track_clicks", "track_opens"):
        op.drop_column("drip_messages", name)

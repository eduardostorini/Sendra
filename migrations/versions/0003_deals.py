"""Add pipelines, deals, contact associations and deal history."""
from alembic import op

from app.modules.deals.models import Deal, DealEvent, Pipeline, Stage, deal_contacts

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

tables = (Pipeline.__table__, Stage.__table__, Deal.__table__, deal_contacts, DealEvent.__table__)


def upgrade():
    for table in tables:
        table.create(bind=op.get_bind(), checkfirst=True)
    # Start with an empty board. Each workspace can customize its own stages.
    conn = op.get_bind()
    pipeline = conn.scalar(Pipeline.__table__.insert().values(
        name="Sales pipeline", workspace_id="default", currency="USD"
    ).returning(Pipeline.id))
    conn.execute(Stage.__table__.insert(), [
        dict(pipeline_id=pipeline, position=i, name=name, outcome=outcome)
        for i, (name, outcome) in enumerate([
            ("Qualified", "open"), ("Discovery", "open"), ("Proposal", "open"),
            ("Closed won", "won"), ("Closed lost", "lost")
        ])
    ])


def downgrade():
    for table in reversed(tables):
        table.drop(bind=op.get_bind(), checkfirst=True)

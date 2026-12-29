"""Reconcile lifecycle for existing unsubscribed contacts."""
from alembic import op

revision = "0024"
down_revision = "0023"


def upgrade():
    op.execute("""
        UPDATE contacts SET lifecycle_status = 'Inactive'
        WHERE subscription_status IN ('Unsubscribed', 'Manually Unsubscribed')
          AND lifecycle_status <> 'Inactive'
    """)


def downgrade():
    # Previous stages cannot be inferred from an unsubscribe.
    pass

"""Save email designs, message options and attachments."""

from alembic import op
from app.modules.emails.models import EmailAttachment, EmailDraft

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    for table in (EmailDraft.__table__, EmailAttachment.__table__):
        table.create(bind=op.get_bind(), checkfirst=True)


def downgrade():
    for table in (EmailAttachment.__table__, EmailDraft.__table__):
        table.drop(bind=op.get_bind(), checkfirst=True)

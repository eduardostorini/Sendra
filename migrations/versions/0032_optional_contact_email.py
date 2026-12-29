"""Allow contacts without an email and retain MapLeads identity."""
from alembic import op
import sqlalchemy as sa

revision = "0032"
down_revision = "0031"


def upgrade():
    op.alter_column("contacts", "email", existing_type=sa.String(320), nullable=True)
    op.create_table("maplead_contacts",
        sa.Column("workspace_id", sa.String(36), primary_key=True),
        sa.Column("identity", sa.String(64), primary_key=True),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False))
    op.create_index("ix_maplead_contacts_contact_id", "maplead_contacts", ["contact_id"])


def downgrade():
    if op.get_bind().scalar(sa.text("select exists(select 1 from contacts where email is null)")):
        raise RuntimeError("Complete missing contact email addresses before downgrading.")
    op.drop_table("maplead_contacts")
    op.alter_column("contacts", "email", existing_type=sa.String(320), nullable=False)

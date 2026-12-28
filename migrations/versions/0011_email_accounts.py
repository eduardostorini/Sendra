"""Shared senders and a fixed sender for each saved sequence."""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not any(c["name"] == "is_default" for c in inspector.get_columns("drip_accounts")):
        op.add_column("drip_accounts", sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()))
        op.execute("UPDATE drip_accounts SET is_default = TRUE WHERE id = 1")
        op.create_index("uq_default_sender", "drip_accounts", ["is_default"], unique=True,
                        postgresql_where=sa.text("is_default IS TRUE"), sqlite_where=sa.text("is_default IS TRUE"))
        op.create_index("uq_drip_accounts_address", "drip_accounts", ["address"], unique=True)
        # Older versions assigned id=1 explicitly, bypassing the serial sequence.
        if bind.dialect.name == "postgresql":
            op.execute("""SELECT setval(pg_get_serial_sequence('drip_accounts','id'),
                        COALESCE(MAX(id), 1), COUNT(*) > 0) FROM drip_accounts""")
    if not any(c["name"] == "account_id" for c in inspector.get_columns("drip_sequences")):
        with op.batch_alter_table("drip_sequences") as batch:
            batch.add_column(sa.Column("account_id", sa.Integer()))
            batch.create_foreign_key("fk_drip_sequences_account_id_drip_accounts", "drip_accounts", ["account_id"], ["id"])
        op.execute("UPDATE drip_sequences SET account_id = (SELECT id FROM drip_accounts WHERE is_default)")


def downgrade():
    with op.batch_alter_table("drip_sequences") as batch:
        batch.drop_constraint("fk_drip_sequences_account_id_drip_accounts", type_="foreignkey")
        batch.drop_column("account_id")
    op.drop_index("uq_default_sender", table_name="drip_accounts")
    op.drop_index("uq_drip_accounts_address", table_name="drip_accounts")
    op.drop_column("drip_accounts", "is_default")

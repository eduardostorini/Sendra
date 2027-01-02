"""Local AI preferences and private generation checkpoints."""
from alembic import op
import sqlalchemy as sa

revision = "0037"
down_revision = "0036"


def upgrade():
    op.create_table("ai_preferences",sa.Column("id",sa.Integer,primary_key=True),
                    sa.Column("options",sa.JSON,nullable=False))
    op.create_table("ai_jobs",
        sa.Column("id",sa.String(36),primary_key=True),
        sa.Column("workspace_id",sa.String(36),nullable=False,index=True),
        sa.Column("owner",sa.Integer,nullable=False),
        sa.Column("kind",sa.String(24),nullable=False),
        sa.Column("status",sa.String(24),nullable=False),
        sa.Column("stage",sa.String(200)),sa.Column("model",sa.String(128)),
        *(sa.Column(key,sa.Float) for key in ("created","updated","started","elapsed")),
        *(sa.Column(key,sa.Integer) for key in ("tokens","percent","campaign","attempt")),
        sa.Column("data",sa.JSON),sa.Column("result",sa.JSON),
        sa.Column("fingerprint",sa.String(64),unique=True))


def downgrade():
    op.drop_table("ai_jobs")
    op.drop_table("ai_preferences")

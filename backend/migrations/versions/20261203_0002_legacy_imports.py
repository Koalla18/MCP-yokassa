"""Record committed SQLite imports so retries cannot replay financial history."""

from alembic import op
import sqlalchemy as sa

revision = "0002_legacy_imports"
down_revision = "0001_initial_pg"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "legacy_imports",
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("digest", sa.String(64), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("legacy_imports")

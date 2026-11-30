"""Store approved character references per project and visual style."""

import sqlalchemy as sa
from alembic import op

revision = "20261130_0032"
down_revision = "20261124_0031"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "character_style_references",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("character_id", sa.Uuid(), primary_key=True),
        sa.Column("style_key", sa.String(128), primary_key=True),
        sa.Column("source_asset_uri", sa.Text(), nullable=False),
        sa.Column("reference_uri", sa.Text(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["project_id", "character_id"], ["project_characters.project_id", "project_characters.character_id"],
            ondelete="CASCADE",
        ),
    )


def downgrade():
    op.drop_table("character_style_references")

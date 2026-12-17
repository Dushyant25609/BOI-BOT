"""Add Gmail OAuth token storage.

Revision ID: 0003_gmail_oauth
Revises: 0002_tasks
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_gmail_oauth"
down_revision = "0002_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gmail_oauth_tokens",
        sa.Column("provider", sa.String(length=32), primary_key=True, nullable=False),
        sa.Column("account_email", sa.String(length=320), nullable=True),
        sa.Column("refresh_token", sa.Text(), nullable=False),
        sa.Column("access_token", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scopes", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("gmail_oauth_tokens")

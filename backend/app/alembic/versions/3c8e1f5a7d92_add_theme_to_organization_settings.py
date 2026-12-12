"""add theme to organization settings

Revision ID: 3c8e1f5a7d92
Revises: b7d2f4a91c03
Create Date: 2026-12-12 00:00:00.000000

"""

import json

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c8e1f5a7d92"
down_revision: str = "b7d2f4a91c03"
branch_labels = None
depends_on = None

# Frozen defaults — do not reference live model constants.
_FROZEN_THEME_DEFAULT = {
    "mode": "default",
    "value": {"primary": None, "secondary": None, "accent": None, "dark": None},
}


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE organization_settings
            SET settings = settings
                || jsonb_build_object('theme', CAST(:theme AS JSONB))
                || jsonb_build_object('version', 7)
            """
        ).bindparams(theme=json.dumps(_FROZEN_THEME_DEFAULT))
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE organization_settings
        SET settings = (settings - 'theme')
            || jsonb_build_object('version', 6)
        """
    )

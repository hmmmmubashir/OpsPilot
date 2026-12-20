"""add raw_file_size_bytes to documents

Revision ID: d0a954e15158
Revises: e4ce93d1ff68
Create Date: 2026-12-20 21:28:42.828627
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'd0a954e15158'
down_revision: str | Sequence[str] | None = 'e4ce93d1ff68'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply migration changes."""
    op.add_column('documents', sa.Column('raw_file_size_bytes', sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        'non_negative_raw_file_size',
        'documents',
        'raw_file_size_bytes IS NULL OR raw_file_size_bytes >= 0',
    )


def downgrade() -> None:
    """Revert migration changes."""
    op.drop_constraint('non_negative_raw_file_size', 'documents', type_='check')
    op.drop_column('documents', 'raw_file_size_bytes')

"""Say why a table value is unchecked: table_values.unchecked_reasons.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-30

An empty array means that the printed page proves every part of the value. Rows that exist
already were written without this check, but no released code has stored any.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "table_values",
        sa.Column("unchecked_reasons", ARRAY(sa.Text), nullable=False, server_default="{}"),
    )
    # A NULL in the array is contained in nothing, so <@ rejects it too.
    op.create_check_constraint(
        "ck_table_values_unchecked_reasons",
        "table_values",
        "unchecked_reasons <@ ARRAY['row', 'column', 'section', 'unit', 'sign', 'duplicate',"
        " 'no_text_layer']::text[]",
    )
    # A reference is no amount, and an unparsed value has nothing to check.
    op.create_check_constraint(
        "ck_table_values_unchecked_only_if_read",
        "table_values",
        "cardinality(unchecked_reasons) = 0 OR value_kind IN ('number', 'dash', 'not_available')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_table_values_unchecked_only_if_read", "table_values", type_="check")
    op.drop_constraint("ck_table_values_unchecked_reasons", "table_values", type_="check")
    op.drop_column("table_values", "unchecked_reasons")

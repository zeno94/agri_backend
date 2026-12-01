"""inventory adjustment approval status

Revision ID: 0010_adjustment_approval
Revises: 0009_returns
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_adjustment_approval"
down_revision: str | None = "0009_returns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _status_check_name() -> str | None:
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        return bind.execute(
            sa.text(
                "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'inventory_adjustments' "
                "AND CONSTRAINT_TYPE = 'CHECK' AND CONSTRAINT_NAME LIKE '%status%' "
                "LIMIT 1"
            )
        ).scalar()

    inspector = sa.inspect(bind)
    for constraint in inspector.get_check_constraints("inventory_adjustments"):
        name = constraint.get("name") or ""
        sqltext = constraint.get("sqltext") or ""
        if "status" in name.lower() or "status" in sqltext.lower():
            return name or None
    return None


def _replace_check(expression: str) -> None:
    existing = _status_check_name()
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        if existing:
            op.execute(f"ALTER TABLE inventory_adjustments DROP CHECK `{existing}`")
        op.execute(
            "ALTER TABLE inventory_adjustments ADD CONSTRAINT "
            "ck_inventory_adjustments_status "
            f"CHECK ({expression})"
        )
        return

    if existing:
        op.drop_constraint(existing, "inventory_adjustments", type_="check")
    op.create_check_constraint(
        "ck_inventory_adjustments_status",
        "inventory_adjustments",
        expression,
    )


def upgrade() -> None:
    _replace_check("status IN ('pending', 'posted', 'voided')")


def downgrade() -> None:
    _replace_check("status IN ('posted', 'voided')")

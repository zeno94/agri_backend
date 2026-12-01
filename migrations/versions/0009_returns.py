"""sale and purchase returns

Revision ID: 0009_returns
Revises: 0008_inventory_v2
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_returns"
down_revision: str | None = "0008_inventory_v2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _bigint_pk() -> sa.BigInteger:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "sale_returns",
        sa.Column("id", _bigint_pk(), autoincrement=True, nullable=False),
        sa.Column("return_no", sa.String(length=32), nullable=False),
        sa.Column("sale_order_id", _bigint_pk(), nullable=False),
        sa.Column("customer_id", _bigint_pk(), nullable=False),
        sa.Column("biz_date", sa.Date(), nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("total_cost", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="posted"),
        sa.Column("operator_id", _bigint_pk(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("remark", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('posted', 'voided')", name="ck_sale_returns_status"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("return_no"),
    )
    op.create_index("ix_sale_returns_return_no", "sale_returns", ["return_no"])
    op.create_index("ix_sale_returns_order", "sale_returns", ["sale_order_id"])
    op.create_index("ix_sale_returns_biz_date", "sale_returns", ["biz_date"])
    op.create_index("ix_sale_returns_customer_id", "sale_returns", ["customer_id"])

    op.create_table(
        "sale_return_items",
        sa.Column("id", _bigint_pk(), autoincrement=True, nullable=False),
        sa.Column("return_id", _bigint_pk(), nullable=False),
        sa.Column("sale_item_id", _bigint_pk(), nullable=False),
        sa.Column("part_id", _bigint_pk(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("cost_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_sale_return_items_quantity_positive"),
        sa.CheckConstraint("price >= 0", name="ck_sale_return_items_price_non_negative"),
        sa.CheckConstraint("cost_price >= 0", name="ck_sale_return_items_cost_price_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sale_return_items_return", "sale_return_items", ["return_id"])
    op.create_index("ix_sale_return_items_sale_item", "sale_return_items", ["sale_item_id"])
    op.create_index("ix_sale_return_items_part_id", "sale_return_items", ["part_id"])

    op.create_table(
        "purchase_returns",
        sa.Column("id", _bigint_pk(), autoincrement=True, nullable=False),
        sa.Column("return_no", sa.String(length=32), nullable=False),
        sa.Column("purchase_order_id", _bigint_pk(), nullable=False),
        sa.Column("supplier_id", _bigint_pk(), nullable=False),
        sa.Column("biz_date", sa.Date(), nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="posted"),
        sa.Column("operator_id", _bigint_pk(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("remark", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('posted', 'voided')", name="ck_purchase_returns_status"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("return_no"),
    )
    op.create_index("ix_purchase_returns_return_no", "purchase_returns", ["return_no"])
    op.create_index("ix_purchase_returns_order", "purchase_returns", ["purchase_order_id"])
    op.create_index("ix_purchase_returns_biz_date", "purchase_returns", ["biz_date"])
    op.create_index("ix_purchase_returns_supplier_id", "purchase_returns", ["supplier_id"])

    op.create_table(
        "purchase_return_items",
        sa.Column("id", _bigint_pk(), autoincrement=True, nullable=False),
        sa.Column("return_id", _bigint_pk(), nullable=False),
        sa.Column("purchase_item_id", _bigint_pk(), nullable=False),
        sa.Column("part_id", _bigint_pk(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_purchase_return_items_quantity_positive"),
        sa.CheckConstraint("price >= 0", name="ck_purchase_return_items_price_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_purchase_return_items_return", "purchase_return_items", ["return_id"])
    op.create_index("ix_purchase_return_items_purchase_item", "purchase_return_items", ["purchase_item_id"])
    op.create_index("ix_purchase_return_items_part_id", "purchase_return_items", ["part_id"])


def downgrade() -> None:
    op.drop_table("purchase_return_items")
    op.drop_table("purchase_returns")
    op.drop_table("sale_return_items")
    op.drop_table("sale_returns")

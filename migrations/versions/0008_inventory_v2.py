"""inventory v2 foundation

Revision ID: 0008_inventory_v2
Revises: 0007_drop_foreign_keys
Create Date: 2026-12-01

V2 底层改造：
- 配件增加移动平均成本与启用状态；
- 采购/销售增加业务日期，销售明细增加成本快照；
- 新建统一库存流水 inventory_movements；
- 新建库存调整单 inventory_adjustments / items。

旧 inventory_logs 保留为历史数据，不再由业务代码写入。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_inventory_v2"
down_revision: str | None = "0007_drop_foreign_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _bigint_pk() -> sa.BigInteger:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    with op.batch_alter_table("parts") as batch:
        batch.add_column(
            sa.Column("avg_cost", sa.Numeric(12, 2), nullable=False, server_default="0.00")
        )
        batch.add_column(
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1"))
        )
        batch.create_check_constraint("avg_cost_non_negative", "avg_cost >= 0")
        batch.create_index("ix_parts_is_active", ["is_active"])

    with op.batch_alter_table("purchase_orders") as batch:
        batch.add_column(sa.Column("biz_date", sa.Date(), nullable=True))
        batch.create_index("ix_purchase_orders_biz_date", ["biz_date"])

    with op.batch_alter_table("sale_orders") as batch:
        batch.add_column(sa.Column("biz_date", sa.Date(), nullable=True))
        batch.create_index("ix_sale_orders_biz_date", ["biz_date"])

    with op.batch_alter_table("sale_items") as batch:
        batch.add_column(
            sa.Column("cost_price", sa.Numeric(12, 2), nullable=False, server_default="0.00")
        )
        batch.create_check_constraint("cost_price_non_negative", "cost_price >= 0")

    op.create_table(
        "inventory_adjustments",
        sa.Column("id", _bigint_pk(), autoincrement=True, nullable=False),
        sa.Column("adjustment_no", sa.String(length=32), nullable=False),
        sa.Column("type", sa.String(length=20), nullable=False),
        sa.Column("biz_date", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="posted"),
        sa.Column("operator_id", _bigint_pk(), nullable=False),
        sa.Column("approved_by", _bigint_pk(), nullable=True),
        sa.Column("total_amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("remark", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "type IN ('opening', 'count_gain', 'count_loss', 'damage', 'other')",
            name="ck_inventory_adjustments_type",
        ),
        sa.CheckConstraint(
            "status IN ('posted', 'voided')",
            name="ck_inventory_adjustments_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("adjustment_no"),
    )
    op.create_index("ix_inventory_adjustments_adjustment_no", "inventory_adjustments", ["adjustment_no"])
    op.create_index("ix_inventory_adjustments_type", "inventory_adjustments", ["type"])
    op.create_index("ix_inventory_adjustments_biz_date", "inventory_adjustments", ["biz_date"])
    op.create_index("ix_inventory_adjustments_operator", "inventory_adjustments", ["operator_id", "created_at"])

    op.create_table(
        "inventory_adjustment_items",
        sa.Column("id", _bigint_pk(), autoincrement=True, nullable=False),
        sa.Column("adjustment_id", _bigint_pk(), nullable=False),
        sa.Column("part_id", _bigint_pk(), nullable=False),
        sa.Column("change_qty", sa.Integer(), nullable=False),
        sa.Column("unit_cost", sa.Numeric(12, 2), nullable=False, server_default="0.00"),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("before_stock", sa.Integer(), nullable=False),
        sa.Column("after_stock", sa.Integer(), nullable=False),
        sa.Column("remark", sa.String(length=255), nullable=True),
        sa.CheckConstraint("change_qty <> 0", name="ck_inventory_adjustment_items_change_qty_non_zero"),
        sa.CheckConstraint("unit_cost >= 0", name="ck_inventory_adjustment_items_unit_cost_non_negative"),
        sa.CheckConstraint("before_stock >= 0", name="ck_inventory_adjustment_items_before_stock_non_negative"),
        sa.CheckConstraint("after_stock >= 0", name="ck_inventory_adjustment_items_after_stock_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_inventory_adjustment_items_adjustment",
        "inventory_adjustment_items",
        ["adjustment_id"],
    )
    op.create_index(
        "ix_inventory_adjustment_items_part",
        "inventory_adjustment_items",
        ["part_id"],
    )

    op.create_table(
        "inventory_movements",
        sa.Column("id", _bigint_pk(), autoincrement=True, nullable=False),
        sa.Column("part_id", _bigint_pk(), nullable=False),
        sa.Column("change_qty", sa.Integer(), nullable=False),
        sa.Column("before_stock", sa.Integer(), nullable=False),
        sa.Column("after_stock", sa.Integer(), nullable=False),
        sa.Column("unit_cost", sa.Numeric(12, 2), nullable=False, server_default="0.00"),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False, server_default="0.00"),
        sa.Column("source_type", sa.String(length=20), nullable=False),
        sa.Column("source_id", _bigint_pk(), nullable=True),
        sa.Column("source_no", sa.String(length=32), nullable=True),
        sa.Column("operator_id", _bigint_pk(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("remark", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("change_qty <> 0", name="ck_inventory_movements_change_qty_non_zero"),
        sa.CheckConstraint("before_stock >= 0", name="ck_inventory_movements_before_stock_non_negative"),
        sa.CheckConstraint("after_stock >= 0", name="ck_inventory_movements_after_stock_non_negative"),
        sa.CheckConstraint("unit_cost >= 0", name="ck_inventory_movements_unit_cost_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_inventory_movements_part_id", "inventory_movements", ["part_id"])
    op.create_index("ix_inventory_movements_part_occurred", "inventory_movements", ["part_id", "occurred_at"])
    op.create_index("ix_inventory_movements_source", "inventory_movements", ["source_type", "source_id"])
    op.create_index("ix_inventory_movements_occurred", "inventory_movements", ["occurred_at"])
    op.create_index("ix_inventory_movements_source_type", "inventory_movements", ["source_type"])
    op.create_index("ix_inventory_movements_operator_id", "inventory_movements", ["operator_id"])

    # 历史数据回填：参考进货价作为初始移动平均成本；销售成本按当前参考价估算。
    op.execute("UPDATE parts SET avg_cost = purchase_price")
    op.execute(
        "UPDATE sale_items SET cost_price = "
        "(SELECT purchase_price FROM parts WHERE parts.id = sale_items.part_id)"
    )

    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        op.execute(
            "UPDATE purchase_orders SET biz_date = DATE(DATE_ADD(created_at, INTERVAL 8 HOUR))"
        )
        op.execute(
            "UPDATE sale_orders SET biz_date = DATE(DATE_ADD(created_at, INTERVAL 8 HOUR))"
        )
    else:
        op.execute("UPDATE purchase_orders SET biz_date = DATE(created_at)")
        op.execute("UPDATE sale_orders SET biz_date = DATE(created_at)")


def downgrade() -> None:
    op.drop_table("inventory_movements")
    op.drop_table("inventory_adjustment_items")
    op.drop_table("inventory_adjustments")

    with op.batch_alter_table("sale_items") as batch:
        batch.drop_check_constraint("cost_price_non_negative")
        batch.drop_column("cost_price")

    with op.batch_alter_table("sale_orders") as batch:
        batch.drop_index("ix_sale_orders_biz_date")
        batch.drop_column("biz_date")

    with op.batch_alter_table("purchase_orders") as batch:
        batch.drop_index("ix_purchase_orders_biz_date")
        batch.drop_column("biz_date")

    with op.batch_alter_table("parts") as batch:
        batch.drop_index("ix_parts_is_active")
        batch.drop_check_constraint("avg_cost_non_negative")
        batch.drop_column("is_active")
        batch.drop_column("avg_cost")

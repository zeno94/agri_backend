"""V2 库存模型：统一变动流水、库存调整单。

设计约定：
- 所有库存变化都写 `inventory_movements`，方向由 `change_qty` 的正负表达；
- `source_type` + `source_id` 指向来源单据（采购/销售/调整/退货）；
- `inventory_adjustments` 承载期初、盘盈、盘亏、损坏等非采购/非销售变动；
- 旧 `inventory_logs` 仅保留历史数据，不再由业务代码写入。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, big_int_pk, utcnow

if TYPE_CHECKING:
    from app.models.part import Part
    from app.models.user import User


class InventoryMovement(Base):
    """统一库存变动流水（append-only）。

    `amount` 为带符号金额 = change_qty × unit_cost：
    - 采购/期初/盘盈为正；
    - 销售/盘亏/损坏为负。
    报表需要销售额/毛利时，应使用销售单与 sale_items.cost_price，不直接用本表的金额。
    """

    __tablename__ = "inventory_movements"
    __table_args__ = (
        CheckConstraint("change_qty <> 0", name="change_qty_non_zero"),
        CheckConstraint("before_stock >= 0", name="before_stock_non_negative"),
        CheckConstraint("after_stock >= 0", name="after_stock_non_negative"),
        CheckConstraint("unit_cost >= 0", name="unit_cost_non_negative"),
        Index("ix_inventory_movements_part_occurred", "part_id", "occurred_at"),
        Index("ix_inventory_movements_source", "source_type", "source_id"),
        Index("ix_inventory_movements_occurred", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(big_int_pk(), primary_key=True, autoincrement=True)
    part_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False, index=True)
    change_qty: Mapped[int] = mapped_column(Integer, nullable=False, comment="带符号数量：入正出负")
    before_stock: Mapped[int] = mapped_column(Integer, nullable=False)
    after_stock: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    source_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    source_id: Mapped[int | None] = mapped_column(big_int_pk(), nullable=True)
    source_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    operator_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.now()
    )

    part: Mapped[Part] = relationship(
        "Part",
        primaryjoin="foreign(InventoryMovement.part_id) == Part.id",
        lazy="joined",
    )
    operator: Mapped[User] = relationship(
        "User",
        primaryjoin="foreign(InventoryMovement.operator_id) == User.id",
        lazy="joined",
    )


class InventoryAdjustment(TimestampMixin, Base):
    """库存调整单：期初、盘盈、盘亏、损坏等。"""

    __tablename__ = "inventory_adjustments"
    __table_args__ = (
        CheckConstraint(
            "type IN ('opening', 'count_gain', 'count_loss', 'damage', 'other')",
            name="type",
        ),
        CheckConstraint("status IN ('pending', 'posted', 'voided')", name="status"),
        Index("ix_inventory_adjustments_biz_date", "biz_date"),
        Index("ix_inventory_adjustments_operator", "operator_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(big_int_pk(), primary_key=True, autoincrement=True)
    adjustment_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    biz_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="posted", server_default="posted")
    operator_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False, index=True)
    approved_by: Mapped[int | None] = mapped_column(big_int_pk(), nullable=True)
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)

    items: Mapped[list[InventoryAdjustmentItem]] = relationship(
        "InventoryAdjustmentItem",
        primaryjoin="InventoryAdjustment.id == foreign(InventoryAdjustmentItem.adjustment_id)",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="InventoryAdjustmentItem.id",
    )


class InventoryAdjustmentItem(Base):
    """库存调整明细；before/after 为过账时快照。"""

    __tablename__ = "inventory_adjustment_items"
    __table_args__ = (
        CheckConstraint("change_qty <> 0", name="change_qty_non_zero"),
        CheckConstraint("unit_cost >= 0", name="unit_cost_non_negative"),
        CheckConstraint("before_stock >= 0", name="before_stock_non_negative"),
        CheckConstraint("after_stock >= 0", name="after_stock_non_negative"),
        Index("ix_inventory_adjustment_items_adjustment", "adjustment_id"),
        Index("ix_inventory_adjustment_items_part", "part_id"),
    )

    id: Mapped[int] = mapped_column(big_int_pk(), primary_key=True, autoincrement=True)
    adjustment_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    part_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    change_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    before_stock: Mapped[int] = mapped_column(Integer, nullable=False)
    after_stock: Mapped[int] = mapped_column(Integer, nullable=False)
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)

    adjustment: Mapped[InventoryAdjustment] = relationship(
        "InventoryAdjustment",
        primaryjoin="foreign(InventoryAdjustmentItem.adjustment_id) == InventoryAdjustment.id",
        back_populates="items",
    )
    part: Mapped[Part] = relationship(
        "Part",
        primaryjoin="foreign(InventoryAdjustmentItem.part_id) == Part.id",
        lazy="joined",
    )

"""V2 退货单：销售退货 / 采购退货。

退货是独立单据，不直接修改原销售/采购单；库存变动写 inventory_movements，
source_type 分别为 sale_return / purchase_return。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Date, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, big_int_pk

if TYPE_CHECKING:
    from app.models.part import Part


class SaleReturn(TimestampMixin, Base):
    __tablename__ = "sale_returns"
    __table_args__ = (
        CheckConstraint("status IN ('posted', 'voided')", name="status"),
        Index("ix_sale_returns_order", "sale_order_id"),
        Index("ix_sale_returns_biz_date", "biz_date"),
    )

    id: Mapped[int] = mapped_column(big_int_pk(), primary_key=True, autoincrement=True)
    return_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    sale_order_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    customer_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False, index=True)
    biz_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    total_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="posted", server_default="posted")
    operator_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)

    items: Mapped[list[SaleReturnItem]] = relationship(
        "SaleReturnItem",
        primaryjoin="SaleReturn.id == foreign(SaleReturnItem.return_id)",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="SaleReturnItem.id",
    )


class SaleReturnItem(Base):
    __tablename__ = "sale_return_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("price >= 0", name="price_non_negative"),
        CheckConstraint("cost_price >= 0", name="cost_price_non_negative"),
        Index("ix_sale_return_items_return", "return_id"),
        Index("ix_sale_return_items_sale_item", "sale_item_id"),
    )

    id: Mapped[int] = mapped_column(big_int_pk(), primary_key=True, autoincrement=True)
    return_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    sale_item_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    part_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    cost_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    return_order: Mapped[SaleReturn] = relationship(
        "SaleReturn",
        primaryjoin="foreign(SaleReturnItem.return_id) == SaleReturn.id",
        back_populates="items",
    )
    part: Mapped[Part] = relationship(
        "Part",
        primaryjoin="foreign(SaleReturnItem.part_id) == Part.id",
        lazy="joined",
    )


class PurchaseReturn(TimestampMixin, Base):
    __tablename__ = "purchase_returns"
    __table_args__ = (
        CheckConstraint("status IN ('posted', 'voided')", name="status"),
        Index("ix_purchase_returns_order", "purchase_order_id"),
        Index("ix_purchase_returns_biz_date", "biz_date"),
    )

    id: Mapped[int] = mapped_column(big_int_pk(), primary_key=True, autoincrement=True)
    return_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    purchase_order_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    supplier_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False, index=True)
    biz_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="posted", server_default="posted")
    operator_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)

    items: Mapped[list[PurchaseReturnItem]] = relationship(
        "PurchaseReturnItem",
        primaryjoin="PurchaseReturn.id == foreign(PurchaseReturnItem.return_id)",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="PurchaseReturnItem.id",
    )


class PurchaseReturnItem(Base):
    __tablename__ = "purchase_return_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("price >= 0", name="price_non_negative"),
        Index("ix_purchase_return_items_return", "return_id"),
        Index("ix_purchase_return_items_purchase_item", "purchase_item_id"),
    )

    id: Mapped[int] = mapped_column(big_int_pk(), primary_key=True, autoincrement=True)
    return_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    purchase_item_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    part_id: Mapped[int] = mapped_column(big_int_pk(), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    return_order: Mapped[PurchaseReturn] = relationship(
        "PurchaseReturn",
        primaryjoin="foreign(PurchaseReturnItem.return_id) == PurchaseReturn.id",
        back_populates="items",
    )
    part: Mapped[Part] = relationship(
        "Part",
        primaryjoin="foreign(PurchaseReturnItem.part_id) == Part.id",
        lazy="joined",
    )

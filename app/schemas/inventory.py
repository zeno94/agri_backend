"""库存流水与库存调整 Schema。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from app.models.enums import AdjustmentStatus, AdjustmentType, ChangeType
from app.schemas.common import UTCDateTime


class InventoryLogOut(BaseModel):
    """旧库存流水（仅历史数据展示）。"""

    id: int
    part_id: int
    part_name: str
    change_type: ChangeType
    change_qty: int = Field(..., description="带符号变动数量：入库为正、出库为负")
    before_stock: int
    after_stock: int
    operator_id: int
    operator_name: str
    remark: str | None = None
    created_at: UTCDateTime


class InventoryMovementOut(BaseModel):
    """V2 统一库存流水。"""

    id: int
    part_id: int
    part_name: str
    change_qty: int
    before_stock: int
    after_stock: int
    unit_cost: Decimal
    amount: Decimal
    source_type: str
    source_id: int | None = None
    source_no: str | None = None
    operator_id: int
    operator_name: str
    occurred_at: UTCDateTime
    remark: str | None = None


class InventoryAdjustmentItemIn(BaseModel):
    part_id: int = Field(..., gt=0)
    change_qty: int = Field(..., description="正数盘盈/期初，负数盘亏/损坏")
    unit_cost: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    remark: str | None = Field(default=None, max_length=255)


class InventoryAdjustmentCreate(BaseModel):
    type: AdjustmentType
    biz_date: date
    reason: str = Field(..., min_length=1, max_length=255)
    remark: str | None = Field(default=None, max_length=255)
    items: list[InventoryAdjustmentItemIn] = Field(..., min_length=1, max_length=200)


class InventoryAdjustmentItemOut(BaseModel):
    id: int
    part_id: int
    part_name: str
    change_qty: int
    unit_cost: Decimal
    amount: Decimal
    before_stock: int
    after_stock: int
    remark: str | None = None


class InventoryAdjustmentOut(BaseModel):
    id: int
    adjustment_no: str
    type: AdjustmentType
    biz_date: date
    reason: str
    status: AdjustmentStatus
    operator_id: int
    operator_name: str
    approved_by: int | None = None
    total_amount: Decimal
    remark: str | None = None
    created_at: UTCDateTime
    items: list[InventoryAdjustmentItemOut]


class ReturnRecordOut(BaseModel):
    """库存管理页的退货记录（销售退货 / 采购退货统一展示）。"""

    kind: str
    id: int
    return_no: str
    order_no: str
    partner_name: str
    biz_date: date
    total_amount: Decimal
    item_count: int
    operator_name: str
    created_at: UTCDateTime

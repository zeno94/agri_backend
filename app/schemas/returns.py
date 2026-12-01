"""销售退货 / 采购退货 Schema。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from app.schemas.common import UTCDateTime


class SaleReturnItemIn(BaseModel):
    sale_item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class SaleReturnCreate(BaseModel):
    biz_date: date | None = None
    reason: str = Field(..., min_length=1, max_length=255)
    remark: str | None = Field(default=None, max_length=255)
    items: list[SaleReturnItemIn] = Field(..., min_length=1, max_length=100)


class SaleReturnItemOut(BaseModel):
    id: int
    sale_item_id: int
    part_id: int
    part_name: str
    quantity: int
    price: Decimal
    cost_price: Decimal
    amount: Decimal


class SaleReturnOut(BaseModel):
    id: int
    return_no: str
    sale_order_id: int
    customer_id: int
    biz_date: date
    total_amount: Decimal
    total_cost: Decimal
    status: str
    operator_id: int
    reason: str
    remark: str | None = None
    created_at: UTCDateTime
    items: list[SaleReturnItemOut]


class PurchaseReturnItemIn(BaseModel):
    purchase_item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class PurchaseReturnCreate(BaseModel):
    biz_date: date | None = None
    reason: str = Field(..., min_length=1, max_length=255)
    remark: str | None = Field(default=None, max_length=255)
    items: list[PurchaseReturnItemIn] = Field(..., min_length=1, max_length=100)


class PurchaseReturnItemOut(BaseModel):
    id: int
    purchase_item_id: int
    part_id: int
    part_name: str
    quantity: int
    price: Decimal
    amount: Decimal


class PurchaseReturnOut(BaseModel):
    id: int
    return_no: str
    purchase_order_id: int
    supplier_id: int
    biz_date: date
    total_amount: Decimal
    status: str
    operator_id: int
    reason: str
    remark: str | None = None
    created_at: UTCDateTime
    items: list[PurchaseReturnItemOut]

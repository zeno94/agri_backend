"""CSV 导出接口。"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from app.api.deps import CurrentUser, DbSession, require_any_module, require_module
from app.crud import inventory as crud_inventory
from app.crud import order as crud_order
from app.services import returns as returns_service

router = APIRouter(prefix="/exports", tags=["导出"])


def _safe(value) -> str:
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _csv_response(header: list[str], rows: Iterable[list], filename: str) -> StreamingResponse:
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_safe(value) for value in row])
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/sales", summary="导出销售单 CSV", dependencies=[Depends(require_module("sales"))])
async def export_sales(
    db: DbSession,
    _current_user: CurrentUser,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    customer_id: Annotated[int | None, Query(gt=0)] = None,
    keyword: Annotated[str | None, Query(max_length=32)] = None,
) -> StreamingResponse:
    rows, _total, _amount = await crud_order.list_sale_orders(
        db,
        page=1,
        size=100_000,
        start_date=start_date,
        end_date=end_date,
        customer_id=customer_id,
        keyword=keyword,
    )
    return _csv_response(
        ["销售单号", "业务日期", "客户", "销售金额", "状态", "件数", "操作人", "备注", "创建时间"],
        (
            [
                order.order_no,
                order.biz_date,
                order.customer.name if order.customer else "",
                order.total_amount,
                order.status,
                sum(item.quantity for item in order.items),
                order.operator.username if order.operator else "",
                order.remark,
                order.created_at,
            ]
            for order in rows
        ),
        "sales.csv",
    )


@router.get("/purchases", summary="导出采购单 CSV", dependencies=[Depends(require_module("purchase"))])
async def export_purchases(
    db: DbSession,
    _current_user: CurrentUser,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    supplier_id: Annotated[int | None, Query(gt=0)] = None,
    keyword: Annotated[str | None, Query(max_length=32)] = None,
) -> StreamingResponse:
    rows, _total, _amount = await crud_order.list_purchase_orders(
        db,
        page=1,
        size=100_000,
        start_date=start_date,
        end_date=end_date,
        supplier_id=supplier_id,
        keyword=keyword,
    )
    return _csv_response(
        ["采购单号", "业务日期", "供应商", "采购金额", "状态", "件数", "操作人", "备注", "创建时间"],
        (
            [
                order.order_no,
                order.biz_date,
                order.supplier.name if order.supplier else "",
                order.total_amount,
                order.status,
                sum(item.quantity for item in order.items),
                order.operator.username if order.operator else "",
                order.remark,
                order.created_at,
            ]
            for order in rows
        ),
        "purchases.csv",
    )


@router.get(
    "/inventory-movements",
    summary="导出库存流水 CSV",
    dependencies=[Depends(require_any_module(["parts", "warning"]))],
)
async def export_inventory_movements(
    db: DbSession,
    _current_user: CurrentUser,
    part_id: Annotated[int | None, Query(gt=0)] = None,
    source_type: Annotated[str | None, Query(max_length=20)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> StreamingResponse:
    rows, _total = await crud_inventory.list_movements(
        db,
        page=1,
        size=100_000,
        part_id=part_id,
        source_type=source_type,
        start_date=start_date,
        end_date=end_date,
    )
    return _csv_response(
        ["时间", "配件", "变动数量", "变动前", "变动后", "单位成本", "金额", "来源", "来源单号", "操作人", "备注"],
        (
            [
                row.occurred_at,
                row.part.name if row.part else "",
                row.change_qty,
                row.before_stock,
                row.after_stock,
                row.unit_cost,
                row.amount,
                row.source_type,
                row.source_no,
                row.operator.username if row.operator else "",
                row.remark,
            ]
            for row in rows
        ),
        "inventory_movements.csv",
    )


@router.get(
    "/returns",
    summary="导出退货记录 CSV",
    dependencies=[Depends(require_any_module(["parts", "warning"]))],
)
async def export_returns(
    db: DbSession,
    _current_user: CurrentUser,
    kind: Annotated[str | None, Query()] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> StreamingResponse:
    items, _total = await returns_service.list_returns(
        db,
        page=1,
        size=100_000,
        kind=kind,
        start_date=start_date,
        end_date=end_date,
    )
    return _csv_response(
        ["类型", "退货单号", "原单号", "往来单位", "业务日期", "金额", "明细数", "操作人"],
        (
            [
                "销售退货" if item.kind == "sale" else "采购退货",
                item.return_no,
                item.order_no,
                item.partner_name,
                item.biz_date,
                item.total_amount,
                item.item_count,
                item.operator_name,
            ]
            for item in items
        ),
        "returns.csv",
    )

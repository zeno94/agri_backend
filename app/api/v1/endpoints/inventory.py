"""库存流水与库存调整接口。"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import CurrentBoss, CurrentUser, DbSession, require_any_module, require_module
from app.models.enums import AdjustmentType, ChangeType
from app.schemas.common import Page
from app.schemas.inventory import (
    InventoryAdjustmentCreate,
    InventoryAdjustmentOut,
    InventoryLogOut,
    InventoryMovementOut,
    ReturnRecordOut,
)
from app.services import adjustment as adjustment_service
from app.services import inventory as inventory_service
from app.services import returns as returns_service

router = APIRouter(prefix="/inventory", tags=["库存流水"])


@router.get(
    "/logs",
    response_model=Page[InventoryLogOut],
    summary="旧库存流水分页查询（历史数据）",
    dependencies=[Depends(require_any_module(["parts", "warning"]))],
)
async def list_inventory_logs(
    db: DbSession,
    _current_user: CurrentUser,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    part_id: Annotated[int | None, Query(gt=0, description="按配件筛选")] = None,
    change_type: Annotated[ChangeType | None, Query(description="in / out / check")] = None,
) -> Page[InventoryLogOut]:
    return await inventory_service.list_logs(
        db,
        page=page,
        size=size,
        part_id=part_id,
        change_type=change_type.value if change_type else None,
    )


@router.get(
    "/movements",
    response_model=Page[InventoryMovementOut],
    summary="V2 库存流水分页查询",
    dependencies=[Depends(require_any_module(["parts", "warning"]))],
)
async def list_inventory_movements(
    db: DbSession,
    _current_user: CurrentUser,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    part_id: Annotated[int | None, Query(gt=0, description="按配件筛选")] = None,
    source_type: Annotated[str | None, Query(max_length=20, description="purchase/sale/opening/adjustment")] = None,
    start_date: Annotated[date | None, Query(description="业务开始日期（含）")] = None,
    end_date: Annotated[date | None, Query(description="业务结束日期（含）")] = None,
) -> Page[InventoryMovementOut]:
    return await inventory_service.list_movements(
        db,
        page=page,
        size=size,
        part_id=part_id,
        source_type=source_type,
        start_date=start_date,
        end_date=end_date,
    )


@router.get(
    "/adjustments",
    response_model=Page[InventoryAdjustmentOut],
    summary="库存调整单分页查询",
    dependencies=[Depends(require_module("warning"))],
)
async def list_inventory_adjustments(
    db: DbSession,
    _current_user: CurrentUser,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    type: Annotated[AdjustmentType | None, Query(description="opening/count_gain/count_loss/damage/other")] = None,
    start_date: Annotated[date | None, Query(description="业务开始日期（含）")] = None,
    end_date: Annotated[date | None, Query(description="业务结束日期（含）")] = None,
) -> Page[InventoryAdjustmentOut]:
    return await adjustment_service.list_adjustments(
        db,
        page=page,
        size=size,
        type=type,
        start_date=start_date,
        end_date=end_date,
    )


@router.get(
    "/adjustments/{adjustment_id}",
    response_model=InventoryAdjustmentOut,
    summary="库存调整单详情",
    dependencies=[Depends(require_module("warning"))],
)
async def get_inventory_adjustment(
    adjustment_id: int,
    db: DbSession,
    _current_user: CurrentUser,
) -> InventoryAdjustmentOut:
    result = await adjustment_service.get_adjustment(db, adjustment_id)
    if result is None:
        from app.core.exceptions import AppError

        raise AppError("ADJUSTMENT_NOT_FOUND", "库存调整单不存在", 404)
    return result


@router.post(
    "/adjustments",
    response_model=InventoryAdjustmentOut,
    status_code=201,
    summary="创建并过账库存调整单（仅 boss）",
)
async def create_inventory_adjustment(
    payload: InventoryAdjustmentCreate,
    db: DbSession,
    current_boss: CurrentBoss,
) -> InventoryAdjustmentOut:
    return await adjustment_service.create_adjustment(db, payload, current_boss)


@router.get(
    "/returns",
    response_model=Page[ReturnRecordOut],
    summary="退货记录（销售退货 + 采购退货）",
    dependencies=[Depends(require_any_module(["parts", "warning"]))],
)
async def list_return_records(
    db: DbSession,
    _current_user: CurrentUser,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    kind: Annotated[str | None, Query(description="sale / purchase")] = None,
    start_date: Annotated[date | None, Query(description="业务开始日期（含）")] = None,
    end_date: Annotated[date | None, Query(description="业务结束日期（含）")] = None,
) -> Page[ReturnRecordOut]:
    from app.services.common import calc_pages

    items, total = await returns_service.list_returns(
        db,
        page=page,
        size=size,
        kind=kind,
        start_date=start_date,
        end_date=end_date,
    )
    return Page[ReturnRecordOut](
        items=items,
        total=total,
        page=page,
        size=size,
        pages=calc_pages(total, size),
    )


@router.post(
    "/adjustments/{adjustment_id}/approve",
    response_model=InventoryAdjustmentOut,
    summary="审批并过账库存调整单（仅 boss）",
)
async def approve_inventory_adjustment(
    adjustment_id: int,
    db: DbSession,
    current_boss: CurrentBoss,
) -> InventoryAdjustmentOut:
    return await adjustment_service.approve_adjustment(db, adjustment_id, current_boss)


@router.post(
    "/adjustments/{adjustment_id}/void",
    response_model=InventoryAdjustmentOut,
    summary="作废库存调整单（仅 boss）",
)
async def void_inventory_adjustment(
    adjustment_id: int,
    db: DbSession,
    current_boss: CurrentBoss,
) -> InventoryAdjustmentOut:
    return await adjustment_service.void_adjustment(db, adjustment_id, current_boss)

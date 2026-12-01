"""库存调整单服务（期初、盘盈、盘亏、损坏）。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.core.money import generate_order_no, money
from app.core.time import local_day_start
from app.crud import part as crud_part
from app.models.enums import AdjustmentStatus, AdjustmentType
from app.models.inventory import InventoryAdjustment, InventoryAdjustmentItem
from app.models.user import User
from app.schemas.common import Page
from app.schemas.inventory import (
    InventoryAdjustmentCreate,
    InventoryAdjustmentItemOut,
    InventoryAdjustmentOut,
)
from app.services import inventory as inventory_service
from app.services.common import calc_pages


def _to_out(adjustment: InventoryAdjustment, operator_name: str = "") -> InventoryAdjustmentOut:
    return InventoryAdjustmentOut(
        id=adjustment.id,
        adjustment_no=adjustment.adjustment_no,
        type=AdjustmentType(adjustment.type),
        biz_date=adjustment.biz_date,
        reason=adjustment.reason,
        status=AdjustmentStatus(adjustment.status),
        operator_id=adjustment.operator_id,
        operator_name=operator_name,
        approved_by=adjustment.approved_by,
        total_amount=money(adjustment.total_amount),
        remark=adjustment.remark,
        created_at=adjustment.created_at,
        items=[
            InventoryAdjustmentItemOut(
                id=item.id,
                part_id=item.part_id,
                part_name=item.part.name if item.part is not None else "",
                change_qty=item.change_qty,
                unit_cost=money(item.unit_cost),
                amount=money(item.amount),
                before_stock=item.before_stock,
                after_stock=item.after_stock,
                remark=item.remark,
            )
            for item in adjustment.items
        ],
    )


async def create_adjustment(
    db: AsyncSession,
    payload: InventoryAdjustmentCreate,
    operator: User,
) -> InventoryAdjustmentOut:
    """创建并立即过账一张库存调整单。

    期初单据通常是批量导入，调用方可以重复调用；调整单必须使用正/负 change_qty。
    """
    if payload.type not in {item.value for item in AdjustmentType}:
        raise AppError("INVALID_ADJUSTMENT_TYPE", "不支持的库存调整类型", 400)

    part_ids = [item.part_id for item in payload.items]
    if len(set(part_ids)) != len(part_ids):
        raise AppError("DUPLICATE_PART", "同一张调整单中配件不能重复", 400)

    try:
        parts = await crud_part.lock_parts_by_ids(db, part_ids)
        missing = sorted(set(part_ids) - parts.keys())
        if missing:
            raise AppError("PART_NOT_FOUND", "部分配件不存在", 404, detail={"part_ids": missing})

        prefix = "OPEN" if payload.type == AdjustmentType.OPENING else "ADJ"
        adjustment = InventoryAdjustment(
            adjustment_no=generate_order_no(prefix),
            type=payload.type.value,
            biz_date=payload.biz_date,
            reason=payload.reason,
            status=AdjustmentStatus.POSTED.value,
            operator_id=operator.id,
            total_amount=Decimal("0.00"),
            remark=payload.remark,
        )
        db.add(adjustment)
        await db.flush()

        total_amount = Decimal("0.00")
        for item in payload.items:
            part = parts[item.part_id]
            if item.change_qty == 0:
                raise AppError("INVALID_STOCK_CHANGE", "库存变动数量不能为 0", 400)

            unit_cost = item.unit_cost
            if unit_cost is None:
                unit_cost = part.avg_cost if part.avg_cost > 0 else part.purchase_price
            unit_cost = money(unit_cost)

            movement = await inventory_service.post_adjustment_item(
                db,
                part,
                adjustment=adjustment,
                change_qty=item.change_qty,
                unit_cost=unit_cost,
                operator_id=operator.id,
                occurred_at=local_day_start(payload.biz_date),
                remark=item.remark or payload.reason,
            )
            amount = money(unit_cost * item.change_qty)
            db.add(
                InventoryAdjustmentItem(
                    adjustment_id=adjustment.id,
                    part_id=part.id,
                    change_qty=item.change_qty,
                    unit_cost=unit_cost,
                    amount=amount,
                    before_stock=movement.before_stock,
                    after_stock=movement.after_stock,
                    remark=item.remark,
                )
            )
            total_amount += amount

        adjustment.total_amount = money(total_amount)
        await db.commit()
        adjustment_id = adjustment.id
    except Exception:
        await db.rollback()
        raise

    detail = await get_adjustment(db, adjustment_id)
    if detail is None:  # pragma: no cover
        raise AppError("ADJUSTMENT_NOT_FOUND", "调整单创建后查询失败", 500)
    return detail


async def get_adjustment(db: AsyncSession, adjustment_id: int) -> InventoryAdjustmentOut | None:
    stmt = select(InventoryAdjustment).where(InventoryAdjustment.id == adjustment_id)
    adjustment = await db.scalar(stmt)
    if adjustment is None:
        return None
    operator_name = ""
    if adjustment.operator_id:
        from app.models.user import User as UserModel

        operator = await db.get(UserModel, adjustment.operator_id)
        operator_name = operator.username if operator is not None else ""
    return _to_out(adjustment, operator_name)


async def list_adjustments(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    type: AdjustmentType | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> Page[InventoryAdjustmentOut]:
    conditions = []
    if type is not None:
        conditions.append(InventoryAdjustment.type == type.value)
    if start_date is not None:
        conditions.append(InventoryAdjustment.biz_date >= start_date)
    if end_date is not None:
        conditions.append(InventoryAdjustment.biz_date <= end_date)

    total = await db.scalar(select(func.count(InventoryAdjustment.id)).where(*conditions)) or 0
    rows = await db.scalars(
        select(InventoryAdjustment)
        .where(*conditions)
        .order_by(InventoryAdjustment.biz_date.desc(), InventoryAdjustment.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    items: list[InventoryAdjustmentOut] = []
    for adjustment in rows.all():
        operator = await db.get(User, adjustment.operator_id)
        items.append(_to_out(adjustment, operator.username if operator is not None else ""))
    return Page[InventoryAdjustmentOut](
        items=items,
        total=total,
        page=page,
        size=size,
        pages=calc_pages(total, size),
    )

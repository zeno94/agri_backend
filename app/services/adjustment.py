"""库存调整单服务（期初、盘盈、盘亏、损坏）。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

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
    """创建一张待审批的库存调整单，不立即改库存。"""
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
            status=AdjustmentStatus.PENDING.value,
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
            amount = money(unit_cost * item.change_qty)
            db.add(
                InventoryAdjustmentItem(
                    adjustment_id=adjustment.id,
                    part_id=part.id,
                    change_qty=item.change_qty,
                    unit_cost=unit_cost,
                    amount=amount,
                    before_stock=0,
                    after_stock=0,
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


async def approve_adjustment(
    db: AsyncSession,
    adjustment_id: int,
    operator: User,
) -> InventoryAdjustmentOut:
    """审批并过账：锁定配件行，写库存流水，更新库存。"""
    adjustment = await db.scalar(
        select(InventoryAdjustment)
        .where(InventoryAdjustment.id == adjustment_id)
        .options(selectinload(InventoryAdjustment.items))
        .with_for_update()
    )
    if adjustment is None:
        raise AppError("ADJUSTMENT_NOT_FOUND", "库存调整单不存在", 404)
    if adjustment.status != AdjustmentStatus.PENDING.value:
        raise AppError("ADJUSTMENT_NOT_PENDING", "只有待审批的调整单可以过账", 409)

    try:
        parts = await crud_part.lock_parts_by_ids(db, [item.part_id for item in adjustment.items])
        missing = sorted({item.part_id for item in adjustment.items} - parts.keys())
        if missing:
            raise AppError("PART_NOT_FOUND", "部分配件不存在", 404, detail={"part_ids": missing})

        total_amount = Decimal("0.00")
        for item in adjustment.items:
            part = parts[item.part_id]
            movement = await inventory_service.post_adjustment_item(
                db,
                part,
                adjustment=adjustment,
                change_qty=item.change_qty,
                unit_cost=item.unit_cost,
                operator_id=operator.id,
                occurred_at=local_day_start(adjustment.biz_date),
                remark=item.remark or adjustment.reason,
            )
            item.before_stock = movement.before_stock
            item.after_stock = movement.after_stock
            item.amount = money(item.unit_cost * item.change_qty)
            total_amount += item.amount

        adjustment.total_amount = money(total_amount)
        adjustment.status = AdjustmentStatus.POSTED.value
        adjustment.approved_by = operator.id
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    detail = await get_adjustment(db, adjustment_id)
    if detail is None:  # pragma: no cover
        raise AppError("ADJUSTMENT_NOT_FOUND", "调整单过账后查询失败", 500)
    return detail


async def void_adjustment(
    db: AsyncSession,
    adjustment_id: int,
    operator: User,
) -> InventoryAdjustmentOut:
    """作废调整单：待审批直接作废；已过账则反向写库存流水。"""
    adjustment = await db.scalar(
        select(InventoryAdjustment)
        .where(InventoryAdjustment.id == adjustment_id)
        .options(selectinload(InventoryAdjustment.items))
        .with_for_update()
    )
    if adjustment is None:
        raise AppError("ADJUSTMENT_NOT_FOUND", "库存调整单不存在", 404)
    if adjustment.status == AdjustmentStatus.VOIDED.value:
        raise AppError("ADJUSTMENT_ALREADY_VOIDED", "调整单已作废", 409)

    try:
        if adjustment.status == AdjustmentStatus.POSTED.value:
            parts = await crud_part.lock_parts_by_ids(db, [item.part_id for item in adjustment.items])
            missing = sorted({item.part_id for item in adjustment.items} - parts.keys())
            if missing:
                raise AppError("PART_NOT_FOUND", "部分配件不存在", 404, detail={"part_ids": missing})

            for item in adjustment.items:
                part = parts[item.part_id]
                reverse_qty = -item.change_qty
                if reverse_qty < 0:
                    if part.stock < abs(reverse_qty):
                        raise AppError(
                            "INSUFFICIENT_STOCK",
                            "库存不足，调整单无法作废",
                            409,
                            detail={
                                "part_id": part.id,
                                "part_name": part.name,
                                "requested": abs(reverse_qty),
                                "available": part.stock,
                            },
                        )
                    remaining = part.stock - abs(reverse_qty)
                    if remaining > 0:
                        remaining_value = part.avg_cost * part.stock - item.unit_cost * item.change_qty
                        part.avg_cost = money(max(remaining_value / remaining, Decimal("0.00")))
                else:
                    part.avg_cost = inventory_service.weighted_average_cost(
                        part.stock, part.avg_cost, reverse_qty, item.unit_cost
                    )

                await inventory_service.post_movement(
                    db,
                    part,
                    change_qty=reverse_qty,
                    unit_cost=item.unit_cost,
                    source_type="adjustment",
                    source_id=adjustment.id,
                    source_no=adjustment.adjustment_no,
                    operator_id=operator.id,
                    occurred_at=local_day_start(adjustment.biz_date),
                    remark=f"作废调整单 {adjustment.adjustment_no}",
                )

        adjustment.status = AdjustmentStatus.VOIDED.value
        adjustment.approved_by = operator.id
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    detail = await get_adjustment(db, adjustment_id)
    if detail is None:  # pragma: no cover
        raise AppError("ADJUSTMENT_NOT_FOUND", "调整单作废后查询失败", 500)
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

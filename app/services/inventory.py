"""库存流水与库存动作服务。

V2 约定：所有库存变化都通过本模块写入 `inventory_movements`；
采购、销售、调整单只负责准备单据和调用这里的库存动作。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.core.money import money
from app.core.time import local_day_start
from app.models.enums import MovementSource
from app.models.inventory import InventoryAdjustment, InventoryMovement
from app.models.part import Part
from app.schemas.common import Page
from app.schemas.inventory import InventoryLogOut, InventoryMovementOut
from app.services.common import calc_pages


def weighted_average_cost(
    old_stock: int,
    old_cost: Decimal | int | str,
    in_qty: int,
    in_cost: Decimal | int | str,
) -> Decimal:
    """移动加权平均：新成本 = (旧数量×旧成本 + 入库数量×入库成本) / 新数量。"""
    old_qty = max(int(old_stock), 0)
    new_qty = old_qty + max(int(in_qty), 0)
    if new_qty <= 0:
        return money(in_cost)
    old_value = Decimal(str(old_cost)) * old_qty
    in_value = Decimal(str(in_cost)) * max(int(in_qty), 0)
    return money((old_value + in_value) / new_qty)


async def post_movement(
    db: AsyncSession,
    part: Part,
    *,
    change_qty: int,
    unit_cost: Decimal | int | str,
    source_type: str,
    source_id: int | None,
    source_no: str | None,
    operator_id: int,
    occurred_at: datetime | None = None,
    remark: str | None = None,
) -> InventoryMovement:
    """在已锁定配件行的前提下写入一条库存变动。

    调用方必须已经通过 `lock_parts_by_ids` 对配件行加锁，并在同一事务中提交。
    """
    if change_qty == 0:
        raise AppError("INVALID_STOCK_CHANGE", "库存变动数量不能为 0", 400)

    before_stock = int(part.stock)
    after_stock = before_stock + int(change_qty)
    if after_stock < 0:
        raise AppError(
            "INSUFFICIENT_STOCK",
            "库存不足，操作已回滚",
            409,
            detail={
                "part_id": part.id,
                "part_name": part.name,
                "requested": abs(int(change_qty)),
                "available": before_stock,
            },
        )

    cost = money(unit_cost)
    part.stock = after_stock
    movement = InventoryMovement(
        part_id=part.id,
        change_qty=int(change_qty),
        before_stock=before_stock,
        after_stock=after_stock,
        unit_cost=cost,
        amount=money(cost * int(change_qty)),
        source_type=source_type,
        source_id=source_id,
        source_no=source_no,
        operator_id=operator_id,
        occurred_at=occurred_at or local_day_start(date.today()),
        remark=remark,
    )
    db.add(movement)
    return movement


async def receive_purchase(
    db: AsyncSession,
    part: Part,
    *,
    quantity: int,
    unit_cost: Decimal | int | str,
    source_id: int,
    source_no: str,
    operator_id: int,
    occurred_at: datetime,
    remark: str | None = None,
) -> tuple[Decimal, InventoryMovement]:
    """采购/期初/盘盈入库：更新移动平均成本后写入正库存变动。"""
    cost = money(unit_cost)
    before_stock = int(part.stock)
    part.avg_cost = weighted_average_cost(before_stock, part.avg_cost, quantity, cost)
    part.purchase_price = cost
    movement = await post_movement(
        db,
        part,
        change_qty=quantity,
        unit_cost=cost,
        source_type=MovementSource.PURCHASE.value,
        source_id=source_id,
        source_no=source_no,
        operator_id=operator_id,
        occurred_at=occurred_at,
        remark=remark,
    )
    return cost, movement


async def issue_sale(
    db: AsyncSession,
    part: Part,
    *,
    quantity: int,
    source_id: int,
    source_no: str,
    operator_id: int,
    occurred_at: datetime,
    remark: str | None = None,
) -> tuple[Decimal, InventoryMovement]:
    """销售出库：按当前移动平均成本快照，写入负库存变动。"""
    cost = money(part.avg_cost)
    movement = await post_movement(
        db,
        part,
        change_qty=-quantity,
        unit_cost=cost,
        source_type=MovementSource.SALE.value,
        source_id=source_id,
        source_no=source_no,
        operator_id=operator_id,
        occurred_at=occurred_at,
        remark=remark,
    )
    return cost, movement


async def post_adjustment_item(
    db: AsyncSession,
    part: Part,
    *,
    adjustment: InventoryAdjustment,
    change_qty: int,
    unit_cost: Decimal | int | str,
    operator_id: int,
    occurred_at: datetime,
    remark: str | None = None,
) -> InventoryMovement:
    """库存调整：正数按成本加权，负数按成本扣减。"""
    cost = money(unit_cost)
    if change_qty > 0:
        part.avg_cost = weighted_average_cost(part.stock, part.avg_cost, change_qty, cost)
    source_type = (
        MovementSource.OPENING.value
        if adjustment.type == "opening"
        else MovementSource.ADJUSTMENT.value
    )
    return await post_movement(
        db,
        part,
        change_qty=change_qty,
        unit_cost=cost,
        source_type=source_type,
        source_id=adjustment.id,
        source_no=adjustment.adjustment_no,
        operator_id=operator_id,
        occurred_at=occurred_at,
        remark=remark or adjustment.reason,
    )


async def list_movements(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    part_id: int | None = None,
    source_type: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> Page[InventoryMovementOut]:
    from app.crud import inventory as crud_inventory

    rows, total = await crud_inventory.list_movements(
        db,
        page=page,
        size=size,
        part_id=part_id,
        source_type=source_type,
        start_date=start_date,
        end_date=end_date,
    )
    items = [
        InventoryMovementOut(
            id=row.id,
            part_id=row.part_id,
            part_name=row.part.name if row.part is not None else "",
            change_qty=row.change_qty,
            before_stock=row.before_stock,
            after_stock=row.after_stock,
            unit_cost=row.unit_cost,
            amount=row.amount,
            source_type=row.source_type,
            source_id=row.source_id,
            source_no=row.source_no,
            operator_id=row.operator_id,
            operator_name=row.operator.username if row.operator is not None else "",
            occurred_at=row.occurred_at,
            remark=row.remark,
        )
        for row in rows
    ]
    return Page[InventoryMovementOut](
        items=items,
        total=total,
        page=page,
        size=size,
        pages=calc_pages(total, size),
    )


async def list_logs(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    part_id: int | None = None,
    change_type: str | None = None,
) -> Page[InventoryLogOut]:
    """旧 inventory_logs 查询，保留给历史数据页面。"""
    from app.crud import inventory as crud_inventory

    rows, total = await crud_inventory.list_logs(
        db,
        page=page,
        size=size,
        part_id=part_id,
        change_type=change_type,
    )
    items = [
        InventoryLogOut(
            id=log.id,
            part_id=log.part_id,
            part_name=log.part.name if log.part is not None else "",
            change_type=log.change_type,
            change_qty=log.change_qty,
            before_stock=log.before_stock,
            after_stock=log.after_stock,
            operator_id=log.operator_id,
            operator_name=log.operator.username if log.operator is not None else "",
            remark=log.remark,
            created_at=log.created_at,
        )
        for log in rows
    ]
    return Page[InventoryLogOut](
        items=items,
        total=total,
        page=page,
        size=size,
        pages=calc_pages(total, size),
    )

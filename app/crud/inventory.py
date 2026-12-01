"""库存流水数据访问。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import local_day_end_exclusive, local_day_start
from app.models.inventory import InventoryMovement
from app.models.inventory_log import InventoryLog


async def list_logs(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    part_id: int | None = None,
    change_type: str | None = None,
) -> tuple[list[InventoryLog], int]:
    conditions = []
    if part_id is not None:
        conditions.append(InventoryLog.part_id == part_id)
    if change_type is not None:
        conditions.append(InventoryLog.change_type == change_type)

    total = await db.scalar(select(func.count(InventoryLog.id)).where(*conditions)) or 0
    rows = await db.scalars(
        select(InventoryLog)
        .where(*conditions)
        .order_by(InventoryLog.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    return list(rows.all()), total


async def list_movements(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    part_id: int | None = None,
    source_type: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[list[InventoryMovement], int]:
    conditions = []
    if part_id is not None:
        conditions.append(InventoryMovement.part_id == part_id)
    if source_type:
        conditions.append(InventoryMovement.source_type == source_type)
    if start_date:
        conditions.append(InventoryMovement.occurred_at >= local_day_start(start_date))
    if end_date:
        conditions.append(InventoryMovement.occurred_at < local_day_end_exclusive(end_date))

    total = await db.scalar(select(func.count(InventoryMovement.id)).where(*conditions)) or 0
    rows = await db.scalars(
        select(InventoryMovement)
        .where(*conditions)
        .order_by(InventoryMovement.occurred_at.desc(), InventoryMovement.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    return list(rows.all()), total

"""构建 2022-09-12 ~ 2026-09-30 的 V2 演示数据。

前提：目标库已经导入当前 V2 数据（0010），脚本会：
1. 反向删除 2026-10-01 的销售/采购及其库存流水；
2. 在 2026-09-30 末尾补造部分退货、全部退货、整单作废、库存调整；
3. 修正新单据/流水的时间，保证仍落在 9/30；
4. 对账 SUM(movements.change_qty) == SUM(parts.stock)。

只用于演示库，不要对真实业务库执行。
"""

from __future__ import annotations

import asyncio
import random
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import selectinload

from app.core.time import local_day_start
from app.db.session import SessionLocal
from app.models.inventory import InventoryAdjustment, InventoryMovement
from app.models.inventory_log import InventoryLog
from app.models.part import Part
from app.models.purchase import PurchaseOrder
from app.models.returns import PurchaseReturn, SaleReturn
from app.models.sale import SaleOrder
from app.models.supplier import Supplier
from app.models.user import User
from app.schemas.inventory import InventoryAdjustmentCreate, InventoryAdjustmentItemIn
from app.schemas.order import OrderItemIn
from app.schemas.purchase import PurchaseOrderCreate
from app.schemas.returns import (
    PurchaseReturnCreate,
    PurchaseReturnItemIn,
    SaleReturnCreate,
    SaleReturnItemIn,
)
from app.services import adjustment as adjustment_service
from app.services import purchase as purchase_service
from app.services import returns as returns_service
from app.services import sale as sale_service

CUTOFF = date(2026, 9, 30)
RNG = random.Random(20261202)
END_TS = datetime(2026, 9, 30, 15, 59, 0)  # 23:59 Asia/Shanghai 的 UTC naive


async def remove_october_first(db) -> None:
    sales = list(
        (
            await db.scalars(
                select(SaleOrder)
                .where(SaleOrder.biz_date == date(2026, 10, 1))
                .options(selectinload(SaleOrder.items))
            )
        ).all()
    )
    for order in sales:
        from app.crud import part as crud_part

        parts = await crud_part.lock_parts_by_ids(db, [item.part_id for item in order.items])
        for item in order.items:
            parts[item.part_id].stock += item.quantity
        await db.execute(
            delete(InventoryMovement).where(
                InventoryMovement.source_type == "sale",
                InventoryMovement.source_id == order.id,
            )
        )
        await db.delete(order)

    purchases = list(
        (
            await db.scalars(
                select(PurchaseOrder)
                .where(PurchaseOrder.biz_date == date(2026, 10, 1))
                .options(selectinload(PurchaseOrder.items))
            )
        ).all()
    )
    for order in purchases:
        from app.crud import part as crud_part

        parts = await crud_part.lock_parts_by_ids(db, [item.part_id for item in order.items])
        for item in order.items:
            parts[item.part_id].stock = max(parts[item.part_id].stock - item.quantity, 0)
        await db.execute(
            delete(InventoryMovement).where(
                InventoryMovement.source_type == "purchase",
                InventoryMovement.source_id == order.id,
            )
        )
        await db.delete(order)

    await db.execute(delete(InventoryLog).where(InventoryLog.created_at >= datetime(2026, 10, 1)))
    await db.commit()


async def build_returns_and_voids(db) -> dict[str, int]:
    admin = await db.scalar(select(User).where(User.username == "admin"))
    if admin is None:
        raise SystemExit("admin 用户不存在")

    counts = {
        "sale_partial": 0,
        "sale_full": 0,
        "sale_void": 0,
        "purchase_partial": 0,
        "purchase_full": 0,
        "purchase_void": 0,
    }

    sale_orders = list(
        (
            await db.scalars(
                select(SaleOrder)
                .where(
                    SaleOrder.status == "completed",
                    SaleOrder.biz_date >= date(2026, 7, 1),
                    SaleOrder.biz_date <= date(2026, 9, 29),
                )
                .options(selectinload(SaleOrder.items))
                .order_by(SaleOrder.biz_date.desc(), SaleOrder.id.desc())
                .limit(90)
            )
        ).all()
    )

    for order in sale_orders[:24]:
        items = [item for item in order.items if item.quantity >= 2]
        if not items:
            continue
        try:
            await returns_service.create_sale_return(
                db,
                None,
                order.id,
                SaleReturnCreate(
                    biz_date=CUTOFF,
                    reason="客户部分退货",
                    items=[
                        SaleReturnItemIn(sale_item_id=item.id, quantity=max(1, item.quantity // 2))
                        for item in items[:1]
                    ],
                ),
                admin,
            )
            counts["sale_partial"] += 1
        except Exception:
            await db.rollback()

    for order in sale_orders[24:34]:
        try:
            await returns_service.create_sale_return(
                db,
                None,
                order.id,
                SaleReturnCreate(
                    biz_date=CUTOFF,
                    reason="客户整单退货",
                    items=[SaleReturnItemIn(sale_item_id=item.id, quantity=item.quantity) for item in order.items],
                ),
                admin,
            )
            counts["sale_full"] += 1
        except Exception:
            await db.rollback()

    for order in sale_orders[34:44]:
        try:
            await sale_service.void_outbound(db, None, order.id, admin)
            counts["sale_void"] += 1
        except Exception:
            await db.rollback()

    purchase_orders = list(
        (
            await db.scalars(
                select(PurchaseOrder)
                .where(
                    PurchaseOrder.status == "completed",
                    PurchaseOrder.biz_date >= date(2026, 7, 1),
                    PurchaseOrder.biz_date <= date(2026, 9, 29),
                )
                .options(selectinload(PurchaseOrder.items))
                .order_by(PurchaseOrder.biz_date.desc(), PurchaseOrder.id.desc())
                .limit(140)
            )
        ).all()
    )

    for order in purchase_orders[:16]:
        try:
            await returns_service.create_purchase_return(
                db,
                None,
                order.id,
                PurchaseReturnCreate(
                    biz_date=CUTOFF,
                    reason="来料部分不合格",
                    items=[
                        PurchaseReturnItemIn(
                            purchase_item_id=order.items[0].id,
                            quantity=max(1, order.items[0].quantity // 2),
                        )
                    ],
                ),
                admin,
            )
            counts["purchase_partial"] += 1
        except Exception:
            await db.rollback()

    for order in purchase_orders[16:24]:
        try:
            await returns_service.create_purchase_return(
                db,
                None,
                order.id,
                PurchaseReturnCreate(
                    biz_date=CUTOFF,
                    reason="整批来料不合格",
                    items=[
                        PurchaseReturnItemIn(purchase_item_id=item.id, quantity=item.quantity)
                        for item in order.items
                    ],
                ),
                admin,
            )
            counts["purchase_full"] += 1
        except Exception:
            await db.rollback()

    void_candidates = sorted(
        purchase_orders[24:],
        key=lambda order: sum(item.quantity for item in order.items),
    )
    for order in void_candidates:
        if counts["purchase_void"] >= 8:
            break
        part_ids = [item.part_id for item in order.items]
        stocks = dict(
            (await db.execute(select(Part.id, Part.stock).where(Part.id.in_(part_ids)))).all()
        )
        if any(stocks.get(item.part_id, 0) < item.quantity for item in order.items):
            continue
        try:
            await purchase_service.void_inbound(db, None, order.id, admin)
            counts["purchase_void"] += 1
        except Exception:
            await db.rollback()

    # 最近采购单大多已被销售消耗，库存不够整单冲回；补几张当天的小额采购单，
    # 入库后立刻作废，净库存为 0，但留下真实的“已作废采购单”记录。
    attempts = 0
    while counts["purchase_void"] < 8 and attempts < 20:
        attempts += 1
        supplier_id = await db.scalar(select(Supplier.id).where(Supplier.is_active.is_(True)).limit(1))
        part_ids = list((await db.scalars(select(Part.id).where(Part.is_active.is_(True)).limit(20))).all())
        if supplier_id is None or not part_ids:
            break
        chosen = RNG.sample(part_ids, k=min(2, len(part_ids)))
        items = []
        for part_id in chosen:
            part = await db.get(Part, part_id)
            items.append(
                OrderItemIn(
                    part_id=part_id,
                    quantity=RNG.randint(1, 2),
                    price=part.purchase_price if part else Decimal("1.00"),
                )
            )
        try:
            created = await purchase_service.create_inbound(
                db,
                None,
                PurchaseOrderCreate(
                    supplier_id=supplier_id,
                    biz_date=CUTOFF,
                    items=items,
                    remark="演示：当日补录后作废",
                ),
                admin,
            )
            await purchase_service.void_inbound(db, None, created.id, admin)
            counts["purchase_void"] += 1
        except Exception:
            await db.rollback()

    adjustments = [
        ("count_gain", 6, "盘点盘盈", "12.50"),
        ("count_loss", -3, "盘点盘亏", None),
        ("damage", -2, "仓储受潮损坏", None),
    ]
    part = await db.scalar(select(Part).order_by(func.random()).limit(1))
    if part is not None:
        for kind, qty, reason, cost in adjustments:
            try:
                created = await adjustment_service.create_adjustment(
                    db,
                    InventoryAdjustmentCreate(
                        type=kind,
                        biz_date=CUTOFF,
                        reason=reason,
                        items=[
                            InventoryAdjustmentItemIn(
                                part_id=part.id,
                                change_qty=qty,
                                unit_cost=Decimal(cost) if cost else None,
                            )
                        ],
                    ),
                    admin,
                )
                await adjustment_service.approve_adjustment(db, created.id, admin)
            except Exception:
                await db.rollback()

    return counts


async def retime_generated_documents(db) -> None:
    """所有本次新生成的退货/作废/调整流水，统一排到 9/30 23:59。"""
    await db.execute(
        update(SaleReturn).where(SaleReturn.biz_date == CUTOFF).values(created_at=END_TS)
    )
    await db.execute(
        update(PurchaseReturn).where(PurchaseReturn.biz_date == CUTOFF).values(created_at=END_TS)
    )
    await db.execute(
        update(InventoryAdjustment).where(InventoryAdjustment.biz_date == CUTOFF).values(created_at=END_TS)
    )
    await db.execute(
        update(InventoryMovement)
        .where(
            InventoryMovement.occurred_at >= local_day_start(CUTOFF),
            InventoryMovement.source_type.in_(("sale_return", "purchase_return", "adjustment")),
        )
        .values(occurred_at=END_TS, created_at=END_TS)
    )
    await db.commit()


async def audit(db) -> None:
    movement_count = await db.scalar(select(func.count(InventoryMovement.id))) or 0
    movement_qty = await db.scalar(select(func.coalesce(func.sum(InventoryMovement.change_qty), 0))) or 0
    stock_sum = await db.scalar(select(func.coalesce(func.sum(Part.stock), 0))) or 0
    sale_returns = await db.scalar(select(func.count(SaleReturn.id))) or 0
    purchase_returns = await db.scalar(select(func.count(PurchaseReturn.id))) or 0
    sale_void = await db.scalar(select(func.count(SaleOrder.id)).where(SaleOrder.status == "voided")) or 0
    purchase_void = await db.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.status == "voided")) or 0
    print(
        f"movements={movement_count} qty={movement_qty} stock={stock_sum} "
        f"sale_returns={sale_returns} purchase_returns={purchase_returns} "
        f"sale_void={sale_void} purchase_void={purchase_void}"
    )
    if int(movement_qty) != int(stock_sum):
        raise SystemExit("对账失败：movement qty != parts.stock")


async def main() -> None:
    async with SessionLocal() as db:
        print("1) 删除 2026-10-01 数据")
        await remove_october_first(db)
        print("2) 生成退货/作废/调整")
        counts = await build_returns_and_voids(db)
        print(counts)
        print("3) 修正单据时间")
        await retime_generated_documents(db)
        print("4) 对账")
        await audit(db)


if __name__ == "__main__":
    asyncio.run(main())

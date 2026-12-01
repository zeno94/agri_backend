"""将旧 inventory_logs 迁移到 V2 inventory_movements / 库存调整单。

幂等边界：
- 仅当 inventory_movements 为空时执行；
- 已有的 126 条 check 期初库存会汇总成一张 opening 调整单；
- 采购/销售流水会尽量按 remark 中的单号关联来源单据；
- 关联不到的历史流水标记为 legacy，不丢弃。

用法：
    python -m scripts.migrate_inventory_v2
"""

from __future__ import annotations

import asyncio
from decimal import Decimal

from sqlalchemy import func, select

from app.core.logging import get_logger, setup_logging
from app.db.session import SessionLocal, dispose_engine
from app.models.inventory import InventoryAdjustment, InventoryAdjustmentItem, InventoryMovement
from app.models.inventory_log import InventoryLog
from app.models.part import Part
from app.models.purchase import PurchaseItem, PurchaseOrder
from app.models.sale import SaleItem, SaleOrder

logger = get_logger("scripts.migrate_inventory_v2")

OPENING_NO = "OPEN202209120000"


async def migrate() -> None:
    async with SessionLocal() as db:
        existing = await db.scalar(select(func.count(InventoryMovement.id))) or 0
        if existing:
            raise SystemExit(f"inventory_movements 已有 {existing} 条数据，拒绝重复迁移")

        logs = list((await db.scalars(select(InventoryLog).order_by(InventoryLog.id))).all())
        parts = {part.id: part for part in (await db.scalars(select(Part))).all()}
        if not logs:
            logger.info("没有旧流水，跳过迁移")
            return

        purchase_orders = {row.order_no: row.id for row in (await db.scalars(select(PurchaseOrder))).all()}
        sale_orders = {row.order_no: row.id for row in (await db.scalars(select(SaleOrder))).all()}
        purchase_prices = {
            (row.order_id, row.part_id): Decimal(row.price)
            for row in (await db.scalars(select(PurchaseItem))).all()
        }
        sale_costs = {
            (row.order_id, row.part_id): Decimal(row.cost_price)
            for row in (await db.scalars(select(SaleItem))).all()
        }

        check_logs = [log for log in logs if log.change_type == "check"]
        opening_total = Decimal("0.00")

        if check_logs:
            opening = InventoryAdjustment(
                adjustment_no=OPENING_NO,
                type="opening",
                biz_date=check_logs[0].created_at.date(),
                reason="历史期初库存迁移",
                status="posted",
                operator_id=check_logs[0].operator_id,
                total_amount=Decimal("0.00"),
                remark="由 V1 inventory_logs 的 check 期初流水迁移生成",
            )
            db.add(opening)
            await db.flush()

            for log in check_logs:
                part = parts.get(log.part_id)
                if part is None:
                    continue
                unit_cost = Decimal(part.purchase_price)
                amount = unit_cost * log.change_qty
                opening_total += amount
                db.add(
                    InventoryAdjustmentItem(
                        adjustment_id=opening.id,
                        part_id=log.part_id,
                        change_qty=log.change_qty,
                        unit_cost=unit_cost,
                        amount=amount,
                        before_stock=log.before_stock,
                        after_stock=log.after_stock,
                        remark=log.remark,
                    )
                )
                db.add(
                    InventoryMovement(
                        part_id=log.part_id,
                        change_qty=log.change_qty,
                        before_stock=log.before_stock,
                        after_stock=log.after_stock,
                        unit_cost=unit_cost,
                        amount=amount,
                        source_type="opening",
                        source_id=opening.id,
                        source_no=opening.adjustment_no,
                        operator_id=log.operator_id,
                        occurred_at=log.created_at,
                        remark=log.remark,
                        created_at=log.created_at,
                    )
                )

            opening.total_amount = opening_total

        migrated = 0
        for log in logs:
            if log.change_type == "check":
                continue

            part = parts.get(log.part_id)
            if part is None:
                continue

            source_type = "legacy"
            source_id = None
            source_no = None
            unit_cost = Decimal(part.purchase_price)

            if log.change_type == "in" and log.remark and log.remark.startswith("采购入库 "):
                source_no = log.remark.removeprefix("采购入库 ").strip()
                source_id = purchase_orders.get(source_no)
                if source_id is not None:
                    source_type = "purchase"
                    unit_cost = purchase_prices.get((source_id, log.part_id), unit_cost)
            elif log.change_type == "out" and log.remark and log.remark.startswith("销售出库 "):
                source_no = log.remark.removeprefix("销售出库 ").strip()
                source_id = sale_orders.get(source_no)
                if source_id is not None:
                    source_type = "sale"
                    unit_cost = sale_costs.get((source_id, log.part_id), unit_cost)

            db.add(
                InventoryMovement(
                    part_id=log.part_id,
                    change_qty=log.change_qty,
                    before_stock=log.before_stock,
                    after_stock=log.after_stock,
                    unit_cost=unit_cost,
                    amount=unit_cost * log.change_qty,
                    source_type=source_type,
                    source_id=source_id,
                    source_no=source_no,
                    operator_id=log.operator_id,
                    occurred_at=log.created_at,
                    remark=log.remark,
                    created_at=log.created_at,
                )
            )
            migrated += 1

        await db.commit()

        movement_count = await db.scalar(select(func.count(InventoryMovement.id))) or 0
        movement_qty = await db.scalar(select(func.coalesce(func.sum(InventoryMovement.change_qty), 0))) or 0
        stock_sum = await db.scalar(select(func.coalesce(func.sum(Part.stock), 0))) or 0

        logger.info(
            "迁移完成：旧流水 %s 条，check %s 条，普通流水 %s 条，movements %s 条，数量合计 %s，库存合计 %s",
            len(logs),
            len(check_logs),
            migrated,
            movement_count,
            movement_qty,
            stock_sum,
        )
        if int(movement_qty) != int(stock_sum):
            raise SystemExit(f"对账失败：movement 数量合计 {movement_qty} != 库存合计 {stock_sum}")
        logger.info("对账通过：inventory_movements 数量合计 == parts.stock 合计")


async def main() -> None:
    setup_logging()
    try:
        await migrate()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())

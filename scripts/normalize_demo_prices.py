"""把演示数据里的采购价/采购金额规整成更真实的价格点。

规则（按单价量级选择步长，四舍五入）：
    < 10      0.1
    10 ~ 100  0.5
    100 ~ 1000 0.5
    >= 1000   5

只处理采购侧：purchase_items.price、purchase_orders.total_amount、
inventory_movements 中来源为 purchase 的 unit_cost/amount；
销售价格保持原值（历史销售单本来都是整数价）。

用法：
    python -m scripts.normalize_demo_prices            # dry-run
    python -m scripts.normalize_demo_prices --apply    # 写入
"""

from __future__ import annotations

import argparse
import asyncio
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.core.money import money
from app.db.session import SessionLocal, dispose_engine
from app.models.inventory import InventoryMovement
from app.models.part import Part
from app.models.purchase import PurchaseOrder


def natural_price(value: Decimal | int | str) -> Decimal:
    value = Decimal(str(value))
    if value < Decimal("10"):
        step = Decimal("0.1")
    elif value < Decimal("1000"):
        step = Decimal("0.5")
    else:
        step = Decimal("5")
    return money((value / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step)


async def normalize(apply: bool) -> None:
    async with SessionLocal() as db:
        orders = list(
            (
                await db.scalars(
                    select(PurchaseOrder)
                    .options(selectinload(PurchaseOrder.items))
                    .order_by(PurchaseOrder.id)
                )
            ).all()
        )
        latest_purchase: dict[int, tuple[int, Decimal]] = {}
        changed_items = 0
        changed_orders = 0
        movement_updates = 0
        examples: list[str] = []

        for order in orders:
            total = Decimal("0.00")
            for item in order.items:
                old_price = Decimal(item.price)
                new_price = natural_price(old_price)
                if new_price != old_price:
                    changed_items += 1
                    if len(examples) < 8:
                        examples.append(
                            f"{order.order_no} part={item.part_id} {old_price} -> {new_price}"
                        )
                    if apply:
                        item.price = new_price
                total += new_price * item.quantity
                # 最近一次采购价：订单 id 越大越新
                previous = latest_purchase.get(item.part_id)
                if previous is None or order.id > previous[0]:
                    latest_purchase[item.part_id] = (order.id, new_price)

            new_total = money(total)
            if new_total != Decimal(order.total_amount):
                changed_orders += 1
                if apply:
                    order.total_amount = new_total

        if apply:
            for order in orders:
                for item in order.items:
                    result = await db.execute(
                        update(InventoryMovement)
                        .where(
                            InventoryMovement.source_type == "purchase",
                            InventoryMovement.source_id == order.id,
                            InventoryMovement.part_id == item.part_id,
                        )
                        .values(
                            unit_cost=item.price,
                            amount=InventoryMovement.change_qty * item.price,
                        )
                    )
                    movement_updates += result.rowcount or 0

            for part_id, (_, price) in latest_purchase.items():
                await db.execute(
                    update(Part).where(Part.id == part_id).values(purchase_price=price)
                )

            await db.commit()

        print(
            f"{'APPLIED' if apply else 'DRY-RUN'}: "
            f"items={changed_items} orders={changed_orders} movements≈{movement_updates}"
        )
        for line in examples:
            print("  " + line)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        await normalize(args.apply)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())

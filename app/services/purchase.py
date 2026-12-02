"""采购入库服务。

事务流程：
1. 校验供应商；
2. 按 part_id 升序 SELECT ... FOR UPDATE 锁定所有配件行；
3. 逐条增加库存、写采购明细、写库存流水（in，正数）；
4. 汇总金额、单据置为 completed，一次 commit。
任一步失败则整体回滚，不产生半张单或半次库存变更。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.cache import invalidate_parts_cache
from app.core.exceptions import AppError
from app.core.money import generate_order_no, money
from app.core.time import local_day_start, to_local_date
from app.crud import order as crud_order
from app.crud import part as crud_part
from app.crud import supplier as crud_supplier
from app.db.base import utcnow
from app.models.enums import MovementSource, OrderStatus, UserRole
from app.models.purchase import PurchaseItem, PurchaseOrder
from app.models.returns import PurchaseReturn
from app.models.user import User
from app.schemas.order import OrderItemOut
from app.schemas.purchase import PurchaseOrderCreate, PurchaseOrderOut, PurchaseOrderPage
from app.services import inventory as inventory_service
from app.services.common import calc_pages


def _to_out(order: PurchaseOrder) -> PurchaseOrderOut:
    return PurchaseOrderOut(
        id=order.id,
        order_no=order.order_no,
        supplier_id=order.supplier_id,
        supplier_name=order.supplier.name if order.supplier is not None else "",
        total_amount=money(order.total_amount),
        status=OrderStatus(order.status),
        operator_id=order.operator_id,
        operator_name=order.operator.username if order.operator is not None else "",
        biz_date=order.biz_date,
        remark=order.remark,
        created_at=order.created_at,
        items=[
            OrderItemOut(
                id=item.id,
                part_id=item.part_id,
                part_name=item.part.name if item.part is not None else "",
                quantity=item.quantity,
                price=item.price,
                amount=money(item.price * item.quantity),
            )
            for item in order.items
        ],
    )


async def create_inbound(
    db: AsyncSession,
    redis: Redis | None,
    payload: PurchaseOrderCreate,
    operator: User,
) -> PurchaseOrderOut:
    supplier = await crud_supplier.get_by_id(db, payload.supplier_id)
    if supplier is None or not supplier.is_active:
        raise AppError("SUPPLIER_NOT_FOUND", "供应商不存在或已停用", 404)

    order_id: int | None = None
    try:
        # 固定加锁顺序，避免采购与销售并发时互相等待形成死锁
        parts = await crud_part.lock_parts_by_ids(db, [item.part_id for item in payload.items])
        missing = sorted({item.part_id for item in payload.items} - parts.keys())
        if missing:
            raise AppError("PART_NOT_FOUND", "部分配件不存在", 404, detail={"part_ids": missing})

        biz_date = payload.biz_date or to_local_date(utcnow())
        if operator.role != UserRole.BOSS.value:
            overridden = []
            for item in payload.items:
                if item.price is None:
                    continue
                part = parts[item.part_id]
                if money(item.price) != money(part.purchase_price):
                    overridden.append(item.part_id)
            if overridden:
                raise AppError(
                    "PURCHASE_PRICE_OVERRIDE_FORBIDDEN",
                    "仅管理员可以调整采购价，员工请按配件参考进货价入库",
                    403,
                    detail={"part_ids": overridden},
                )

        order = PurchaseOrder(
            order_no=generate_order_no("PO"),
            supplier_id=supplier.id,
            operator_id=operator.id,
            total_amount=Decimal("0.00"),
            biz_date=biz_date,
            status=OrderStatus.COMPLETED.value,
            remark=payload.remark,
        )
        db.add(order)
        await db.flush()

        total_amount = Decimal("0.00")
        for item in payload.items:
            part = parts[item.part_id]
            unit_price = money(item.price if item.price is not None else part.purchase_price)

            db.add(
                PurchaseItem(
                    order_id=order.id,
                    part_id=part.id,
                    quantity=item.quantity,
                    price=unit_price,
                )
            )
            await inventory_service.receive_purchase(
                db,
                part,
                quantity=item.quantity,
                unit_cost=unit_price,
                source_id=order.id,
                source_no=order.order_no,
                operator_id=operator.id,
                occurred_at=local_day_start(biz_date),
                remark=f"采购入库 {order.order_no}",
            )
            total_amount += unit_price * item.quantity

        order.total_amount = money(total_amount)
        await db.commit()
        order_id = order.id
    except Exception:
        await db.rollback()
        raise

    await invalidate_parts_cache(redis)

    detail = await crud_order.get_purchase_detail(db, order_id)
    if detail is None:  # pragma: no cover - 正常流程不可能出现
        raise AppError("ORDER_NOT_FOUND", "采购单创建后查询失败", 500)
    return _to_out(detail)


async def list_inbound_orders(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    start_date: date | None = None,
    end_date: date | None = None,
    supplier_id: int | None = None,
    keyword: str | None = None,
) -> PurchaseOrderPage:
    if start_date and end_date and start_date > end_date:
        raise AppError("INVALID_DATE_RANGE", "开始日期不能晚于结束日期", 400)
    rows, total, total_amount = await crud_order.list_purchase_orders(
        db,
        page=page,
        size=size,
        start_date=start_date,
        end_date=end_date,
        supplier_id=supplier_id,
        keyword=keyword,
    )
    return PurchaseOrderPage(
        items=[_to_out(order) for order in rows],
        total=total,
        page=page,
        size=size,
        pages=calc_pages(total, size),
        total_amount=money(total_amount),
    )


async def void_inbound(
    db: AsyncSession,
    redis: Redis | None,
    order_id: int,
    operator: User,
) -> PurchaseOrderOut:
    """整单作废采购入库：库存扣回、移动平均成本回算、单据置为 voided。"""
    order = await db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == order_id)
        .options(selectinload(PurchaseOrder.items))
        .with_for_update()
    )
    if order is None:
        raise AppError("ORDER_NOT_FOUND", "采购单不存在", 404)
    if order.status == OrderStatus.VOIDED.value:
        raise AppError("ORDER_ALREADY_VOIDED", "采购单已作废", 409)
    if order.status != OrderStatus.COMPLETED.value:
        raise AppError("ORDER_NOT_VOIDABLE", "只有已完成的采购单可以作废", 409)

    return_count = await db.scalar(
        select(func.count(PurchaseReturn.id)).where(
            PurchaseReturn.purchase_order_id == order.id,
            PurchaseReturn.status == "posted",
        )
    )
    if return_count:
        raise AppError(
            "ORDER_HAS_RETURNS",
            "该采购单已有退货记录，不能整单作废；请先处理退货或使用反向调整",
            409,
        )

    try:
        parts = await crud_part.lock_parts_by_ids(db, [item.part_id for item in order.items])
        missing = sorted({item.part_id for item in order.items} - parts.keys())
        if missing:
            raise AppError("PART_NOT_FOUND", "部分配件不存在", 404, detail={"part_ids": missing})

        occurred_at = local_day_start(order.biz_date) if order.biz_date else utcnow()
        for item in order.items:
            part = parts[item.part_id]
            if part.stock < item.quantity:
                raise AppError(
                    "INSUFFICIENT_STOCK",
                    "库存不足，采购单无法作废（可能已被销售）",
                    409,
                    detail={
                        "part_id": part.id,
                        "part_name": part.name,
                        "requested": item.quantity,
                        "available": part.stock,
                    },
                )
            remaining = part.stock - item.quantity
            if remaining > 0:
                remaining_value = part.avg_cost * part.stock - money(item.price) * item.quantity
                part.avg_cost = money(max(remaining_value / remaining, Decimal("0.00")))
            await inventory_service.post_movement(
                db,
                part,
                change_qty=-item.quantity,
                unit_cost=item.price,
                source_type=MovementSource.PURCHASE_RETURN.value,
                source_id=order.id,
                source_no=order.order_no,
                operator_id=operator.id,
                occurred_at=occurred_at,
                remark=f"作废采购单 {order.order_no}",
            )
        order.status = OrderStatus.VOIDED.value
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    await invalidate_parts_cache(redis)
    detail = await crud_order.get_purchase_detail(db, order_id)
    if detail is None:  # pragma: no cover
        raise AppError("ORDER_NOT_FOUND", "采购单作废后查询失败", 500)
    return _to_out(detail)

"""销售退货 / 采购退货服务。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from redis.asyncio import Redis
from sqlalchemy import func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.cache import invalidate_parts_cache
from app.core.exceptions import AppError
from app.core.money import generate_order_no, money
from app.core.time import local_day_start, to_local_date
from app.crud import part as crud_part
from app.db.base import utcnow
from app.models.customer import Customer
from app.models.enums import MovementSource, OrderStatus
from app.models.purchase import PurchaseItem, PurchaseOrder
from app.models.returns import (
    PurchaseReturn,
    PurchaseReturnItem,
    SaleReturn,
    SaleReturnItem,
)
from app.models.sale import SaleItem, SaleOrder
from app.models.supplier import Supplier
from app.models.user import User
from app.schemas.inventory import ReturnRecordOut
from app.schemas.returns import (
    PurchaseReturnCreate,
    PurchaseReturnItemOut,
    PurchaseReturnOut,
    SaleReturnCreate,
    SaleReturnItemOut,
    SaleReturnOut,
)
from app.services import inventory as inventory_service
from app.services.inventory import weighted_average_cost


async def _returned_sale_quantities(db: AsyncSession, sale_order_id: int) -> dict[int, int]:
    rows = await db.execute(
        select(SaleReturnItem.sale_item_id, func.sum(SaleReturnItem.quantity))
        .join(SaleReturn, SaleReturn.id == SaleReturnItem.return_id)
        .where(SaleReturn.sale_order_id == sale_order_id, SaleReturn.status == "posted")
        .group_by(SaleReturnItem.sale_item_id)
    )
    return {int(row[0]): int(row[1] or 0) for row in rows.all()}


async def _returned_purchase_quantities(db: AsyncSession, purchase_order_id: int) -> dict[int, int]:
    rows = await db.execute(
        select(PurchaseReturnItem.purchase_item_id, func.sum(PurchaseReturnItem.quantity))
        .join(PurchaseReturn, PurchaseReturn.id == PurchaseReturnItem.return_id)
        .where(PurchaseReturn.purchase_order_id == purchase_order_id, PurchaseReturn.status == "posted")
        .group_by(PurchaseReturnItem.purchase_item_id)
    )
    return {int(row[0]): int(row[1] or 0) for row in rows.all()}


async def _sale_return_out(db: AsyncSession, return_id: int) -> SaleReturnOut | None:
    header = await db.scalar(
        select(SaleReturn)
        .where(SaleReturn.id == return_id)
        .options(selectinload(SaleReturn.items))
    )
    if header is None:
        return None
    return SaleReturnOut(
        id=header.id,
        return_no=header.return_no,
        sale_order_id=header.sale_order_id,
        customer_id=header.customer_id,
        biz_date=header.biz_date,
        total_amount=money(header.total_amount),
        total_cost=money(header.total_cost),
        status=header.status,
        operator_id=header.operator_id,
        reason=header.reason,
        remark=header.remark,
        created_at=header.created_at,
        items=[
            SaleReturnItemOut(
                id=item.id,
                sale_item_id=item.sale_item_id,
                part_id=item.part_id,
                part_name=item.part.name if item.part is not None else "",
                quantity=item.quantity,
                price=money(item.price),
                cost_price=money(item.cost_price),
                amount=money(item.amount),
            )
            for item in header.items
        ],
    )


async def _purchase_return_out(db: AsyncSession, return_id: int) -> PurchaseReturnOut | None:
    header = await db.scalar(
        select(PurchaseReturn)
        .where(PurchaseReturn.id == return_id)
        .options(selectinload(PurchaseReturn.items))
    )
    if header is None:
        return None
    return PurchaseReturnOut(
        id=header.id,
        return_no=header.return_no,
        purchase_order_id=header.purchase_order_id,
        supplier_id=header.supplier_id,
        biz_date=header.biz_date,
        total_amount=money(header.total_amount),
        status=header.status,
        operator_id=header.operator_id,
        reason=header.reason,
        remark=header.remark,
        created_at=header.created_at,
        items=[
            PurchaseReturnItemOut(
                id=item.id,
                purchase_item_id=item.purchase_item_id,
                part_id=item.part_id,
                part_name=item.part.name if item.part is not None else "",
                quantity=item.quantity,
                price=money(item.price),
                amount=money(item.amount),
            )
            for item in header.items
        ],
    )


async def create_sale_return(
    db: AsyncSession,
    redis: Redis | None,
    sale_order_id: int,
    payload: SaleReturnCreate,
    operator: User,
) -> SaleReturnOut:
    order = await db.scalar(
        select(SaleOrder)
        .where(SaleOrder.id == sale_order_id)
        .options(selectinload(SaleOrder.items))
        .with_for_update()
    )
    if order is None:
        raise AppError("ORDER_NOT_FOUND", "销售单不存在", 404)
    if order.status != OrderStatus.COMPLETED.value:
        raise AppError("ORDER_NOT_RETURNABLE", "只有已完成的销售单可以退货", 409)

    item_ids = [item.sale_item_id for item in payload.items]
    if len(set(item_ids)) != len(item_ids):
        raise AppError("DUPLICATE_RETURN_ITEM", "同一销售明细只能填写一次", 400)

    item_map: dict[int, SaleItem] = {item.id: item for item in order.items}
    returned = await _returned_sale_quantities(db, sale_order_id)
    for request_item in payload.items:
        original = item_map.get(request_item.sale_item_id)
        if original is None:
            raise AppError("RETURN_ITEM_NOT_FOUND", "销售明细不存在", 404)
        if original.quantity - returned.get(original.id, 0) < request_item.quantity:
            raise AppError(
                "RETURN_QUANTITY_EXCEEDED",
                "退货数量超过可退数量",
                400,
                detail={
                    "sale_item_id": original.id,
                    "purchased": original.quantity,
                    "returned": returned.get(original.id, 0),
                    "requested": request_item.quantity,
                },
            )

    biz_date = payload.biz_date or order.biz_date or to_local_date(utcnow())
    try:
        parts = await crud_part.lock_parts_by_ids(db, [item_map[item.sale_item_id].part_id for item in payload.items])
        header = SaleReturn(
            return_no=generate_order_no("SR"),
            sale_order_id=order.id,
            customer_id=order.customer_id,
            biz_date=biz_date,
            total_amount=Decimal("0.00"),
            total_cost=Decimal("0.00"),
            status="posted",
            operator_id=operator.id,
            reason=payload.reason,
            remark=payload.remark,
        )
        db.add(header)
        await db.flush()

        total_amount = Decimal("0.00")
        total_cost = Decimal("0.00")
        for request_item in payload.items:
            original = item_map[request_item.sale_item_id]
            part = parts[original.part_id]
            cost = money(original.cost_price)
            price = money(original.price)
            amount = money(price * request_item.quantity)
            cost_amount = money(cost * request_item.quantity)

            part.avg_cost = weighted_average_cost(
                part.stock, part.avg_cost, request_item.quantity, cost
            )
            await inventory_service.post_movement(
                db,
                part,
                change_qty=request_item.quantity,
                unit_cost=cost,
                source_type=MovementSource.SALE_RETURN.value,
                source_id=header.id,
                source_no=header.return_no,
                operator_id=operator.id,
                occurred_at=local_day_start(biz_date),
                remark=f"销售退货 {header.return_no}",
            )
            db.add(
                SaleReturnItem(
                    return_id=header.id,
                    sale_item_id=original.id,
                    part_id=original.part_id,
                    quantity=request_item.quantity,
                    price=price,
                    cost_price=cost,
                    amount=amount,
                )
            )
            total_amount += amount
            total_cost += cost_amount

        header.total_amount = money(total_amount)
        header.total_cost = money(total_cost)
        await db.commit()
        return_id = header.id
    except Exception:
        await db.rollback()
        raise

    await invalidate_parts_cache(redis)
    result = await _sale_return_out(db, return_id)
    if result is None:  # pragma: no cover
        raise AppError("RETURN_NOT_FOUND", "销售退货单查询失败", 500)
    return result


async def create_purchase_return(
    db: AsyncSession,
    redis: Redis | None,
    purchase_order_id: int,
    payload: PurchaseReturnCreate,
    operator: User,
) -> PurchaseReturnOut:
    order = await db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == purchase_order_id)
        .options(selectinload(PurchaseOrder.items))
        .with_for_update()
    )
    if order is None:
        raise AppError("ORDER_NOT_FOUND", "采购单不存在", 404)
    if order.status != OrderStatus.COMPLETED.value:
        raise AppError("ORDER_NOT_RETURNABLE", "只有已完成的采购单可以退货", 409)

    item_ids = [item.purchase_item_id for item in payload.items]
    if len(set(item_ids)) != len(item_ids):
        raise AppError("DUPLICATE_RETURN_ITEM", "同一采购明细只能填写一次", 400)

    item_map: dict[int, PurchaseItem] = {item.id: item for item in order.items}
    returned = await _returned_purchase_quantities(db, purchase_order_id)
    for request_item in payload.items:
        original = item_map.get(request_item.purchase_item_id)
        if original is None:
            raise AppError("RETURN_ITEM_NOT_FOUND", "采购明细不存在", 404)
        if original.quantity - returned.get(original.id, 0) < request_item.quantity:
            raise AppError(
                "RETURN_QUANTITY_EXCEEDED",
                "退货数量超过可退数量",
                400,
                detail={
                    "purchase_item_id": original.id,
                    "purchased": original.quantity,
                    "returned": returned.get(original.id, 0),
                    "requested": request_item.quantity,
                },
            )

    biz_date = payload.biz_date or order.biz_date or to_local_date(utcnow())
    try:
        parts = await crud_part.lock_parts_by_ids(
            db, [item_map[item.purchase_item_id].part_id for item in payload.items]
        )
        header = PurchaseReturn(
            return_no=generate_order_no("PR"),
            purchase_order_id=order.id,
            supplier_id=order.supplier_id,
            biz_date=biz_date,
            total_amount=Decimal("0.00"),
            status="posted",
            operator_id=operator.id,
            reason=payload.reason,
            remark=payload.remark,
        )
        db.add(header)
        await db.flush()

        total_amount = Decimal("0.00")
        for request_item in payload.items:
            original = item_map[request_item.purchase_item_id]
            part = parts[original.part_id]
            price = money(original.price)
            if part.stock < request_item.quantity:
                raise AppError(
                    "INSUFFICIENT_STOCK",
                    "库存不足，无法退货",
                    409,
                    detail={
                        "part_id": part.id,
                        "part_name": part.name,
                        "requested": request_item.quantity,
                        "available": part.stock,
                    },
                )

            remaining = part.stock - request_item.quantity
            if remaining > 0:
                remaining_value = part.avg_cost * part.stock - price * request_item.quantity
                part.avg_cost = money(max(remaining_value / remaining, Decimal("0.00")))

            await inventory_service.post_movement(
                db,
                part,
                change_qty=-request_item.quantity,
                unit_cost=price,
                source_type=MovementSource.PURCHASE_RETURN.value,
                source_id=header.id,
                source_no=header.return_no,
                operator_id=operator.id,
                occurred_at=local_day_start(biz_date),
                remark=f"采购退货 {header.return_no}",
            )
            amount = money(price * request_item.quantity)
            db.add(
                PurchaseReturnItem(
                    return_id=header.id,
                    purchase_item_id=original.id,
                    part_id=original.part_id,
                    quantity=request_item.quantity,
                    price=price,
                    amount=amount,
                )
            )
            total_amount += amount

        header.total_amount = money(total_amount)
        await db.commit()
        return_id = header.id
    except Exception:
        await db.rollback()
        raise

    await invalidate_parts_cache(redis)
    result = await _purchase_return_out(db, return_id)
    if result is None:  # pragma: no cover
        raise AppError("RETURN_NOT_FOUND", "采购退货单查询失败", 500)
    return result


async def sale_return_summary(db: AsyncSession, start_date: date, end_date: date) -> tuple[Decimal, Decimal, int]:
    """区间内的 (退货金额, 退货成本, 退货件数)。"""
    stmt = (
        select(
            func.coalesce(func.sum(SaleReturnItem.amount), 0),
            func.coalesce(func.sum(SaleReturnItem.cost_price * SaleReturnItem.quantity), 0),
            func.coalesce(func.sum(SaleReturnItem.quantity), 0),
        )
        .select_from(SaleReturn)
        .join(SaleReturnItem, SaleReturnItem.return_id == SaleReturn.id)
        .where(
            SaleReturn.status == "posted",
            SaleReturn.biz_date >= start_date,
            SaleReturn.biz_date <= end_date,
        )
    )
    amount, cost, quantity = (await db.execute(stmt)).one()
    return Decimal(str(amount)), Decimal(str(cost)), int(quantity)


async def purchase_return_summary(db: AsyncSession, start_date: date, end_date: date) -> Decimal:
    stmt = select(func.coalesce(func.sum(PurchaseReturn.total_amount), 0)).where(
        PurchaseReturn.status == "posted",
        PurchaseReturn.biz_date >= start_date,
        PurchaseReturn.biz_date <= end_date,
    )
    amount = await db.scalar(stmt)
    return Decimal(str(amount or 0))


async def list_returns(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    kind: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[list[ReturnRecordOut], int]:
    """销售退货 + 采购退货统一分页，供库存管理页使用。"""
    sale_stmt = (
        select(
            literal("sale").label("kind"),
            SaleReturn.id.label("id"),
            SaleReturn.return_no.label("return_no"),
            SaleOrder.order_no.label("order_no"),
            Customer.name.label("partner_name"),
            SaleReturn.biz_date.label("biz_date"),
            SaleReturn.total_amount.label("total_amount"),
            func.count(SaleReturnItem.id).label("item_count"),
            User.username.label("operator_name"),
            SaleReturn.created_at.label("created_at"),
        )
        .select_from(SaleReturn)
        .outerjoin(SaleOrder, SaleOrder.id == SaleReturn.sale_order_id)
        .outerjoin(Customer, Customer.id == SaleReturn.customer_id)
        .outerjoin(SaleReturnItem, SaleReturnItem.return_id == SaleReturn.id)
        .outerjoin(User, User.id == SaleReturn.operator_id)
        .group_by(
            SaleReturn.id,
            SaleReturn.return_no,
            SaleOrder.order_no,
            Customer.name,
            SaleReturn.biz_date,
            SaleReturn.total_amount,
            User.username,
            SaleReturn.created_at,
        )
    )
    purchase_stmt = (
        select(
            literal("purchase").label("kind"),
            PurchaseReturn.id.label("id"),
            PurchaseReturn.return_no.label("return_no"),
            PurchaseOrder.order_no.label("order_no"),
            Supplier.name.label("partner_name"),
            PurchaseReturn.biz_date.label("biz_date"),
            PurchaseReturn.total_amount.label("total_amount"),
            func.count(PurchaseReturnItem.id).label("item_count"),
            User.username.label("operator_name"),
            PurchaseReturn.created_at.label("created_at"),
        )
        .select_from(PurchaseReturn)
        .outerjoin(PurchaseOrder, PurchaseOrder.id == PurchaseReturn.purchase_order_id)
        .outerjoin(Supplier, Supplier.id == PurchaseReturn.supplier_id)
        .outerjoin(PurchaseReturnItem, PurchaseReturnItem.return_id == PurchaseReturn.id)
        .outerjoin(User, User.id == PurchaseReturn.operator_id)
        .group_by(
            PurchaseReturn.id,
            PurchaseReturn.return_no,
            PurchaseOrder.order_no,
            Supplier.name,
            PurchaseReturn.biz_date,
            PurchaseReturn.total_amount,
            User.username,
            PurchaseReturn.created_at,
        )
    )
    union = union_all(sale_stmt, purchase_stmt).subquery()
    conditions = []
    if kind in {"sale", "purchase"}:
        conditions.append(union.c.kind == kind)
    if start_date is not None:
        conditions.append(union.c.biz_date >= start_date)
    if end_date is not None:
        conditions.append(union.c.biz_date <= end_date)

    total = await db.scalar(select(func.count()).select_from(union).where(*conditions)) or 0
    rows = await db.execute(
        select(union)
        .where(*conditions)
        .order_by(union.c.biz_date.desc(), union.c.created_at.desc(), union.c.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    items = [
        ReturnRecordOut(
            kind=str(row.kind),
            id=int(row.id),
            return_no=str(row.return_no),
            order_no=str(row.order_no or ""),
            partner_name=str(row.partner_name or ""),
            biz_date=row.biz_date,
            total_amount=money(row.total_amount),
            item_count=int(row.item_count or 0),
            operator_name=str(row.operator_name or ""),
            created_at=row.created_at,
        )
        for row in rows.all()
    ]
    return items, int(total)

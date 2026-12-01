"""看板统计查询：全部在数据库侧聚合（func.sum / group_by），避免把明细拉到应用层。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer
from app.models.enums import OrderStatus
from app.models.part import Part
from app.models.purchase import PurchaseOrder
from app.models.returns import PurchaseReturn, SaleReturn, SaleReturnItem
from app.models.sale import SaleItem, SaleOrder
from app.models.supplier import Supplier


def _completed_sale_conditions(start_date: date, end_date: date) -> list:
    return [
        SaleOrder.status == OrderStatus.COMPLETED.value,
        SaleOrder.biz_date >= start_date,
        SaleOrder.biz_date <= end_date,
    ]


def _completed_purchase_conditions(start_date: date, end_date: date) -> list:
    return [
        PurchaseOrder.status == OrderStatus.COMPLETED.value,
        PurchaseOrder.biz_date >= start_date,
        PurchaseOrder.biz_date <= end_date,
    ]




async def sales_summary(db: AsyncSession, *, start_date: date, end_date: date) -> tuple[Decimal, int]:
    """返回指定时间区间内已完成销售单的 (销售额合计, 单据数)。"""
    stmt = select(
        func.coalesce(func.sum(SaleOrder.total_amount), 0),
        func.count(SaleOrder.id),
    ).where(*_completed_sale_conditions(start_date, end_date))
    total_amount, order_count = (await db.execute(stmt)).one()
    return Decimal(str(total_amount)), int(order_count)


async def purchase_summary(db: AsyncSession, *, start_date: date, end_date: date) -> tuple[Decimal, int]:
    """返回指定区间内已完成采购单的 (采购额合计, 单据数)。"""
    stmt = select(
        func.coalesce(func.sum(PurchaseOrder.total_amount), 0),
        func.count(PurchaseOrder.id),
    ).where(*_completed_purchase_conditions(start_date, end_date))
    total_amount, order_count = (await db.execute(stmt)).one()
    return Decimal(str(total_amount)), int(order_count)


async def sales_items_summary(db: AsyncSession, *, start_date: date, end_date: date) -> tuple[int, Decimal]:
    """返回指定区间销售的 (件数, 销售时成本快照合计)。"""
    stmt = (
        select(
            func.coalesce(func.sum(SaleItem.quantity), 0),
            func.coalesce(func.sum(SaleItem.cost_price * SaleItem.quantity), 0),
        )
        .select_from(SaleItem)
        .join(SaleOrder, SaleOrder.id == SaleItem.order_id)
        .where(*_completed_sale_conditions(start_date, end_date))
    )
    quantity, cost = (await db.execute(stmt)).one()
    return int(quantity), Decimal(str(cost))


def _sale_items_net_subquery(start_date: date, end_date: date):
    sales = (
        select(
            SaleItem.part_id.label("part_id"),
            SaleItem.quantity.label("quantity"),
            (SaleItem.price * SaleItem.quantity).label("amount"),
        )
        .select_from(SaleItem)
        .join(SaleOrder, SaleOrder.id == SaleItem.order_id)
        .where(*_completed_sale_conditions(start_date, end_date))
    )
    returns = (
        select(
            SaleReturnItem.part_id.label("part_id"),
            (-SaleReturnItem.quantity).label("quantity"),
            (-SaleReturnItem.amount).label("amount"),
        )
        .select_from(SaleReturnItem)
        .join(SaleReturn, SaleReturn.id == SaleReturnItem.return_id)
        .where(
            SaleReturn.status == "posted",
            SaleReturn.biz_date >= start_date,
            SaleReturn.biz_date <= end_date,
        )
    )
    return union_all(sales, returns).subquery()


def _customer_net_subquery(start_date: date, end_date: date):
    sales = (
        select(
            SaleOrder.customer_id.label("customer_id"),
            SaleOrder.total_amount.label("amount"),
            literal(1).label("order_count"),
        )
        .where(*_completed_sale_conditions(start_date, end_date))
    )
    returns = (
        select(
            SaleReturn.customer_id.label("customer_id"),
            (-SaleReturn.total_amount).label("amount"),
            literal(0).label("order_count"),
        )
        .where(
            SaleReturn.status == "posted",
            SaleReturn.biz_date >= start_date,
            SaleReturn.biz_date <= end_date,
        )
    )
    return union_all(sales, returns).subquery()


def _supplier_net_subquery(start_date: date, end_date: date):
    purchases = (
        select(
            PurchaseOrder.supplier_id.label("supplier_id"),
            PurchaseOrder.total_amount.label("amount"),
            literal(1).label("order_count"),
        )
        .where(*_completed_purchase_conditions(start_date, end_date))
    )
    returns = (
        select(
            PurchaseReturn.supplier_id.label("supplier_id"),
            (-PurchaseReturn.total_amount).label("amount"),
            literal(0).label("order_count"),
        )
        .where(
            PurchaseReturn.status == "posted",
            PurchaseReturn.biz_date >= start_date,
            PurchaseReturn.biz_date <= end_date,
        )
    )
    return union_all(purchases, returns).subquery()


def _category_net_subquery(start_date: date, end_date: date):
    category = func.coalesce(Part.category, "未分类")
    sales = (
        select(
            category.label("category"),
            SaleItem.quantity.label("quantity"),
            (SaleItem.price * SaleItem.quantity).label("amount"),
        )
        .select_from(SaleItem)
        .join(SaleOrder, SaleOrder.id == SaleItem.order_id)
        .join(Part, Part.id == SaleItem.part_id)
        .where(*_completed_sale_conditions(start_date, end_date))
    )
    returns = (
        select(
            category.label("category"),
            (-SaleReturnItem.quantity).label("quantity"),
            (-SaleReturnItem.amount).label("amount"),
        )
        .select_from(SaleReturnItem)
        .join(SaleReturn, SaleReturn.id == SaleReturnItem.return_id)
        .join(Part, Part.id == SaleReturnItem.part_id)
        .where(
            SaleReturn.status == "posted",
            SaleReturn.biz_date >= start_date,
            SaleReturn.biz_date <= end_date,
        )
    )
    return union_all(sales, returns).subquery()


def _trend_net_subquery(start_date: date, end_date: date):
    sales = select(
        SaleOrder.biz_date.label("period"),
        SaleOrder.total_amount.label("amount"),
        literal(1).label("order_count"),
    ).where(*_completed_sale_conditions(start_date, end_date))
    returns = select(
        SaleReturn.biz_date.label("period"),
        (-SaleReturn.total_amount).label("amount"),
        literal(0).label("order_count"),
    ).where(
        SaleReturn.status == "posted",
        SaleReturn.biz_date >= start_date,
        SaleReturn.biz_date <= end_date,
    )
    return union_all(sales, returns).subquery()


async def top_selling_parts(
    db: AsyncSession, *, start_date: date, end_date: date, limit: int = 5
) -> list[tuple[int, str, int]]:
    """指定区间内净销量 Top N 配件（扣除销售退货）。"""
    net = _sale_items_net_subquery(start_date, end_date)
    total_quantity = func.sum(net.c.quantity)
    stmt = (
        select(Part.id, Part.name, total_quantity.label("total_quantity"))
        .join(net, net.c.part_id == Part.id)
        .group_by(Part.id, Part.name)
        .having(total_quantity > 0)
        .order_by(total_quantity.desc(), Part.id.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(int(row[0]), str(row[1]), int(row[2] or 0)) for row in rows]


async def top_selling_parts_report(
    db: AsyncSession, *, start_date: date, end_date: date, limit: int = 5
) -> list[tuple[int, str, int, Decimal]]:
    """按净销售额排序的配件 Top N（扣除销售退货）。"""
    net = _sale_items_net_subquery(start_date, end_date)
    quantity = func.sum(net.c.quantity)
    amount = func.sum(net.c.amount)
    stmt = (
        select(Part.id, Part.name, quantity.label("quantity"), amount.label("amount"))
        .join(net, net.c.part_id == Part.id)
        .group_by(Part.id, Part.name)
        .having(amount > 0)
        .order_by(amount.desc(), Part.id.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(int(row[0]), str(row[1]), int(row[2] or 0), Decimal(str(row[3] or 0))) for row in rows]


async def top_customers(
    db: AsyncSession, *, start_date: date, end_date: date, limit: int = 5
) -> list[tuple[int, str, Decimal, int]]:
    """净销售额 Top N 客户（扣除销售退货）。"""
    net = _customer_net_subquery(start_date, end_date)
    amount = func.sum(net.c.amount)
    order_count = func.sum(net.c.order_count)
    stmt = (
        select(Customer.id, Customer.name, amount.label("amount"), order_count.label("order_count"))
        .join(net, net.c.customer_id == Customer.id)
        .group_by(Customer.id, Customer.name)
        .having(amount > 0)
        .order_by(amount.desc(), Customer.id.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(int(row[0]), str(row[1]), Decimal(str(row[2] or 0)), int(row[3] or 0)) for row in rows]


async def top_suppliers(
    db: AsyncSession, *, start_date: date, end_date: date, limit: int = 5
) -> list[tuple[int, str, Decimal, int]]:
    """净采购额 Top N 供应商（扣除采购退货）。"""
    net = _supplier_net_subquery(start_date, end_date)
    amount = func.sum(net.c.amount)
    order_count = func.sum(net.c.order_count)
    stmt = (
        select(Supplier.id, Supplier.name, amount.label("amount"), order_count.label("order_count"))
        .join(net, net.c.supplier_id == Supplier.id)
        .group_by(Supplier.id, Supplier.name)
        .having(amount > 0)
        .order_by(amount.desc(), Supplier.id.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(int(row[0]), str(row[1]), Decimal(str(row[2] or 0)), int(row[3] or 0)) for row in rows]


async def category_breakdown(
    db: AsyncSession, *, start_date: date, end_date: date, limit: int = 10
) -> list[tuple[str, int, Decimal]]:
    """分类净销售：[(category, quantity, amount), ...]（扣除销售退货）。"""
    net = _category_net_subquery(start_date, end_date)
    quantity = func.sum(net.c.quantity)
    amount = func.sum(net.c.amount)
    stmt = (
        select(net.c.category, quantity.label("quantity"), amount.label("amount"))
        .group_by(net.c.category)
        .having(amount > 0)
        .order_by(amount.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(str(row[0] or "未分类"), int(row[1] or 0), Decimal(str(row[2] or 0))) for row in rows]


async def sales_trend(db: AsyncSession, *, start_date: date, end_date: date) -> list[tuple[str, Decimal, int]]:
    """按业务日期聚合净销售趋势：[(YYYY-MM-DD, amount, count), ...]。"""
    net = _trend_net_subquery(start_date, end_date)
    amount = func.sum(net.c.amount)
    order_count = func.sum(net.c.order_count)
    stmt = (
        select(net.c.period, amount.label("amount"), order_count.label("count"))
        .group_by(net.c.period)
        .order_by(net.c.period)
    )
    rows = (await db.execute(stmt)).all()
    return [(str(row[0])[:10], Decimal(str(row[1] or 0)), int(row[2] or 0)) for row in rows]


async def inventory_summary(db: AsyncSession) -> tuple[int, Decimal]:
    """当前库存数量与按移动平均成本估算的库存金额。"""
    stmt = select(
        func.coalesce(func.sum(Part.stock), 0),
        func.coalesce(func.sum(Part.stock * Part.avg_cost), 0),
    )
    quantity, value = (await db.execute(stmt)).one()
    return int(quantity), Decimal(str(value))


async def sales_data_range(db: AsyncSession) -> tuple[date | None, date | None]:
    """库内已完成销售单的最早 / 最晚业务日期。"""
    stmt = select(func.min(SaleOrder.biz_date), func.max(SaleOrder.biz_date)).where(
        SaleOrder.status == OrderStatus.COMPLETED.value
    )
    first, last = (await db.execute(stmt)).one()
    return first, last

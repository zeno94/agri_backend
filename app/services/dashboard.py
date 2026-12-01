"""管理员看板服务：今日 / 本月概览，以及按日期区间聚合的经营报表。

时区策略：数据库统一存储 UTC；统计时先在业务时区（默认 Asia/Shanghai）
计算自然日 / 自然月边界，再转换为 UTC 进行查询，保证跨时区数据口径正确。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError
from app.core.money import money
from app.crud import dashboard as crud_dashboard
from app.schemas.dashboard import (
    CategorySalesOut,
    DashboardOut,
    DashboardReportOut,
    ReportPartOut,
    TopCustomerOut,
    TopPartOut,
    TopSupplierOut,
    TrendPointOut,
)
from app.services import returns as returns_service


def _period_bounds() -> tuple[date, date, date, date]:
    """返回业务时区的 (今天, 今天, 本月第一天, 本月最后一天)。"""
    today = datetime.now(UTC).astimezone(settings.tzinfo).date()
    month_start = today.replace(day=1)
    next_month = date(today.year + 1, 1, 1) if today.month == 12 else date(today.year, today.month + 1, 1)
    return today, today, month_start, next_month - timedelta(days=1)


async def get_dashboard(db: AsyncSession) -> DashboardOut:
    today, _today, month_start, month_end = _period_bounds()

    today_amount, today_count = await crud_dashboard.sales_summary(
        db, start_date=today, end_date=today
    )
    month_amount, month_count = await crud_dashboard.sales_summary(
        db, start_date=month_start, end_date=month_end
    )
    today_return, _, _ = await returns_service.sale_return_summary(db, today, today)
    month_return, _, _ = await returns_service.sale_return_summary(db, month_start, month_end)
    today_amount -= today_return
    month_amount -= month_return
    top_rows = await crud_dashboard.top_selling_parts(
        db, start_date=month_start, end_date=month_end, limit=5
    )

    return DashboardOut(
        today_sales_amount=money(today_amount),
        month_sales_amount=money(month_amount),
        today_order_count=today_count,
        month_order_count=month_count,
        top_parts=[
            TopPartOut(part_id=part_id, part_name=part_name, quantity=quantity)
            for part_id, part_name, quantity in top_rows
        ],
        generated_at=datetime.now(UTC),
    )


def _resolve_range(start_date: date | None, end_date: date | None) -> tuple[date, date]:
    """解析报表日期区间；缺省为最近 90 天（含今天）。"""
    today = datetime.now(UTC).astimezone(settings.tzinfo).date()

    if start_date is None and end_date is None:
        end_date = today
        start_date = end_date - timedelta(days=89)
    elif start_date is None:
        start_date = end_date - timedelta(days=29)
    elif end_date is None:
        end_date = today

    if start_date > end_date:
        raise AppError("INVALID_DATE_RANGE", "开始日期不能晚于结束日期", 400)
    return start_date, end_date


def _is_month_range(start_date: date, end_date: date) -> bool:
    """区间超过约一个季度时按月展示趋势，避免折线过密。"""
    return (end_date - start_date).days > 92


async def get_report(
    db: AsyncSession,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> DashboardReportOut:
    start_date, end_date = _resolve_range(start_date, end_date)

    sales_amount, sales_orders = await crud_dashboard.sales_summary(
        db, start_date=start_date, end_date=end_date
    )
    items_sold, cogs = await crud_dashboard.sales_items_summary(
        db, start_date=start_date, end_date=end_date
    )
    purchase_amount, purchase_orders = await crud_dashboard.purchase_summary(
        db, start_date=start_date, end_date=end_date
    )

    top_part_rows = await crud_dashboard.top_selling_parts_report(
        db, start_date=start_date, end_date=end_date, limit=5
    )
    top_customer_rows = await crud_dashboard.top_customers(
        db, start_date=start_date, end_date=end_date, limit=5
    )
    top_supplier_rows = await crud_dashboard.top_suppliers(
        db, start_date=start_date, end_date=end_date, limit=5
    )
    category_rows = await crud_dashboard.category_breakdown(
        db, start_date=start_date, end_date=end_date, limit=8
    )
    trend_rows = await crud_dashboard.sales_trend(
        db, start_date=start_date, end_date=end_date
    )
    data_start, data_end = await crud_dashboard.sales_data_range(db)
    inventory_quantity, inventory_value = await crud_dashboard.inventory_summary(db)
    sales_return_amount, sales_return_cost, returned_items = await returns_service.sale_return_summary(
        db, start_date, end_date
    )
    purchase_return_amount = await returns_service.purchase_return_summary(db, start_date, end_date)

    sales_amount -= sales_return_amount
    cogs -= sales_return_cost
    items_sold -= returned_items
    purchase_amount -= purchase_return_amount

    gross_profit = money(sales_amount - cogs)
    gross_margin = money(gross_profit / sales_amount * Decimal("100")) if sales_amount else Decimal("0.00")
    avg_order_amount = money(sales_amount / sales_orders) if sales_orders else Decimal("0.00")

    granularity = "month" if _is_month_range(start_date, end_date) else "day"
    if granularity == "month":
        monthly: dict[str, tuple[Decimal, int]] = {}
        for period, amount, count in trend_rows:
            key = str(period)[:7]
            old_amount, old_count = monthly.get(key, (Decimal("0.00"), 0))
            monthly[key] = (old_amount + amount, old_count + count)
        trend = [
            TrendPointOut(
                period=str(period),
                sales_amount=money(amount),
                order_count=count,
            )
            for period, (amount, count) in monthly.items()
        ]
    else:
        trend = [
            TrendPointOut(
                period=str(period),
                sales_amount=money(amount),
                order_count=count,
            )
            for period, amount, count in trend_rows
        ]

    return DashboardReportOut(
        start_date=start_date,
        end_date=end_date,
        data_start_date=data_start,
        data_end_date=data_end,
        sales_amount=money(sales_amount),
        sales_order_count=sales_orders,
        items_sold=items_sold,
        avg_order_amount=avg_order_amount,
        purchase_amount=money(purchase_amount),
        purchase_order_count=purchase_orders,
        gross_profit=gross_profit,
        gross_margin=gross_margin,
        inventory_quantity=inventory_quantity,
        inventory_value=money(inventory_value),
        sales_return_amount=money(sales_return_amount),
        sales_return_cost=money(sales_return_cost),
        purchase_return_amount=money(purchase_return_amount),
        top_parts=[
            ReportPartOut(
                part_id=part_id,
                part_name=part_name,
                quantity=quantity,
                amount=money(amount),
            )
            for part_id, part_name, quantity, amount in top_part_rows
        ],
        top_customers=[
            TopCustomerOut(
                customer_id=customer_id,
                customer_name=customer_name,
                amount=money(amount),
                order_count=order_count,
            )
            for customer_id, customer_name, amount, order_count in top_customer_rows
        ],
        top_suppliers=[
            TopSupplierOut(
                supplier_id=supplier_id,
                supplier_name=supplier_name,
                amount=money(amount),
                order_count=order_count,
            )
            for supplier_id, supplier_name, amount, order_count in top_supplier_rows
        ],
        category_breakdown=[
            CategorySalesOut(
                category=category,
                quantity=quantity,
                amount=money(amount),
            )
            for category, quantity, amount in category_rows
        ],
        trend=trend,
        trend_granularity=granularity,
        generated_at=datetime.now(UTC),
    )

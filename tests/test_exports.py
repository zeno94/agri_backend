"""CSV 导出测试。"""

from __future__ import annotations


async def test_export_sales_and_movements_csv(client, seed_data, boss_headers):
    created = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 2}],
        },
        headers=boss_headers,
    )
    assert created.status_code == 201, created.text
    order_no = created.json()["order_no"]

    sales = await client.get("/api/v1/exports/sales", headers=boss_headers)
    assert sales.status_code == 200, sales.text
    assert "text/csv" in sales.headers["content-type"]
    assert "销售单号" in sales.text
    assert order_no in sales.text

    movements = await client.get("/api/v1/exports/inventory-movements", headers=boss_headers)
    assert movements.status_code == 200, movements.text
    assert "库存" in movements.text or "配件" in movements.text


async def test_export_purchases_and_returns_csv(client, seed_data, boss_headers):
    purchase = await client.post(
        "/api/v1/purchases/inbound",
        json={
            "supplier_id": seed_data["supplier_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 3, "price": "13.00"}],
        },
        headers=boss_headers,
    )
    assert purchase.status_code == 201, purchase.text
    order = purchase.json()

    purchases = await client.get("/api/v1/exports/purchases", headers=boss_headers)
    assert purchases.status_code == 200
    assert order["order_no"] in purchases.text

    returned = await client.post(
        f"/api/v1/purchases/{order['id']}/returns",
        json={
            "reason": "导出测试退货",
            "items": [{"purchase_item_id": order["items"][0]["id"], "quantity": 1}],
        },
        headers=boss_headers,
    )
    assert returned.status_code == 201, returned.text

    returns = await client.get("/api/v1/exports/returns", headers=boss_headers)
    assert returns.status_code == 200
    assert returned.json()["return_no"] in returns.text

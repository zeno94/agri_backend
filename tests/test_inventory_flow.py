"""采购入库、销售出库（防超卖）与库存流水测试。"""

from __future__ import annotations

from decimal import Decimal


async def _get_part(client, part_id: int, headers) -> dict:
    response = await client.get(f"/api/v1/parts/{part_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _create_simple_part(client, headers, name: str, stock: int, safe_stock: int = 0) -> int:
    response = await client.post(
        "/api/v1/parts",
        json={
            "name": name,
            "model": f"{name}-M",
            "category": "测试分类",
            "brand": "测试品牌",
            "safe_stock": safe_stock,
            "purchase_price": "10.00",
            "sale_price": "20.00",
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    part_id = response.json()["id"]
    if stock > 0:
        adjusted = await client.post(
            "/api/v1/inventory/adjustments",
            json={
                "type": "opening",
                "biz_date": "2026-12-01",
                "reason": "测试期初",
                "items": [{"part_id": part_id, "change_qty": stock, "unit_cost": "10.00"}],
            },
            headers=headers,
        )
        assert adjusted.status_code == 201, adjusted.text
        approved = await client.post(
            f"/api/v1/inventory/adjustments/{adjusted.json()['id']}/approve",
            headers=headers,
        )
        assert approved.status_code == 200, approved.text
    return part_id


async def test_purchase_inbound_increases_stock_and_writes_log(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/purchases/inbound",
        json={
            "supplier_id": seed_data["supplier_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 5, "price": "13.00"}],
            "remark": "月度补货",
        },
        headers=boss_headers,
    )

    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "completed"
    assert order["supplier_name"] == "杞县丰农农机配件有限公司"
    assert order["operator_name"] == "boss"
    assert order["items"][0]["part_name"] == "柴油滤清器"
    assert Decimal(order["items"][0]["amount"]) == Decimal("65.00")
    assert Decimal(order["total_amount"]) == Decimal("65.00")
    assert order["order_no"].startswith("PO")

    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 15

    movements = await client.get(
        "/api/v1/inventory/movements",
        params={"part_id": seed_data["part_id"], "source_type": "purchase"},
        headers=boss_headers,
    )
    assert movements.status_code == 200
    assert movements.json()["total"] == 1
    movement = movements.json()["items"][0]
    assert movement["change_qty"] == 5
    assert movement["before_stock"] == 10
    assert movement["after_stock"] == 15
    assert movement["operator_name"] == "boss"
    assert movement["source_type"] == "purchase"
    assert movement["source_no"] == order["order_no"]

    order_list = await client.get("/api/v1/purchases", headers=boss_headers)
    assert order_list.json()["total"] == 1


async def test_purchase_rejects_missing_supplier(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/purchases/inbound",
        json={
            "supplier_id": 999999,
            "items": [{"part_id": seed_data["part_id"], "quantity": 1}],
        },
        headers=boss_headers,
    )

    assert response.status_code == 404
    assert response.json()["code"] == "SUPPLIER_NOT_FOUND"


async def test_purchase_with_missing_part_rolls_back(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/purchases/inbound",
        json={
            "supplier_id": seed_data["supplier_id"],
            "items": [
                {"part_id": seed_data["part_id"], "quantity": 2},
                {"part_id": 999999, "quantity": 1},
            ],
        },
        headers=boss_headers,
    )

    assert response.status_code == 404
    assert response.json()["code"] == "PART_NOT_FOUND"

    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 10
    orders = await client.get("/api/v1/purchases", headers=boss_headers)
    assert orders.json()["total"] == 0


async def test_sale_outbound_deducts_stock_and_writes_log(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 4}],
        },
        headers=boss_headers,
    )

    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "completed"
    assert order["customer_name"] == "王建军"
    assert order["items"][0]["price"] == "25.00"  # 未传单价时取配件销售价
    assert Decimal(order["total_amount"]) == Decimal("100.00")

    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 6

    movements = await client.get(
        "/api/v1/inventory/movements",
        params={"part_id": seed_data["part_id"], "source_type": "sale"},
        headers=boss_headers,
    )
    movement = movements.json()["items"][0]
    assert movement["change_qty"] == -4
    assert movement["before_stock"] == 10
    assert movement["after_stock"] == 6
    assert movement["unit_cost"] == "12.50"
    assert Decimal(order["items"][0]["cost_price"]) == Decimal("12.50")


async def test_sale_outbound_rejects_oversell_and_rolls_back(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 11}],
        },
        headers=boss_headers,
    )

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "INSUFFICIENT_STOCK"
    shortage = body["detail"]["items"][0]
    assert shortage["requested"] == 11
    assert shortage["available"] == 10

    # 库存、单据、流水都不应发生变化
    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 10

    sales = await client.get("/api/v1/sales", headers=boss_headers)
    assert sales.json()["total"] == 0

    out_movements = await client.get(
        "/api/v1/inventory/movements",
        params={"source_type": "sale"},
        headers=boss_headers,
    )
    assert out_movements.json()["total"] == 0


async def test_multi_item_sale_is_atomic_when_one_item_is_short(client, seed_data, boss_headers):
    """两条明细中第二条库存不足时，第一条也不能被扣减（先校验后扣减）。"""
    other_part_id = await _create_simple_part(client, boss_headers, "备用喷油嘴", stock=1)

    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [
                {"part_id": seed_data["part_id"], "quantity": 2},
                {"part_id": other_part_id, "quantity": 5},
            ],
        },
        headers=boss_headers,
    )

    assert response.status_code == 409
    assert response.json()["code"] == "INSUFFICIENT_STOCK"

    first = await _get_part(client, seed_data["part_id"], boss_headers)
    second = await _get_part(client, other_part_id, boss_headers)
    assert first["stock"] == 10
    assert second["stock"] == 1

    sales = await client.get("/api/v1/sales", headers=boss_headers)
    assert sales.json()["total"] == 0

    out_movements = await client.get(
        "/api/v1/inventory/movements",
        params={"source_type": "sale"},
        headers=boss_headers,
    )
    assert out_movements.json()["total"] == 0


async def test_sale_rejects_duplicate_parts(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [
                {"part_id": seed_data["part_id"], "quantity": 1},
                {"part_id": seed_data["part_id"], "quantity": 2},
            ],
        },
        headers=boss_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_sale_rejects_missing_customer(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": 999999,
            "items": [{"part_id": seed_data["part_id"], "quantity": 1}],
        },
        headers=boss_headers,
    )

    assert response.status_code == 404
    assert response.json()["code"] == "CUSTOMER_NOT_FOUND"


async def test_sale_with_fixed_price_and_multiple_items(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [
                {"part_id": seed_data["part_id"], "quantity": 2, "price": "24.50"},
                {"part_id": seed_data["low_part_id"], "quantity": 2, "price": "66.00"},
            ],
            "remark": "现场结算",
        },
        headers=boss_headers,
    )

    assert response.status_code == 201, response.text
    order = response.json()
    assert Decimal(order["total_amount"]) == Decimal("181.00")
    assert len(order["items"]) == 2
    assert order["remark"] == "现场结算"


async def test_sale_outbound_supports_three_items(client, seed_data, boss_headers):
    third_part_id = await _create_simple_part(client, boss_headers, "第三测试配件", stock=8)
    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [
                {"part_id": seed_data["part_id"], "quantity": 1},
                {"part_id": seed_data["low_part_id"], "quantity": 2},
                {"part_id": third_part_id, "quantity": 3},
            ],
            "remark": "三种配件一单出库",
        },
        headers=boss_headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert len(body["items"]) == 3
    assert [item["quantity"] for item in body["items"]] == [1, 2, 3]
    assert body["customer_name"] == "王建军"
    assert body["customer_display_name"] == "王建军（开封市杞县邢口镇冷屯村）"
    assert Decimal(body["total_amount"]) == Decimal("25.00") + Decimal("136.00") + Decimal("60.00")


async def test_void_sale_order_restores_stock_and_cost(client, seed_data, boss_headers):
    created = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 4}],
        },
        headers=boss_headers,
    )
    assert created.status_code == 201, created.text
    order = created.json()

    voided = await client.post(f"/api/v1/sales/{order['id']}/void", headers=boss_headers)
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "voided"

    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 10

    returns = await client.get(
        "/api/v1/inventory/movements",
        params={"part_id": seed_data["part_id"], "source_type": "sale_return"},
        headers=boss_headers,
    )
    assert returns.json()["total"] == 1
    assert returns.json()["items"][0]["change_qty"] == 4
    assert returns.json()["items"][0]["source_no"] == order["order_no"]

    sales = await client.get("/api/v1/sales", headers=boss_headers)
    assert sales.json()["total"] == 1
    assert Decimal(sales.json()["total_amount"]) == Decimal("0.00")
    assert sales.json()["items"][0]["status"] == "voided"


async def test_void_purchase_order_removes_stock_and_purchase_amount(client, seed_data, boss_headers):
    created = await client.post(
        "/api/v1/purchases/inbound",
        json={
            "supplier_id": seed_data["supplier_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 5, "price": "13.00"}],
        },
        headers=boss_headers,
    )
    assert created.status_code == 201, created.text
    order = created.json()

    voided = await client.post(f"/api/v1/purchases/{order['id']}/void", headers=boss_headers)
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "voided"

    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 10

    returns = await client.get(
        "/api/v1/inventory/movements",
        params={"part_id": seed_data["part_id"], "source_type": "purchase_return"},
        headers=boss_headers,
    )
    assert returns.json()["total"] == 1
    assert returns.json()["items"][0]["change_qty"] == -5

    purchases = await client.get("/api/v1/purchases", headers=boss_headers)
    assert purchases.json()["total"] == 1
    assert Decimal(purchases.json()["total_amount"]) == Decimal("0.00")
    assert purchases.json()["items"][0]["status"] == "voided"


async def test_partial_sale_return_restores_stock_and_cost(client, seed_data, boss_headers):
    created = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 4}],
        },
        headers=boss_headers,
    )
    assert created.status_code == 201, created.text
    order = created.json()
    sale_item_id = order["items"][0]["id"]

    returned = await client.post(
        f"/api/v1/sales/{order['id']}/returns",
        json={
            "biz_date": "2026-12-01",
            "reason": "客户退回 2 件",
            "items": [{"sale_item_id": sale_item_id, "quantity": 2}],
        },
        headers=boss_headers,
    )
    assert returned.status_code == 201, returned.text
    body = returned.json()
    assert body["sale_order_id"] == order["id"]
    assert body["total_amount"] == "50.00"
    assert body["total_cost"] == "25.00"
    assert body["items"][0]["quantity"] == 2

    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 8

    sales = await client.get("/api/v1/sales", headers=boss_headers)
    listed = next(item for item in sales.json()["items"] if item["id"] == order["id"])
    assert listed["return_status"] == "partial"
    assert listed["items"][0]["returned_quantity"] == 2
    assert listed["items"][0]["returnable_quantity"] == 2

    movements = await client.get(
        "/api/v1/inventory/movements",
        params={"part_id": seed_data["part_id"], "source_type": "sale_return"},
        headers=boss_headers,
    )
    assert movements.json()["total"] == 1
    assert movements.json()["items"][0]["change_qty"] == 2
    assert movements.json()["items"][0]["source_no"] == body["return_no"]

    # 已退 2 件，只剩 2 件可退；再退 3 件必须拒绝
    over = await client.post(
        f"/api/v1/sales/{order['id']}/returns",
        json={
            "reason": "超量退货",
            "items": [{"sale_item_id": sale_item_id, "quantity": 3}],
        },
        headers=boss_headers,
    )
    assert over.status_code == 400
    assert over.json()["code"] == "RETURN_QUANTITY_EXCEEDED"

    blocked_void = await client.post(
        f"/api/v1/sales/{order['id']}/void",
        headers=boss_headers,
    )
    assert blocked_void.status_code == 409
    assert blocked_void.json()["code"] == "ORDER_HAS_RETURNS"

    records = await client.get(
        "/api/v1/inventory/returns",
        params={"kind": "sale"},
        headers=boss_headers,
    )
    assert records.status_code == 200, records.text
    assert records.json()["total"] == 1
    assert records.json()["items"][0]["return_no"] == body["return_no"]
    assert records.json()["items"][0]["item_count"] == 1


async def test_partial_purchase_return_removes_stock(client, seed_data, boss_headers):
    created = await client.post(
        "/api/v1/purchases/inbound",
        json={
            "supplier_id": seed_data["supplier_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 5, "price": "13.00"}],
        },
        headers=boss_headers,
    )
    assert created.status_code == 201, created.text
    order = created.json()
    purchase_item_id = order["items"][0]["id"]

    returned = await client.post(
        f"/api/v1/purchases/{order['id']}/returns",
        json={
            "biz_date": "2026-12-01",
            "reason": "来料不合格退回 2 件",
            "items": [{"purchase_item_id": purchase_item_id, "quantity": 2}],
        },
        headers=boss_headers,
    )
    assert returned.status_code == 201, returned.text
    body = returned.json()
    assert body["total_amount"] == "26.00"
    assert body["items"][0]["quantity"] == 2

    part = await _get_part(client, seed_data["part_id"], boss_headers)
    assert part["stock"] == 13

    movements = await client.get(
        "/api/v1/inventory/movements",
        params={"part_id": seed_data["part_id"], "source_type": "purchase_return"},
        headers=boss_headers,
    )
    assert movements.json()["total"] == 1
    assert movements.json()["items"][0]["change_qty"] == -2

    blocked_void = await client.post(
        f"/api/v1/purchases/{order['id']}/void",
        headers=boss_headers,
    )
    assert blocked_void.status_code == 409
    assert blocked_void.json()["code"] == "ORDER_HAS_RETURNS"


async def test_sale_accepts_decimal_unit_price(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 2, "price": "105.50"}],
        },
        headers=boss_headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["items"][0]["price"] == "105.50"
    assert body["total_amount"] == "211.00"
    assert body["items"][0]["cost_price"] == "12.50"

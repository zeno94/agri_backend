"""客户快速建档与权限测试。"""

from __future__ import annotations

from sqlalchemy import delete, select

from app.models import Module, UserModule


async def test_sale_employee_can_quick_create_customer_without_customers_module(
    client, seed_data, employee_headers, session_factory
):
    async with session_factory() as session:
        module = await session.scalar(select(Module).where(Module.code == "customers"))
        assert module is not None
        await session.execute(
            delete(UserModule).where(
                UserModule.user_id == seed_data["employee_id"],
                UserModule.module_id == module.id,
            )
        )
        await session.commit()

    created = await client.post(
        "/api/v1/customers/quick",
        json={"name": "快速客户", "phone": "13803789999", "town": "邢口镇"},
        headers=employee_headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "快速客户"
    assert created.json()["phone"] == "13803789999"

    # 完整客户管理接口仍然需要 customers 模块
    forbidden = await client.post(
        "/api/v1/customers",
        json={"name": "不能建档客户", "phone": "13803788888"},
        headers=employee_headers,
    )
    assert forbidden.status_code == 403


async def test_quick_create_customer_rejects_duplicate_phone(client, seed_data, boss_headers):
    response = await client.post(
        "/api/v1/customers/quick",
        json={"name": "重复手机号", "phone": "13803780001"},
        headers=boss_headers,
    )
    assert response.status_code == 409
    assert response.json()["code"] == "DUPLICATE_CUSTOMER"


async def test_boss_can_delete_customer_without_history(client, seed_data, boss_headers):
    created = await client.post(
        "/api/v1/customers/quick",
        json={"name": "待删除客户", "phone": "13803787777"},
        headers=boss_headers,
    )
    assert created.status_code == 201, created.text
    customer_id = created.json()["id"]

    deleted = await client.delete(f"/api/v1/customers/{customer_id}", headers=boss_headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["message"] == "客户已删除"

    missing = await client.get(f"/api/v1/customers/{customer_id}", headers=boss_headers)
    assert missing.status_code == 404


async def test_customer_with_orders_cannot_be_deleted(client, seed_data, boss_headers):
    sale = await client.post(
        "/api/v1/sales/outbound",
        json={
            "customer_id": seed_data["customer_id"],
            "items": [{"part_id": seed_data["part_id"], "quantity": 1}],
        },
        headers=boss_headers,
    )
    assert sale.status_code == 201, sale.text

    deleted = await client.delete(
        f"/api/v1/customers/{seed_data['customer_id']}",
        headers=boss_headers,
    )
    assert deleted.status_code == 409
    assert deleted.json()["code"] == "CUSTOMER_HAS_HISTORY"
    assert deleted.json()["detail"]["order_count"] == 1


async def test_only_boss_can_delete_customer(client, seed_data, boss_headers, employee_headers):
    created = await client.post(
        "/api/v1/customers/quick",
        json={"name": "员工不能删", "phone": "13803786666"},
        headers=boss_headers,
    )
    customer_id = created.json()["id"]

    deleted = await client.delete(f"/api/v1/customers/{customer_id}", headers=employee_headers)
    assert deleted.status_code == 403


async def test_inactive_customer_hidden_by_default_and_visible_with_flag(client, seed_data, boss_headers):
    created = await client.post(
        "/api/v1/customers/quick",
        json={"name": "停用测试客户", "phone": "13803785555"},
        headers=boss_headers,
    )
    customer_id = created.json()["id"]

    stopped = await client.patch(
        f"/api/v1/customers/{customer_id}",
        json={"is_active": False},
        headers=boss_headers,
    )
    assert stopped.status_code == 200, stopped.text

    normal = await client.get("/api/v1/customers", params={"page_size": 100}, headers=boss_headers)
    assert all(item["id"] != customer_id for item in normal.json()["items"])

    all_rows = await client.get(
        "/api/v1/customers",
        params={"page_size": 100, "include_inactive": True},
        headers=boss_headers,
    )
    assert any(item["id"] == customer_id and item["is_active"] is False for item in all_rows.json()["items"])

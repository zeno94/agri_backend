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

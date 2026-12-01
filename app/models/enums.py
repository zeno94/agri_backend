"""业务枚举。

数据库中使用 VARCHAR 存储枚举值（配合 CHECK 约束），
相比 MySQL 原生 ENUM 更易扩展、迁移更平滑。
"""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    """员工角色：老板 / 普通员工。"""

    BOSS = "boss"
    EMPLOYEE = "employee"


class OrderStatus(StrEnum):
    """单据状态。

    本期所有入库/出库在创建时即完成（completed）；
    保留 pending 以支持后续「草稿单 / 待审核」流程。
    """

    PENDING = "pending"
    COMPLETED = "completed"
    VOIDED = "voided"


class ChangeType(StrEnum):
    """旧库存流水类型，仅用于历史数据兼容。"""

    IN = "in"
    OUT = "out"
    CHECK = "check"


class MovementSource(StrEnum):
    """V2 库存变动来源。"""

    PURCHASE = "purchase"
    SALE = "sale"
    OPENING = "opening"
    ADJUSTMENT = "adjustment"
    PURCHASE_RETURN = "purchase_return"
    SALE_RETURN = "sale_return"
    LEGACY = "legacy"


class AdjustmentType(StrEnum):
    """库存调整单类型。"""

    OPENING = "opening"
    COUNT_GAIN = "count_gain"
    COUNT_LOSS = "count_loss"
    DAMAGE = "damage"
    OTHER = "other"


class AdjustmentStatus(StrEnum):
    """库存调整单状态。"""

    PENDING = "pending"
    POSTED = "posted"
    VOIDED = "voided"

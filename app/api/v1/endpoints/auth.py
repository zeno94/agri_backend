"""认证接口。

前端统一使用 JSON 登录：POST /api/v1/auth/login，请求体 {"username": "...", "password": "..."}。
Swagger 的 OAuth2 password flow 需要表单格式，因此单独保留 POST /api/v1/auth/login/form，
并把 OAuth2PasswordBearer 的 tokenUrl 指向该表单端点。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.security import OAuth2PasswordRequestForm

from app.api.deps import BearerToken, CacheClient, CurrentUser, DbSession
from app.core import revocation
from app.core.exceptions import AppError
from app.core.security import decode_access_token
from app.schemas.auth import ChangePasswordRequest, LoginRequest, TokenOut
from app.schemas.common import Message
from app.schemas.user import UserOut
from app.services import audit as audit_service
from app.services import auth as auth_service
from app.services import user as user_service

router = APIRouter(prefix="/auth", tags=["认证"])


@router.post(
    "/login",
    response_model=TokenOut,
    summary="登录（JSON）",
    description="前端推荐方式：请求体为 application/json，包含 username 与 password，返回 JWT。",
)
async def login(payload: LoginRequest, request: Request, db: DbSession) -> TokenOut:
    """JSON 登录。

    FastAPI 会根据 LoginRequest 的字段生成 JSON Schema；缺少 username/password 时
    返回统一的 422 VALIDATION_ERROR，而不是 401 或 500。
    """
    return await auth_service.login(db, payload.username, payload.password, request)


@router.post(
    "/login/form",
    response_model=TokenOut,
    summary="登录（OAuth2 表单）",
    description=(
        "标准 OAuth2 password flow（application/x-www-form-urlencoded），"
        "仅供 Swagger Authorize 使用；前端请使用 POST /api/v1/auth/login。"
    ),
)
async def login_form(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    request: Request,
    db: DbSession,
) -> TokenOut:
    return await auth_service.login(db, form.username, form.password, request)


@router.post(
    "/login/json",
    response_model=TokenOut,
    summary="登录（JSON 兼容旧路径）",
    description="兼容旧版前端路径，新前端请直接使用 POST /api/v1/auth/login。",
    deprecated=True,
)
async def login_json(payload: LoginRequest, request: Request, db: DbSession) -> TokenOut:
    return await auth_service.login(db, payload.username, payload.password, request)


@router.post(
    "/logout",
    response_model=Message,
    summary="退出登录（吊销当前 Token）",
    description=(
        "把当前 Token 的 jti 写入 Redis 吊销名单，TTL 等于该 Token 的剩余寿命，到期自动清理。"
        "吊销后同一 Token 再次请求会返回 401 TOKEN_REVOKED。"
    ),
)
async def logout(
    request: Request,
    db: DbSession,
    current_user: CurrentUser,
    cache: CacheClient,
    token: BearerToken,
) -> Message:
    revoked = False
    if token:
        try:
            payload = decode_access_token(token)
        except AppError:
            payload = None
        if payload is not None:
            revoked = await revocation.revoke_token(cache, payload)

    await audit_service.record(
        db,
        user=current_user,
        action="auth.logout",
        module="auth",
        method="POST",
        path=request.url.path,
        detail={"token_revoked": revoked},
        request=request,
        commit=True,
    )
    return Message(message="已退出登录，当前凭证已失效" if revoked else "已退出登录")


@router.get("/me", response_model=UserOut, summary="当前登录用户信息")
async def read_current_user(db: DbSession, current_user: CurrentUser) -> UserOut:
    return await user_service.get_profile(db, current_user)


@router.post(
    "/change-password",
    response_model=Message,
    summary="员工自助修改密码",
    description="校验当前密码后更新密码，并吊销该用户全部旧 Token；前端需要重新登录。",
)
async def change_password(
    payload: ChangePasswordRequest,
    db: DbSession,
    current_user: CurrentUser,
    cache: CacheClient,
) -> Message:
    await auth_service.change_password(
        db,
        user=current_user,
        current_password=payload.current_password,
        new_password=payload.new_password,
        cache=cache,
    )
    return Message(message="密码已修改，请使用新密码重新登录")

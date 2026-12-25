"""认证相关接口"""
from fastapi import APIRouter, Depends, Header, HTTPException, Request

from backend import auth
from backend import ratelimit
from backend import database as db
from backend.repositories import users as users_repo
from backend.schemas.auth import LoginRequest, RegisterRequest
from config import ROLES

router = APIRouter(prefix="/api/auth", tags=["auth"])

# 限流参数
LOGIN_LIMIT, LOGIN_WINDOW = 10, 300      # 同一 IP+账号：5 分钟内最多 10 次
REGISTER_LIMIT, REGISTER_WINDOW = 8, 3600  # 同一 IP：1 小时内最多注册 8 个账号


def _client_ip(request: Request) -> str:
    return (request.client.host if request.client else "") or "unknown"


def current_user(request: Request, authorization: str = Header(default="")):
    token = ""
    if authorization.startswith("Bearer "):
        token = authorization[7:]
    if not token:
        raise HTTPException(status_code=401, detail="未登录")
    user = auth.get_user_by_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="会话无效或已过期")
    route = getattr(request.scope.get("route"), "path", "")
    auth.audit(user, "access", f"{request.method} {route}")
    return user


@router.post("/login")
def login(payload: LoginRequest, request: Request):
    username = payload.username
    password = payload.password
    ip = _client_ip(request)

    key = f"login:{ip}:{username}"
    if not ratelimit.allow(key, LOGIN_LIMIT, LOGIN_WINDOW):
        raise HTTPException(
            status_code=429,
            detail=f"登录尝试过于频繁，请 {ratelimit.retry_after(key, LOGIN_WINDOW) // 60 + 1} 分钟后再试")

    user = users_repo.find_by_username(username, with_password=True)
    if not user or not auth.verify_password(password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    # 旧哈希（单轮 SHA-256）在登录成功时静默升级为 PBKDF2
    if auth.needs_rehash(user["password_hash"]):
        try:
            users_repo.update_password_hash(user["id"], auth.hash_password(password))
        except Exception:
            pass

    ratelimit.reset(key)
    token = auth.create_session(user["id"])
    user.pop("password_hash", None)
    auth.audit(user, "login", f"用户 {username} 登录系统")
    return {"token": token, "user": user}


@router.post("/register")
def register(payload: RegisterRequest, request: Request):
    """公开注册仅开放学员角色；教师和管理员账号由管理员创建。

    用户名长度/空格/角色白名单等校验已迁到 backend.schemas.auth.RegisterRequest
    （失败统一 400 + 中文 detail，见 backend/validation.py）。
    """
    ip = _client_ip(request)
    if not ratelimit.allow(f"register:{ip}", REGISTER_LIMIT, REGISTER_WINDOW):
        raise HTTPException(status_code=429, detail="注册过于频繁，请稍后再试")

    username = payload.username
    password = payload.password
    name = payload.name or username
    role = payload.role
    if users_repo.exists_username(username):
        raise HTTPException(status_code=409, detail="用户名已存在")
    uid = users_repo.create(
        db.gen_id("user"), username=username,
        password_hash=auth.hash_password(password), name=name[:64], role=role,
        organization=payload.organization[:128],
        phone=payload.phone[:32], created_at=db.now(),
    )
    user = users_repo.get(uid)
    token = auth.create_session(uid)
    auth.audit(user, "register", f"新用户注册 {username}({ROLES[role]})")
    return {"token": token, "user": user}


@router.post("/logout")
def logout(user=Depends(current_user),
           authorization: str = Header(default="")):
    token = authorization[7:] if authorization.startswith("Bearer ") else ""
    auth.destroy_session(token)
    return {"ok": True}


@router.get("/me")
def me(user=Depends(current_user)):
    return {"user": user}

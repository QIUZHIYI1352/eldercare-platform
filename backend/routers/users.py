"""用户管理接口"""
import logging

from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend import database as db
from backend.repositories import classes as classes_repo
from backend.repositories import users as users_repo
from backend.roles import NURSING_STUDENT
from config import ROLES
from .auth_router import current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/users", tags=["users"])


@router.get("")
def list_users(user=Depends(current_user)):
    auth.require_role(user, ["admin"])
    rows = users_repo.list_all()
    # 隐私脱敏：这里仅管理员可看，但仍提供 masked 形式供前端直接展示
    for r in rows:
        r["phone_masked"] = auth.mask_info(r.get("phone") or "")
    return {"items": rows}


@router.post("")
def create_user(payload: dict, user=Depends(current_user)):
    auth.require_role(user, ["admin"])
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名与密码必填")
    if len(username) < 3 or len(username) > 64:
        raise HTTPException(status_code=400, detail="用户名长度需在 3~64 位之间")
    if any(ch.isspace() for ch in username):
        raise HTTPException(status_code=400, detail="用户名不能包含空格")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")
    if users_repo.exists_username(username):
        raise HTTPException(status_code=409, detail="用户名已存在")
    role = payload.get("role") or NURSING_STUDENT
    if role not in ROLES:
        raise HTTPException(status_code=400, detail="非法角色")
    uid = users_repo.create(
        db.gen_id("user"), username=username,
        password_hash=auth.hash_password(password),
        name=(payload.get("name") or username)[:64], role=role,
        organization=(payload.get("organization") or "")[:128],
        phone=(payload.get("phone") or "")[:32], created_at=db.now(),
    )
    auth.audit(user, "create_user", f"创建用户 {username}({ROLES[role]})")
    return {"id": uid}


@router.delete("/{uid}")
def delete_user(uid: str, user=Depends(current_user)):
    auth.require_role(user, ["admin"])
    if uid == user["id"]:
        raise HTTPException(status_code=400, detail="不能删除当前登录的管理员账号")
    # 用户 + 会话 + 班级关系三张表必须一起成功：单句提交的话，中途失败会
    # 留下「用户已删、会话还在」的幽灵登录态（旧 token 仍能通过鉴权）。
    try:
        with db.transaction():
            users_repo.delete(uid)
            users_repo.delete_sessions_of(uid)
            classes_repo.remove_memberships_of(uid)
    except Exception:
        logging.getLogger(__name__).exception("删除用户失败 uid=%s", uid)
        raise HTTPException(status_code=500, detail="删除用户失败，请查看服务端日志")
    auth.audit(user, "delete_user", f"删除用户 {uid}")
    return {"ok": True}

"""班级管理：班级 CRUD + 学员按账号加入/移除"""
from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend import database as db
from backend.repositories import classes as classes_repo
from backend.repositories import users as users_repo
from .auth_router import current_user
from .tasks import TEACHER_ROLES, STUDENT_ROLES, can_manage

router = APIRouter(prefix="/api/classes", tags=["classes"])


@router.get("")
def list_classes(user=Depends(current_user)):
    if user["role"] not in TEACHER_ROLES:
        raise HTTPException(status_code=403, detail="无权限")
    # admin 看全部（owner=None），普通教师只看自己的。
    owner = None if user["role"] == "admin" else user["id"]
    return {"items": classes_repo.list_for_owner(owner)}


@router.post("")
def create_class(payload: dict, user=Depends(current_user)):
    if user["role"] not in TEACHER_ROLES:
        raise HTTPException(status_code=403, detail="无权限")
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="班级名称必填")
    cid = classes_repo.create(
        db.gen_id("cls"), name=name, owner_user_id=user["id"],
        description=payload.get("description") or "", created_at=db.now(),
    )
    auth.audit(user, "create_class", f"创建班级 {name}")
    return {"id": cid}


def _get_class(cid, user):
    row = classes_repo.get(cid)
    if not row:
        raise HTTPException(status_code=404, detail="班级不存在")
    if not can_manage(user, row["owner_user_id"]):
        raise HTTPException(status_code=403, detail="无权限")
    return row


@router.put("/{cid}")
def update_class(cid: str, payload: dict, user=Depends(current_user)):
    row = _get_class(cid, user)
    classes_repo.update(
        cid,
        name=(payload.get("name") or row["name"]).strip(),
        description=payload.get("description") or row["description"],
    )
    auth.audit(user, "update_class", f"更新班级 {row['name']}")
    return {"ok": True}


@router.delete("/{cid}")
def delete_class(cid: str, user=Depends(current_user)):
    row = _get_class(cid, user)
    # 班级 + 成员关系必须一起成功：否则会留下「班级没了、成员关系还在」
    # 的孤儿行，之后按 class_id 取人会读到不存在的班级。
    with db.transaction():
        classes_repo.remove_all_members(cid)
        classes_repo.delete(cid)
    auth.audit(user, "delete_class", f"删除班级 {row['name']}")
    return {"ok": True}


@router.get("/{cid}/members")
def list_members(cid: str, user=Depends(current_user)):
    _get_class(cid, user)
    return {"items": classes_repo.list_members(cid)}


@router.post("/{cid}/members")
def add_members(cid: str, payload: dict, user=Depends(current_user)):
    _get_class(cid, user)
    usernames = [(u or "").strip() for u in payload.get("usernames") or []]
    usernames = [u for u in usernames if u]
    added, errors = [], []
    for uname in usernames:
        row = users_repo.find_by_username(uname)
        if not row:
            errors.append(f"账号不存在: {uname}")
            continue
        if row["role"] not in STUDENT_ROLES:
            errors.append(f"非学员账号: {uname}")
            continue
        if classes_repo.has_member(cid, row["id"]):
            continue
        classes_repo.add_member(cid, row["id"], db.now())
        added.append(uname)
    auth.audit(user, "add_class_members", f"班级 {cid} 加入学员 {len(added)} 人")
    return {"added": added, "errors": errors}


@router.delete("/{cid}/members/{uid}")
def remove_member(cid: str, uid: str, user=Depends(current_user)):
    _get_class(cid, user)
    classes_repo.remove_member(cid, uid)
    return {"ok": True}

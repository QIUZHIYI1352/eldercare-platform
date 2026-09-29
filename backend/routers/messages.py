"""站内消息：教师发起一对一对话，学员仅可回复；教师可发私密备注（kind=note）"""
from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend import database as db
from backend.repositories import messages as messages_repo
from backend.repositories import users as users_repo
from .auth_router import current_user
from .tasks import TEACHER_ROLES, STUDENT_ROLES

router = APIRouter(prefix="/api/messages", tags=["messages"])
# 图片不能带 Authorization 头时用查询参数鉴权，见 monitoring.py 的同名说明；
# 这里保留常量以便与本模块既有导入方兼容。
NOTE_KIND = "note"


def _is_teacher(user):
    return user["role"] in TEACHER_ROLES


def _user_brief(uid):
    """取用户的展示摘要（id/name/username/role），不存在返回 None。"""
    row = users_repo.get(uid)
    if not row:
        return None
    return {"id": row["id"], "name": row["name"], "username": row["username"],
            "role": row["role"]}


@router.get("/conversations")
def conversations(user=Depends(current_user)):
    rows = messages_repo.list_involving(user["id"])
    is_teacher = _is_teacher(user)
    seen, out = set(), []
    for m in rows:
        if not is_teacher and m["kind"] == NOTE_KIND:
            continue
        other = m["to_user_id"] if m["from_user_id"] == user["id"] else m["from_user_id"]
        if other in seen:
            continue
        seen.add(other)
        brief = _user_brief(other)
        if not brief:
            continue
        brief["last_body"] = m["body"]
        brief["last_at"] = m["created_at"]
        brief["last_kind"] = m["kind"]
        brief["unread"] = messages_repo.unread_of(user["id"], other)
        out.append(brief)
    return {"items": out}


@router.get("/unread-count")
def unread_count(user=Depends(current_user)):
    return {"count": messages_repo.count_unread(user["id"])}


@router.get("/thread/{uid}")
def thread(uid: str, user=Depends(current_user)):
    brief = _user_brief(uid)
    if not brief:
        raise HTTPException(status_code=404, detail="用户不存在")
    rows = messages_repo.list_pair(user["id"], uid)
    if not _is_teacher(user):
        rows = [m for m in rows if m["kind"] != NOTE_KIND]
    now = db.now()
    for m in rows:
        if m["to_user_id"] == user["id"] and not m["read_at"]:
            messages_repo.mark_read(m["id"], now)
            m["read_at"] = now
    return {"user": brief, "items": rows}


@router.post("")
def send(payload: dict, user=Depends(current_user)):
    to_user_id = payload.get("to_user_id") or ""
    body = (payload.get("body") or "").strip()
    kind = payload.get("kind") or "message"
    if not to_user_id or not body:
        raise HTTPException(status_code=400, detail="请填写接收人与消息内容")
    if len(body) > 1000:
        raise HTTPException(status_code=400, detail="消息内容过长（上限 1000 字）")
    target = _user_brief(to_user_id)
    if not target:
        raise HTTPException(status_code=404, detail="接收人不存在")
    if _is_teacher(user):
        if target["role"] not in STUDENT_ROLES:
            raise HTTPException(status_code=400, detail="只能向学员发送消息")
        if kind not in ("message", NOTE_KIND):
            raise HTTPException(status_code=400, detail="非法消息类型")
        if user["role"] != "admin" and not _shares_class(to_user_id, user["id"]):
            raise HTTPException(status_code=403, detail="该学员不在你的班级中")
    else:
        if target["role"] not in TEACHER_ROLES:
            raise HTTPException(status_code=400, detail="只能回复教师")
        if not messages_repo.exists_pair(user["id"], to_user_id):
            raise HTTPException(status_code=403, detail="暂无可回复的对话，请等待教师联系")
        kind = "message"
    mid = messages_repo.create(
        db.gen_id("msg"), from_user_id=user["id"], to_user_id=to_user_id,
        body=body, kind=kind, created_at=db.now(),
        related_record_id=payload.get("related_record_id") or "",
    )
    if kind == "message":
        auth.audit(user, "send_message", f"发送消息给 {target['username']}")
    return {"id": mid}


def _shares_class(student_id, teacher_id):
    """该学员是否在教师（teacher_id）拥有的任一班级里。"""
    from backend.repositories import classes as classes_repo
    return classes_repo.shares_teacher(student_id, teacher_id)

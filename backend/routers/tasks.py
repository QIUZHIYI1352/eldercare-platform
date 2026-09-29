"""任务接口：教师发布/管理任务，学员查看我的任务"""
from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend import database as db
from backend.repositories import classes as classes_repo
from backend.repositories import processes as processes_repo
from backend.repositories import tasks as tasks_repo
# 角色集合的唯一来源是 backend.roles。这里继续导出同名常量，
# 以兼容既有 `from .tasks import TEACHER_ROLES` 的调用方，不再在本文件定义。
from backend.roles import STUDENT_ROLES, TEACHER_ROLES
from .auth_router import current_user

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def can_manage(user, owner_id):
    """admin 可管理全部；普通教师只能管理自己创建的；其余角色无权限。

    这是**权限判据**，不是数据访问，所以留在路由层；但「取班级 owner」这件事
    已下沉到仓储（`classes_repo.owner_of`）。
    """
    if user.get("role") == "admin":
        return True
    return user.get("role") in TEACHER_ROLES and user.get("id") == owner_id


# 判定已搬进仓储（`tasks_repo.task_state`）。这里保留同名别名，
# 既有导入方（含测试）不必改；实现只有一份。
task_state_for = tasks_repo.task_state


def _require_class_manage(user, class_id):
    """取班级并校验「当前用户可管理它」，不通过就抛 403。"""
    owner_id = classes_repo.owner_of(class_id)
    if owner_id is None or not can_manage(user, owner_id):
        raise HTTPException(status_code=403, detail="无权限")


def _get_task(tid, user):
    row = tasks_repo.get(tid)
    if not row:
        raise HTTPException(status_code=404, detail="任务不存在")
    _require_class_manage(user, row["class_id"])
    return row


@router.get("")
def list_tasks(user=Depends(current_user)):
    if user["role"] not in TEACHER_ROLES:
        raise HTTPException(status_code=403, detail="无权限")
    # admin 看全部（owner=None），普通教师只看自己建的班级下的任务。
    owner = None if user["role"] == "admin" else user["id"]
    return {"items": tasks_repo.list_for_teacher(owner)}


@router.post("")
def create_task(payload: dict, user=Depends(current_user)):
    if user["role"] not in TEACHER_ROLES:
        raise HTTPException(status_code=403, detail="无权限")
    class_id = payload.get("class_id") or ""
    process_id = payload.get("process_id") or ""
    _require_class_manage(user, class_id)
    if not processes_repo.exists(process_id):
        raise HTTPException(status_code=400, detail="流程不存在")
    title = (payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="任务标题必填")
    deadline = int(payload.get("deadline") or 0)
    if not deadline:
        raise HTTPException(status_code=400, detail="截止时间必填")
    tid = tasks_repo.create(
        db.gen_id("task"), class_id=class_id, process_id=process_id,
        title=title, description=payload.get("description") or "",
        deadline=deadline, created_by=user["id"], created_at=db.now(),
    )
    auth.audit(user, "create_task", f"发布任务 {title}")
    return {"id": tid}


@router.put("/{tid}")
def update_task(tid: str, payload: dict, user=Depends(current_user)):
    row = _get_task(tid, user)
    tasks_repo.update(
        tid,
        title=(payload.get("title") or row["title"]).strip(),
        description=payload.get("description", row["description"]),
        deadline=int(payload.get("deadline") or row["deadline"]),
        status=payload.get("status") or row["status"],
    )
    auth.audit(user, "update_task", f"更新任务 {row['title']}")
    return {"ok": True}


@router.delete("/{tid}")
def delete_task(tid: str, user=Depends(current_user)):
    row = _get_task(tid, user)
    tasks_repo.delete(tid)
    auth.audit(user, "delete_task", f"删除任务 {row['title']}")
    return {"ok": True}


@router.get("/mine")
def my_tasks(user=Depends(current_user)):
    if user["role"] not in STUDENT_ROLES:
        raise HTTPException(status_code=403, detail="无权限")
    return {"items": tasks_repo.list_for_student(user["id"], db.now())}

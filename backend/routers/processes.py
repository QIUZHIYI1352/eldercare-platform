"""护理流程（培训标准）接口"""
from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend import database as db
from backend.repositories import processes as processes_repo
from backend.schemas.processes import ProcessCreate, ProcessUpdate
from .auth_router import current_user
from .tasks import TEACHER_ROLES

router = APIRouter(prefix="/api/processes", tags=["processes"])


def _require_manager(user):
    """护理流程是培训标准，只有教师/管理员可维护；所有登录用户可读取。"""
    if user["role"] not in TEACHER_ROLES:
        raise HTTPException(status_code=403, detail="仅教师或管理员可维护培训标准流程")


@router.get("")
def list_processes(user=Depends(current_user)):
    return {"items": processes_repo.list_with_step_count(newest_first=True)}


@router.get("/{pid}")
def get_process(pid: str, user=Depends(current_user)):
    row = processes_repo.get(pid)
    if not row:
        raise HTTPException(status_code=404, detail="流程不存在")
    return row


@router.post("")
def create_process(payload: ProcessCreate, user=Depends(current_user)):
    _require_manager(user)
    pid = processes_repo.create(
        db.gen_id("proc"), name=payload.name,
        category=payload.category or "基础护理",
        description=payload.description,
        steps=payload.steps,
        created_by=user["id"], created_at=db.now(),
    )
    auth.audit(user, "create_process", f"创建护理流程 {payload.name}")
    return {"id": pid}


@router.put("/{pid}")
def update_process(pid: str, payload: ProcessUpdate, user=Depends(current_user)):
    _require_manager(user)
    row = processes_repo.get(pid)
    if not row:
        raise HTTPException(status_code=404, detail="流程不存在")
    processes_repo.update(
        pid,
        name=payload.name or row["name"],
        category=payload.category or row["category"],
        description=(payload.description if payload.description is not None
                     else row["description"]),
        # steps 为 None 表示「不传」→ 回填**已解码**的 row["steps"]（仓储层保证），
        # 不是原始 JSON 字符串——否则会把字符串再 dump 一遍。
        steps=(payload.steps if payload.steps is not None else row["steps"]),
    )
    auth.audit(user, "update_process", f"更新护理流程 {row['name']}")
    return {"ok": True}


@router.delete("/{pid}")
def delete_process(pid: str, user=Depends(current_user)):
    _require_manager(user)
    processes_repo.delete(pid)
    auth.audit(user, "delete_process", f"删除护理流程 {pid}")
    return {"ok": True}

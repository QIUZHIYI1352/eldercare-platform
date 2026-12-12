"""动作对比：采集会话 + 报告（总分、每步得分、遗漏/顺序错误）"""
import bisect
import logging

from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend.repositories import actions as actions_repo
from backend.repositories import devices as devices_repo
from backend.repositories import motion_capture_records as records_repo
from backend.repositories import processes as processes_repo
from backend.repositories import tasks as tasks_repo
from backend.roles import TEACHER_ROLES
from backend.schemas.assessment import AssessmentSessionStart, SegmentsUpdate
from backend.vision.assessment import build_assessment
from backend.vision.monitor_session import manager
from backend.vision.session_security import (
    SessionLimitError, frame_tokens, resolve_request_source,
)
from .auth_router import current_user
from .tasks import STUDENT_ROLES

router = APIRouter(prefix="/api/assessment", tags=["assessment"])


def _load_actions():
    # 数据访问已下沉到仓储层（原先这段取数+decode 在 5 个文件里各写一遍）
    return actions_repo.list_all()


def _actions_map_for(actions):
    return {a["id"]: a for a in actions}


@router.post("/sessions")
def start_session(payload: AssessmentSessionStart, user=Depends(current_user)):
    try:
        source = resolve_request_source(payload.device_id, payload.source, devices_repo)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    process_id = payload.process_id
    task_id = payload.task_id
    if task_id:
        # 任务模式：服务端校验归属并解析流程，忽略客户端 process_id
        if not tasks_repo.is_available(task_id):
            raise HTTPException(status_code=400, detail="任务不存在或未发布")
        task = tasks_repo.get(task_id)
        if user["role"] not in STUDENT_ROLES:
            raise HTTPException(status_code=403, detail="仅学员可执行任务")
        if not tasks_repo.is_member(task["class_id"], user["id"]):
            raise HTTPException(status_code=403, detail="你不在该任务班级中")
        process = processes_repo.get(task["process_id"])
        if not process:
            raise HTTPException(status_code=400, detail="任务绑定的流程不存在")
    else:
        process = processes_repo.get(process_id)
        if not process:
            raise HTTPException(status_code=400, detail="请选择有效的护理流程")
    actions = _load_actions()
    try:
        sid = manager.start(source, process, actions, user["id"], task_id, assess=True)
    except SessionLimitError as e:
        raise HTTPException(status_code=429, detail=str(e))
    except Exception:
        # 不回传异常原文，避免泄露内部细节；细节进日志。
        logging.getLogger(__name__).exception("启动动作对比失败")
        raise HTTPException(status_code=500, detail="动作对比启动失败，请查看服务端日志")
    auth.audit(user, "start_assessment", f"动作对比 流程={process['name']} 设备={payload.device_id}")
    return {"session_id": sid, "frame_token": frame_tokens.issue(sid, user["id"]),
            "process_id": process["id"],
            "process_name": process["name"]}


@router.delete("/sessions/{sid}")
def stop_session(sid: str, user=Depends(current_user)):
    sess = manager.get(sid)
    if sess is None:
        raise HTTPException(status_code=404, detail="会话不存在或已结束")
    if user["role"] not in TEACHER_ROLES and sess.user_id != user["id"]:
        raise HTTPException(status_code=403, detail="无权结束该会话")
    manager.stop(sid)
    record_id = sess.wait_finished(6.0)
    return {"record_id": record_id}


@router.get("/records")
def list_records(user=Depends(current_user)):
    # 教师看全部（user_id=None），其余只看自己的。
    viewer = None if user["role"] in TEACHER_ROLES else user["id"]
    rows = records_repo.list_recent(viewer)
    for r in rows:
        r["user_name"] = auth.mask_info(r.get("user_name") or "")
    return {"items": rows}


@router.get("/records/{rid}")
def get_record(rid: str, user=Depends(current_user)):
    row = records_repo.get_detail(rid)
    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")
    if user["role"] not in TEACHER_ROLES and row["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="无权查看该记录")
    row.pop("frames", None)
    if user["role"] not in TEACHER_ROLES:
        row.pop("user_id", None)
    return row


def _nearest_index(ts_list, target):
    if not ts_list:
        return 0
    i = bisect.bisect_left(ts_list, target)
    if i >= len(ts_list):
        return len(ts_list) - 1
    if i == 0:
        return 0
    return i if abs(ts_list[i] - target) < abs(ts_list[i - 1] - target) else i - 1


@router.put("/records/{rid}/segments")
def update_segments(rid: str, payload: SegmentsUpdate, user=Depends(current_user)):
    row = records_repo.get(rid)
    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")
    if user["role"] not in TEACHER_ROLES and row["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="无权修改该记录")

    frames = row["frames"]
    ts = frames.get("ts") or []
    steps = row["steps"]
    segments = row["segments"]
    by_order = {s["order"]: s for s in segments}
    changes = payload.changes
    if not ts:
        raise HTTPException(status_code=400, detail="该记录无帧数据，无法调整边界")

    for order, ch in changes.items():
        seg = by_order.get(order)
        if not seg or seg["result"] != "matched":
            continue
        start = _nearest_index(ts, ch.start_ts)
        end = _nearest_index(ts, ch.end_ts)
        start, end = min(start, end), max(start, end)
        end = min(end, len(ts) - 1)
        seg["start_idx"], seg["end_idx"] = start, end
        seg["start_ts"] = round(ts[start], 2)
        seg["end_ts"] = round(ts[end], 2)

    actions = _actions_map_for(_load_actions())
    events = sorted(
        ({"action_id": s["action_id"], "start_idx": s["start_idx"],
          "end_idx": s["end_idx"]}
         for s in segments if s["start_idx"] is not None),
        key=lambda e: (e["start_idx"], e["end_idx"]),
    )
    _, new_segments, score = build_assessment(steps, actions, events, frames)
    records_repo.update_result(rid, segments=new_segments, score=score)
    out = records_repo.get_detail(rid)
    out.pop("frames", None)
    return out

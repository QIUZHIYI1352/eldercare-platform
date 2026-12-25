"""教师端：实时预警看板 + 学员档案聚合"""
from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend import database as db
from backend.repositories import classes as classes_repo
from backend.repositories.scope import can_read
from backend.repositories import dashboard as dashboard_repo
from backend.repositories import settings as settings_repo
from backend.repositories import users as users_repo
from backend.schemas.dashboard import ThresholdsUpdate
from backend.vision.monitor_session import manager
from .auth_router import current_user
from .tasks import TEACHER_ROLES, can_manage

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])
teacher_router = APIRouter(prefix="/api/teacher", tags=["teacher"])


def _teacher_only(user):
    if user["role"] not in TEACHER_ROLES:
        raise HTTPException(status_code=403, detail="无权限")


def _segment_counts(row):
    """从 segments 推出 (missed, order_errors) 两个计数。"""
    segs = row.get("segments") or []
    if isinstance(segs, str):
        segs = db.json_load(segs, [])
    return (sum(1 for s in segs if s.get("result") == "missed"),
            sum(1 for s in segs if s.get("result") == "order_error"))


@router.get("/live")
def live(user=Depends(current_user)):
    _teacher_only(user)
    is_admin = user["role"] == "admin"
    sessions = _live_sessions(user, is_admin)
    alerts = _alert_list(is_admin, user["id"])
    return {"sessions": sessions,
            "alerts": alerts[:dashboard_repo.ALERT_SHOW_LIMIT],
            "thresholds": manager_thresholds()}


def _live_sessions(user, is_admin):
    """当前正在进行的动作对比会话（教师只看自己班级的）。"""
    sessions = []
    for sid in manager.list_sessions():
        sess = manager.get(sid)
        # assess 模式 + 仍在运行，才进看板；自由练习不进预警看板。
        if sess is None or not sess.assess or sess._running is False:
            continue
        st = sess.get_state()
        class_name = task_name = ""
        if sess.task_id:
            t = dashboard_repo.task_owner_info(sess.task_id)
            if not t:
                continue
            if not can_read(user, sess.user_id, sess.task_id):
                continue
            task_name, class_name = t["title"], t["class_name"]
        elif not is_admin:
            continue  # 自由练习仅 admin 看板可见
        u = users_repo.get(sess.user_id) if sess.user_id else None
        sessions.append({
            "session_id": sid,
            "user_id": sess.user_id,
            "user_name": (u or {}).get("name", "") if sess.user_id else "自由练习",
            "task_name": task_name, "class_name": class_name,
            "process_name": sess.process.get("name", ""),
            "score": st.get("score"), "current_step": st.get("current_step"),
            "step_stay": st.get("step_stay", 0),
            "off_screen": st.get("off_screen", 0),
            "alert_level": st.get("alert_level", "ok"),
        })
    return sessions


def _alert_list(is_admin, owner_user_id):
    """分数低或有遗漏/顺序错误的记录，转成预警条目。"""
    alerts = []
    for r in dashboard_repo.alerts(is_admin, owner_user_id):
        missed, order_err = _segment_counts(r)
        if (r["score"] is not None and r["score"] < 60) or missed or order_err:
            alerts.append({
                "record_id": r["id"], "user_id": r["user_id"],
                "user_name": r["user_name"] or "",
                "class_name": r["class_name"] or "",
                "task_name": r["task_name"] or "",
                "score": r["score"], "missed": missed, "order_errors": order_err,
                "started_at": r["started_at"],
            })
    return alerts


THRESHOLD_KEYS = {"step_warn": "alert_step_warn",
                  "step_crit": "alert_step_crit",
                  "off": "alert_off_seconds"}
DEFAULT_THRESHOLDS = {"step_warn": 30, "step_crit": 60, "off": 5}


def manager_thresholds():
    """预警阈值：存在 privacy_settings 里（键名 alert_*）。"""
    out = {}
    for name, key in THRESHOLD_KEYS.items():
        try:
            out[name] = int(settings_repo.get_setting(key, DEFAULT_THRESHOLDS[name]))
        except (TypeError, ValueError):
            out[name] = DEFAULT_THRESHOLDS[name]
    return out


@router.get("/thresholds")
def get_thresholds(user=Depends(current_user)):
    _teacher_only(user)
    return manager_thresholds()


@router.put("/thresholds")
def update_thresholds(payload: ThresholdsUpdate, user=Depends(current_user)):
    _teacher_only(user)
    now = db.now()
    provided = payload.provided()
    for name, value in provided.items():
        settings_repo.upsert_setting(THRESHOLD_KEYS[name], str(int(value)), now)
    auth.audit(user, "update_alert_thresholds", f"更新预警阈值 {provided}")
    return manager_thresholds()


def _visible_class(cid, user):
    cls = classes_repo.get(cid)
    if not cls or not can_manage(user, cls["owner_user_id"]):
        raise HTTPException(status_code=403, detail="无权限")
    return cls


@teacher_router.get("/students")
def students(class_id: str, q: str = "", sort: str = "name",
             user=Depends(current_user)):
    _teacher_only(user)
    _visible_class(class_id, user)
    return {"items": dashboard_repo.students_in_class(class_id, q, sort)}


@teacher_router.get("/students/{uid}/records")
def student_records(uid: str, user=Depends(current_user)):
    _teacher_only(user)
    if user["role"] != "admin" and not classes_repo.shares_teacher(uid, user["id"]):
        raise HTTPException(status_code=403, detail="该学员不在你的班级中")
    rows = dashboard_repo.student_records(uid, teacher=None if user["role"] == "admin" else user["id"])
    for r in rows:
        r["missed"], r["order_errors"] = _segment_counts(r)
        r.pop("segments", None)
    return {"items": rows}

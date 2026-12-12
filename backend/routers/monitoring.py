"""监控记录 + 实时动作识别状态接口"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.responses import JSONResponse

from backend import auth
from backend import database as db
from backend.repositories import actions as actions_repo
from backend.repositories import devices as devices_repo
from backend.repositories import monitoring_records as records_repo
from backend.repositories import processes as processes_repo
from backend.roles import VIEW_ALL_SESSIONS_ROLES
from backend.schemas.monitoring import (MonitorSessionStart,
                                        MonitoringRecordCreate,
                                        MonitoringRecordFinish)
from backend.vision.monitor_session import manager
from backend.vision.session_security import (
    SessionLimitError, frame_tokens, resolve_request_source,
)
from .auth_router import current_user

router = APIRouter(prefix="/api/monitoring", tags=["monitoring"])


@router.get("/records")
def list_records(user=Depends(current_user)):
    viewer = None if user["role"] in VIEW_ALL_SESSIONS_ROLES else user["id"]
    return {"items": records_repo.list_recent(user_id=viewer)}


@router.post("/records")
def create_record(payload: MonitoringRecordCreate, user=Depends(current_user)):
    rid = records_repo.start(
        db.gen_id("mon"),
        device_id=payload.device_id, process_id=payload.process_id,
        user_id=user["id"], started_at=db.now(),
    )
    return {"id": rid}


@router.post("/records/{rid}/finish")
def finish_record(rid: str, payload: MonitoringRecordFinish, user=Depends(current_user)):
    row = records_repo.get(rid)
    if not row:
        raise HTTPException(status_code=404, detail="监控记录不存在")
    if user["role"] not in VIEW_ALL_SESSIONS_ROLES and row["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="无权修改该记录")
    if row["status"] != "running":
        raise HTTPException(status_code=409, detail="该监控记录已结束")
    records_repo.finish(
        rid, ended_at=db.now(),
        detected_actions=payload.detected_actions,
        missed_steps=payload.missed_steps,
        completed_steps=payload.completed_steps,
    )
    return {"ok": True}


@router.get("/live/state")
def live_state(user=Depends(current_user)):
    """返回当前实时识别所需的静态配置（动作模板、流程），供前端/引擎使用。

    动作模板用 summary 形状（template_data 换成 template_frames /
    template_threshold）：这是「供前端展示与静态配置」的接口，
    序列模板的完整 vectors 可能上千帧 × 16 维，全量返回会让响应体失控。
    需要完整模板数据的调用方走 GET /api/actions/{aid}。
    本接口目前没有前端调用方，改形状不影响既有页面。
    """
    actions = actions_repo.list_all(summary=True, newest_first=True)
    processes = processes_repo.list_brief()
    return {"actions": actions, "processes": processes}


# ---------- Web 内嵌实时监控会话 ----------

@router.post("/sessions")
def start_session(payload: MonitorSessionStart, user=Depends(current_user)):
    """创建监控会话：客户端只能选择已登记的视频设备。"""
    try:
        source = resolve_request_source(payload.device_id, payload.source, devices_repo)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    process_id = payload.process_id
    process = processes_repo.get(process_id)
    if not process:
        raise HTTPException(status_code=400, detail="请选择有效的护理流程")
    actions = actions_repo.list_all()
    try:
        sid = manager.start(source, process, actions, user["id"])
    except SessionLimitError as e:
        raise HTTPException(status_code=429, detail=str(e))
    except Exception:
        # 不回传异常原文：那会泄露路径、设备地址等内部细节。细节进日志。
        logging.getLogger(__name__).exception("启动实时监控失败")
        raise HTTPException(status_code=500, detail="监控启动失败，请查看服务端日志")
    auth.audit(user, "start_monitor", f"启动实时监控 流程={process['name']} 设备={payload.device_id}")
    return {"session_id": sid, "frame_token": frame_tokens.issue(sid, user["id"])}


@router.get("/sessions")
def list_sessions(user=Depends(current_user)):
    """列出可访问的会话 id。

    非教师/管理员只看到自己发起的：此前它返回**全部** session id，
    等于把「谁都能拿到 id」这个前提送给调用方，上面两道归属校验也就形同虚设。
    """
    can_view_all = user["role"] in VIEW_ALL_SESSIONS_ROLES
    items = []
    for sid in manager.list_sessions():
        sess = manager.get(sid)
        if sess is None:
            continue
        if can_view_all or sess.user_id == user["id"]:
            items.append(sid)
    return {"items": items}


def _check_session_access(sess, user):
    """会话归属校验：非教师/管理员只能访问自己发起的会话。

    原先只有画面接口做了这个校验，`/state` 与 `DELETE` 只校验「已登录」——
    于是任一登录用户都能读到他人会话状态、甚至终止他人的监考会话；
    再配合 GET /sessions 返回全部 session id，越权链路是完全闭合的。
    这里把三处收敛到同一个判定上。
    """
    if user["role"] not in VIEW_ALL_SESSIONS_ROLES and sess.user_id != user["id"]:
        raise HTTPException(status_code=403, detail="无权访问该会话")


def _own_session(sid: str, user):
    """按归属取出会话（供用 Depends(current_user) 的接口使用）。"""
    sess = manager.get(sid)
    if sess is None:
        raise HTTPException(status_code=404, detail="会话不存在或已结束")
    _check_session_access(sess, user)
    return sess


def _authorized_session(sid: str, frame_token: str = ""):
    """图像 URL 使用仅能读取单个会话画面的能力令牌，不接受登录令牌。"""
    sess = manager.get(sid)
    if sess is None:
        raise HTTPException(status_code=404, detail="会话不存在或已结束")
    if not frame_tokens.valid(frame_token, sid):
        raise HTTPException(status_code=401, detail="画面访问令牌无效或已撤销")
    return sess


@router.get("/sessions/{sid}/frame-token")
def issue_frame_token(sid: str, user=Depends(current_user)):
    _own_session(sid, user)
    return JSONResponse({"frame_token": frame_tokens.issue(sid, user["id"])},
                        headers={"Cache-Control": "no-store"})


@router.get("/sessions/{sid}/stream")
def session_stream(sid: str, frame_token: str = ""):
    """MJPEG 视频流（保留，兼容 Firefox/Safari）。

    注意：Chrome/Edge 对 multipart/x-mixed-replace 支持不完整，
    前端默认改用 /frame 单帧接口，此接口作为备用。
    """
    _authorized_session(sid, frame_token)
    return StreamingResponse(
        manager.frame_generator(sid),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@router.get("/sessions/{sid}/frame")
def session_frame(sid: str, frame_token: str = ""):
    """返回最新一帧 JPEG（单帧轮询，兼容所有浏览器，避免 MJPEG 兼容问题）。"""
    from fastapi.responses import Response
    sess = _authorized_session(sid, frame_token)
    jpeg, _ts = sess.get_jpeg()
    if jpeg is None:
        raise HTTPException(status_code=404, detail="暂无画面帧，请稍候")
    return Response(content=jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store, no-cache"})


@router.get("/sessions/{sid}/state")
def session_state(sid: str, user=Depends(current_user)):
    return _own_session(sid, user).get_state()


@router.delete("/sessions/{sid}")
def stop_session(sid: str, user=Depends(current_user)):
    _own_session(sid, user)
    manager.stop(sid)
    return {"ok": True}

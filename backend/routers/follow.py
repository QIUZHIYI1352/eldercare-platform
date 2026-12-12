"""跟练参照接口：示范模板列表 + 跟练会话（画面 / 状态）。"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from backend import auth
from backend.repositories import follow_templates as follow_repo
from backend.repositories import devices as devices_repo
from backend.roles import VIEW_ALL_SESSIONS_ROLES
from backend.schemas.follow import FollowSessionStart
from backend.vision.follow_session import manager
from backend.vision.session_security import (
    SessionLimitError, frame_tokens, resolve_request_source,
)
from backend.vision.template_matcher import SPACE_3D, template_compatible
from .auth_router import current_user

router = APIRouter(prefix="/api/follow", tags=["follow"])


@router.get("/templates")
def list_templates(user=Depends(current_user)):
    """列出示范模板（不给 vectors 全文）。"""
    return {"items": follow_repo.list_all(summary=True)}


def _own_session(sid: str, user):
    sess = manager.get(sid)
    if sess is None:
        raise HTTPException(status_code=404, detail="会话不存在或已结束")
    if user["role"] not in VIEW_ALL_SESSIONS_ROLES and sess.user_id != user["id"]:
        raise HTTPException(status_code=403, detail="无权访问该会话")
    return sess


def _authorized_session(sid: str, frame_token: str = ""):
    """图像 URL 仅接受绑定到该会话的画面令牌，不接受登录令牌。"""
    sess = manager.get(sid)
    if sess is None:
        raise HTTPException(status_code=404, detail="会话不存在或已结束")
    if not frame_tokens.valid(frame_token, sid):
        raise HTTPException(status_code=401, detail="画面访问令牌无效或已撤销")
    return sess


@router.post("/sessions")
def start_session(payload: FollowSessionStart, user=Depends(current_user)):
    try:
        source = resolve_request_source(payload.device_id, payload.source, devices_repo)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    template = follow_repo.get(payload.template_id)
    if not template:
        raise HTTPException(status_code=400, detail="示范模板不存在，请先录制")
    if len(template.get("vectors") or []) < 10:
        raise HTTPException(status_code=400, detail="示范模板姿态帧不足，请重新录制")
    # 特征空间/版本校验：旧版本模板的特征语义已变（如 v2 无手部维度），
    # 拿去跟新引擎对齐只会维度不符或凑出假结果，必须明确提示重录。
    ok, why = template_compatible(
        {"space": template.get("space"), "version": template.get("version")},
        SPACE_3D)
    if not ok:
        raise HTTPException(
            status_code=400,
            detail=f"示范模板与当前识别引擎不兼容（{why}），请用新引擎重新录制该模板")
    try:
        sid = manager.start(source, template, user["id"])
    except SessionLimitError as e:
        raise HTTPException(status_code=429, detail=str(e))
    except Exception:
        logging.getLogger(__name__).exception("启动跟练会话失败")
        raise HTTPException(status_code=500, detail="跟练会话启动失败，请查看服务端日志")
    auth.audit(user, "start_follow", f"跟练参照 模板={template['name']} 设备={payload.device_id}")
    return {"session_id": sid, "frame_token": frame_tokens.issue(sid, user["id"]), "template": {
        "id": template["id"], "name": template["name"],
        "video": template.get("video_served", ""),
        "duration": template.get("duration", 0),
    }}


@router.get("/sessions/{sid}/frame-token")
def issue_frame_token(sid: str, user=Depends(current_user)):
    _own_session(sid, user)
    from fastapi.responses import JSONResponse
    return JSONResponse({"frame_token": frame_tokens.issue(sid, user["id"])},
                        headers={"Cache-Control": "no-store"})


@router.get("/sessions/{sid}/frame")
def session_frame(sid: str, frame_token: str = ""):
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

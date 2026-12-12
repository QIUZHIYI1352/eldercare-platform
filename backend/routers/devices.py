"""监控设备管理接口"""
from fastapi import APIRouter, Depends, HTTPException

from backend import auth
from backend import database as db
from backend.repositories import devices as devices_repo
from backend.schemas.devices import DeviceCreate, DeviceUpdate
from .auth_router import current_user
from .tasks import TEACHER_ROLES

router = APIRouter(prefix="/api/devices", tags=["devices"])


def _require_manager(user):
    """监控设备接入属于管理动作，只有教师/管理员可维护；所有登录用户可读取。"""
    if user["role"] not in TEACHER_ROLES:
        raise HTTPException(status_code=403, detail="仅教师或管理员可维护监控设备")


@router.get("")
def list_devices(user=Depends(current_user)):
    rows = devices_repo.list_all()
    # 手机摄像头那一条的 status 列是静态的：手机关掉页面、锁屏或走出 WiFi
    # 时数据库并不知道，列表上会一直挂着「在线」。这里用实时状态覆盖它。
    from backend.vision.phone_cam import live_device_status
    live = live_device_status()
    for r in rows:
        if r.get("url") in live:
            r["status"] = live[r["url"]]
        # Students need the device id to select a feed, never its credential-bearing URL.
        if user["role"] not in TEACHER_ROLES:
            r.pop("url", None)
    return {"items": rows}


@router.post("")
def create_device(payload: DeviceCreate, user=Depends(current_user)):
    _require_manager(user)
    did = devices_repo.create(
        db.gen_id("dev"), name=payload.name, type_=payload.type or "USB摄像头",
        url=payload.url or "0", location=payload.location,
        privacy_mask=payload.privacy_mask, created_at=db.now(),
    )
    auth.audit(user, "create_device", f"添加监控设备 {payload.name}")
    return {"id": did}


@router.put("/{did}")
def update_device(did: str, payload: DeviceUpdate, user=Depends(current_user)):
    _require_manager(user)
    row = devices_repo.get(did)
    if not row:
        raise HTTPException(status_code=404, detail="设备不存在")
    devices_repo.update(
        did,
        name=payload.name or row["name"],
        type_=payload.type or row["type"],
        url=payload.url or row["url"],
        location=payload.location or row["location"],
        privacy_mask=(payload.privacy_mask if payload.privacy_mask is not None
                      else row["privacy_mask"]),
    )
    auth.audit(user, "update_device", f"更新监控设备 {row['name']}")
    return {"ok": True}


@router.delete("/{did}")
def delete_device(did: str, user=Depends(current_user)):
    _require_manager(user)
    devices_repo.delete(did)
    auth.audit(user, "delete_device", f"删除监控设备 {did}")
    return {"ok": True}

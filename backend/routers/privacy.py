"""隐私安全设置接口"""
from fastapi import APIRouter, Depends

from backend import auth
import config
from backend import database as db
from backend.repositories import settings as settings_repo
from backend.schemas.privacy import PrivacySettingsUpdate
from .auth_router import current_user

router = APIRouter(prefix="/api/privacy", tags=["privacy"])


def _ensure_defaults():
    """补写缺失的默认项。

    先查再写，而不是直接 UPSERT：既避免无谓的写库（每次 GET 都会调用），
    也让 `updated_at` 只在真正新建或修改时变化。
    """
    for k, v in config.PRIVACY_DEFAULTS.items():
        if not settings_repo.has_setting(k):
            settings_repo.upsert_setting(k, "true" if v else "false", db.now())


@router.get("/settings")
def get_settings(user=Depends(current_user)):
    _ensure_defaults()
    out = {}
    for r in settings_repo.list_settings():
        out[r["key"]] = r["value"] in ("true", "1", "True")
    return {"settings": out}


@router.put("/settings")
def update_settings(payload: PrivacySettingsUpdate, user=Depends(current_user)):
    auth.require_role(user, ["admin"])
    now = db.now()
    for k, v in payload.settings.items():
        if k in config.PRIVACY_DEFAULTS:
            settings_repo.upsert_setting(k, "true" if v else "false", now)
    auth.audit(user, "update_privacy", "更新隐私安全设置")
    return {"ok": True}


@router.get("/audit-logs")
def audit_logs(user=Depends(current_user)):
    auth.require_role(user, ["admin"])
    return {"items": settings_repo.list_audit_logs()}

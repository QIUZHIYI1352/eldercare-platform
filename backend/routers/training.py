"""培训记录接口"""
from fastapi import APIRouter, Depends

from backend import auth
from backend import database as db
from backend.repositories import training_records as training_repo
from backend.roles import TEACHER_ROLES
from backend.schemas.training import TrainingRecordCreate
from .auth_router import current_user

router = APIRouter(prefix="/api/training", tags=["training"])


@router.get("/records")
def list_records(user=Depends(current_user)):
    # 教师看全部（user_id=None），其余只看自己的。
    viewer = None if user["role"] in TEACHER_ROLES else user["id"]
    rows = training_repo.list_recent(viewer)
    for r in rows:
        r["user_name"] = auth.mask_info(r.get("user_name") or "")  # 隐私脱敏
    return {"items": rows}


@router.post("/records")
def create_record(payload: TrainingRecordCreate, user=Depends(current_user)):
    rid = training_repo.create(
        db.gen_id("train"), user_id=user["id"],
        process_id=payload.process_id,
        score=payload.score_on_hundred,
        completed_steps=payload.completed_steps,
        missed_steps=payload.missed_steps,
        duration=payload.duration, created_at=db.now(),
    )
    auth.audit(user, "training_done", f"完成一次培训，得分 {payload.score}")
    return {"id": rid}

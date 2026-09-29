"""任务请求模型。"""
from pydantic import Field, field_validator

from .base import RequestModel


class TaskCreate(RequestModel):
    class_id: str
    process_id: str
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    deadline: int

    @field_validator("class_id", "process_id")
    @classmethod
    def _required(cls, v: str) -> str:
        if not v:
            raise ValueError("班级与流程必填")
        return v

    @field_validator("deadline")
    @classmethod
    def _deadline_required(cls, v: int) -> int:
        # 旧代码 `int(payload.get("deadline") or 0)`，0 视为「未填」。
        if not v:
            raise ValueError("截止时间必填")
        return v


class TaskUpdate(RequestModel):
    title: str = ""
    description: str | None = None
    deadline: int = 0
    status: str = ""

    @field_validator("status")
    @classmethod
    def _status_allowed(cls, v: str) -> str:
        # 旧代码不校验 status，任何字符串都会写进库。这里收敛到实际用到的取值。
        if v and v not in ("published", "closed"):
            raise ValueError("非法任务状态")
        return v

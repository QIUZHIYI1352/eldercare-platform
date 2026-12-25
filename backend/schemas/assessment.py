"""动作对比（评估）请求模型。"""
from pydantic import BaseModel, Field, field_validator

from .base import RequestModel


class AssessmentSessionStart(RequestModel):
    """启动动作对比会话。

    task_id 与 process_id 二选一：传 task_id 时服务端忽略客户端 process_id，
    改为从任务绑定的流程解析（归属校验也在服务端做）。
    这是**业务规则**，留在路由层判定——两个都为空的情况路由会返回 400。
    """

    device_id: str = "0"
    # Only the legacy local-camera default is accepted; network URLs must be registered.
    source: str = "0"
    uniform: str = Field(default="dark", pattern="^(dark|light)$")
    process_id: str = ""
    task_id: str = ""


class SegmentChange(BaseModel):
    order: int
    start_ts: float
    end_ts: float

    model_config = {"extra": "ignore"}

    @field_validator("order")
    @classmethod
    def _order_non_negative(cls, v: int) -> int:
        if v < 0:
            raise ValueError("步骤序号不能为负")
        return v


class SegmentsUpdate(RequestModel):
    segments: list[SegmentChange] = Field(default_factory=list)

    @property
    def changes(self) -> dict[int, SegmentChange]:
        return {c.order: c for c in self.segments}

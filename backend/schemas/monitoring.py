"""监控记录请求模型。"""
from typing import Any

from pydantic import Field

from .base import RequestModel


class MonitoringRecordCreate(RequestModel):
    device_id: str | None = None
    process_id: str | None = None


class MonitoringRecordFinish(RequestModel):
    """结束记录时回填识别结果。

    三个字段都允许缺省（旧代码 `payload.get(...)` 可能是 None）——
    None 在仓储层被当作「不改这一列」。
    """

    detected_actions: list[Any] | None = None
    missed_steps: list[Any] | None = None
    completed_steps: list[Any] | None = None


class MonitorSessionStart(RequestModel):
    source: str = "0"
    process_id: str = Field(min_length=1)

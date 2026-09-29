"""监控设备请求模型。"""
from pydantic import Field

from .base import RequestModel


class DeviceCreate(RequestModel):
    name: str = Field(min_length=1, max_length=128)
    type: str = "USB摄像头"
    url: str = "0"
    location: str = ""
    privacy_mask: bool = True


class DeviceUpdate(RequestModel):
    """未出现的字段表示「不修改」，由路由层回填原值。"""

    name: str = ""
    type: str = ""
    url: str = ""
    location: str = ""
    privacy_mask: bool | None = None

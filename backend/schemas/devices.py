"""监控设备请求模型。"""
from pydantic import Field, field_validator

from .base import RequestModel


class DeviceCreate(RequestModel):
    name: str = Field(min_length=1, max_length=128)
    type: str = "USB摄像头"
    url: str = "0"
    location: str = ""
    privacy_mask: bool = True

    @field_validator("url")
    @classmethod
    def _supported_video_source(cls, value: str) -> str:
        value = value.strip()
        if value.isdigit() or value.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
            return value
        raise ValueError("视频源只支持摄像头编号、RTSP 或 HTTP(S) 地址")


class DeviceUpdate(RequestModel):
    """未出现的字段表示「不修改」，由路由层回填原值。"""

    name: str = ""
    type: str = ""
    url: str = ""
    location: str = ""
    privacy_mask: bool | None = None

    @field_validator("url")
    @classmethod
    def _supported_video_source(cls, value: str) -> str:
        value = value.strip()
        if not value or value.isdigit() or value.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
            return value
        raise ValueError("视频源只支持摄像头编号、RTSP 或 HTTP(S) 地址")

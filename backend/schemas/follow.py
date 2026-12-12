"""跟练参照请求模型。"""
from pydantic import Field

from .base import RequestModel


class FollowSessionStart(RequestModel):
    device_id: str = "0"
    # Only the legacy local-camera default is accepted; network URLs must be registered.
    source: str = "0"
    template_id: str = Field(min_length=1)

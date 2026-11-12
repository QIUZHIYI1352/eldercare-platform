"""跟练参照请求模型。"""
from pydantic import Field

from .base import RequestModel


class FollowSessionStart(RequestModel):
    source: str = "0"
    template_id: str = Field(min_length=1)

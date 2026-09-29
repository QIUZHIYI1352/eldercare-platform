"""护理流程（培训标准）请求模型。"""
from typing import Any

from pydantic import Field

from .base import RequestModel


class ProcessCreate(RequestModel):
    name: str = Field(min_length=1, max_length=128)
    category: str = "基础护理"
    description: str = ""
    steps: list[Any] = Field(default_factory=list)


class ProcessUpdate(RequestModel):
    """未出现的字段表示「不修改」，由路由层回填原值。"""

    name: str = ""
    category: str = ""
    description: str | None = None
    steps: list[Any] | None = None

"""用户管理（管理员）请求模型。"""
from pydantic import field_validator

from config import ROLES

from .auth import Password, Username
from .base import RequestModel


class UserCreate(RequestModel):
    """管理员建号。注意它**允许**创建 admin（与开放注册的 RegisterRequest 不同）。"""

    username: Username
    password: Password
    name: str = ""
    role: str = ""
    organization: str = ""
    phone: str = ""

    @field_validator("username")
    @classmethod
    def _no_whitespace(cls, v: str) -> str:
        if any(ch.isspace() for ch in v):
            raise ValueError("用户名不能包含空格")
        return v

    @field_validator("role")
    @classmethod
    def _role_valid(cls, v: str) -> str:
        # 空值由路由层回填默认角色（NURSING_STUDENT）。
        if v and v not in ROLES:
            raise ValueError("非法角色")
        return v

"""认证相关请求模型。

把 `auth_router.login` / `register` 里的手写校验搬到这里。
校验宽严与旧代码**逐条对齐**（不是收紧也不是放松），只是换了执行位置：
旧代码靠 `raise HTTPException(400/409)` 表达，这里靠 `ValidationError`。
"""
from typing import Annotated

from pydantic import Field, field_validator

from config import ROLES
from backend.roles import ELDERLY_CAREGIVER

from .base import RequestModel

# 用户名规则：3~64 字符、不含空格。users.username 是 VARCHAR(64)，
# 超长会直接触发数据库异常，所以必须在入口拦住。
# 三处（register / create_user / 未来任何建号入口）共用同一个类型。
Username = Annotated[str, Field(min_length=3, max_length=64)]
Password = Annotated[str, Field(min_length=6)]


def _no_whitespace(value: str) -> str:
    if any(ch.isspace() for ch in value):
        raise ValueError("用户名不能包含空格")
    return value


class LoginRequest(RequestModel):
    username: str
    password: str

    @field_validator("username", "password")
    @classmethod
    def _present(cls, v: str) -> str:
        # 旧代码：`(payload.get("username") or "").strip()` → 空串走
        # 「用户名或密码错误」401。这里允许空串通过形状校验，由路由
        # 统一返回 401 —— 换句话说，「空」不是形状错误，是认证失败。
        return v


class RegisterRequest(RequestModel):
    """开放注册：面向护理大学生 / 长期护理员 / 养老护理员 / 养老服务师自助开户。"""

    username: Username
    password: Password
    name: str = ""
    role: str = ELDERLY_CAREGIVER
    organization: str = Field(default="", max_length=128)
    phone: str = Field(default="", max_length=32)

    @field_validator("username")
    @classmethod
    def _username_shape(cls, v: str) -> str:
        return _no_whitespace(v)

    @field_validator("role")
    @classmethod
    def _role_allowed(cls, v: str) -> str:
        """仅允许注册业务角色，禁止自助注册管理员。"""
        allowed = [r for r in ROLES if r != "admin"]
        if v not in allowed:
            raise ValueError("非法角色")
        return v

    @field_validator("name", "organization", "phone", mode="before")
    @classmethod
    def _blank_to_empty(cls, v):
        return "" if v is None else v

"""班级管理请求模型。"""
from pydantic import Field

from .base import RequestModel


class ClassCreate(RequestModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = ""


class ClassUpdate(RequestModel):
    """name 为空表示「不修改」——路由层用 fields_set 判定后再回填原值。"""

    name: str = ""
    description: str | None = None


class AddMembersRequest(RequestModel):
    usernames: list[str] = Field(default_factory=list)

    @property
    def cleaned(self) -> list[str]:
        """去掉空白项与重复项，保持原顺序。

        旧代码只做了 strip + 去空；去重是新增的——重复的用户名会白白走一遍
        「查库 → 已是成员则跳过」，不影响正确性但没有意义。
        """
        seen: set[str] = set()
        out: list[str] = []
        for u in self.usernames:
            u = u.strip()
            if not u or u in seen:
                continue
            seen.add(u)
            out.append(u)
        return out

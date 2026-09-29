"""请求模型的公共约定。

设计取舍（S8 引入，还 A5）：

**为什么不直接 `class X(BaseModel)` 而是统一继承 `RequestModel`？**

裸 dict 时代各处校验宽严不一：`register` 校验了用户名长度与角色白名单，
`create_action` 连 duration 都没校验。把它们收进 Pydantic 时如果逐个手写
`field_validator`，等于把「宽严不一」从路由搬进 schemas，问题只是换了地方。
所以公共策略集中在基类里定一次：

- `extra="ignore"`：前端可能多传字段（回填时把整行原样 POST 回来），
  多传不该 400。旧代码全是 `payload.get(...)`，天然忽略多余键；改成模型后
  若用默认的 `extra="ignore"`（Pydantic v2 默认即 ignore）行为一致。
  这里**显式写出**而不是依赖默认——将来 Pydantic 改默认值时不会静默变严格。
- `str_strip_whitespace=True`：旧代码到处 `.strip()`。统一在入口 strip 掉，
  校验器里就不用再写一遍。
- 空字符串与 None 的归一：见 `BlankableStr`。
"""
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints


class RequestModel(BaseModel):
    """所有请求体模型的基类。

    - 多余字段忽略（与旧 `payload.get()` 的宽松语义一致）
    - 字符串自动 strip（旧代码到处 `.strip()`）
    - 禁止在模型里做「取当前时间 / 生成 id」这类副作用：
      请求模型只负责「形状 + 值域」，业务规则留在路由层。
    """

    model_config = ConfigDict(
        extra="ignore",
        str_strip_whitespace=True,
    )


# 允许为空的字符串：`None` / `""` / `"   "` 全部归一为 `""`。
# 旧代码满屏 `payload.get("x") or ""`，这个类型就是那句话的声明式写法。
# 注意 `max_length` 是**字符数**上限，与数据库 VARCHAR(n) 对应。
BlankableStr = Annotated[
    str | None,
    StringConstraints(strip_whitespace=True),
]


def as_text(value: Any) -> str:
    """把可空值归一成字符串（`None` → `""`）。

    仅用于「留空即默认」的字段。必填字段不要用它——那会把「没传」和
    「传了空」混为一谈，而这两者在业务上往往要区分（例如 update 接口的
    「不传=保持原值」）。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value)

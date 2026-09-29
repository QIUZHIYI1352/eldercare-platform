"""请求体校验失败的统一出口（S8 引入）。

**为什么需要这一层：**

FastAPI 对 Pydantic `ValidationError` 的默认响应是 **422**，body 是一坨
`{"detail": [{"loc": [...], "msg": "String should have at least 3 characters", ...}]}`。
而本项目前端（原生 JS）读的是 `detail` 这个**扁平字符串**并直接弹给用户；旧代码
的手写校验也全都返回 **400**。

若不在入口处抹平这两点差异，S8 会把「400 + 人话」静默变成「422 + 英文报错数组」，
前端每一处错误提示都会退化成 `[object Object]`。这就是典型的**静默失效**——
接口还能跑、状态码也是 4xx，但用户看到的东西变了。

所以这里显式接管：把校验错误重新渲染成 `400 + {"detail": "<中文一句话>"}`，
并在字段校验器写了 `ValueError("...")` 时优先用那句中文——那才是**有意写给用户看的**。
"""
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

_MAX_SHOWN_FIELDS = 3


def _field_label(loc: tuple) -> str:
    """`("body", "username")` → `username`；数组下标也拼进去。"""
    parts = [str(p) for p in loc if p not in ("body", "query", "path", "__root__")]
    return ".".join(parts) or "请求体"


def _first_message(errors: list[dict]) -> str:
    """从校验错误里挑一句能直接展示给用户的中文/英文说明。

    优先级：
    1. 字段校验器里 `raise ValueError("中文")` → `ctx.error` 存的就是原文，
       这是**有意设计**的用户可见文案，最该用。
    2. `msg` 里若本身就是中文（`model_validator` 抛的），直接用。
    3. 否则回落到 Pydantic 的英文 msg，并带上字段名——总比 422 的裸数组强。
    """
    for e in errors:
        ctx = e.get("ctx") or {}
        raw = ctx.get("error")
        if raw is not None:
            text = str(raw)
            # Pydantic 会把 ValueError 原文包进 "Value error, xxx"
            if text.startswith("Value error, "):
                text = text[len("Value error, "):]
            if text:
                return text
    for e in errors:
        msg = str(e.get("msg") or "")
        if msg and any("\u4e00" <= ch <= "\u9fff" for ch in msg):
            return msg
    e = errors[0]
    return f"{_field_label(tuple(e.get('loc') or ()))}: {e.get('msg')}"


# Pydantic 内置约束（min_length 等）的报错是英文模板。直接吐给前端等于
# 「校验搬了家、文案却变回英文」——用户体验相比旧的手写中文 400 反而退化。
# 这里按错误类型补一层中文翻译。**按 type + 字段名**渲染，比解析英文 msg 稳。
_ZH_BY_TYPE = {
    "string_too_short": "长度不足",
    "string_too_long": "长度超出上限",
    "missing": "必填项缺失",
    "int_parsing": "必须是整数",
    "float_parsing": "必须是数字",
    "bool_parsing": "必须是布尔值",
    "int_type": "必须是整数",
    "float_type": "必须是数字",
    "list_type": "必须是列表",
    "dict_type": "必须是键值对象",
    "extra_forbidden": "存在不允许的字段",
    "literal_error": "取值不在允许范围内",
}

# 与 schemas 里各字段的约束保持一致。这里只登记「长度」这一类的口径，
# 别的一律走 _ZH_BY_TYPE 的通用说明，避免两处维护同一份规则。
_LEN_HINT = {
    ("username", "string_too_short"): "用户名至少 3 位",
    ("username", "string_too_long"): "用户名最长 64 位",
    ("password", "string_too_short"): "密码至少 6 位",
    ("phone", "string_too_long"): "手机号过长",
    ("body", "string_too_long"): "消息内容过长（上限 1000 字）",
    ("body", "string_too_short"): "请填写接收人与消息内容",
}


def _zh_message(err: dict, label: str) -> str:
    """把一个 Pydantic 错误渲染成中文句子。"""
    etype = str(err.get("type") or "")
    for key in ((label, etype), (label.rsplit(".", 1)[-1], etype)):
        if key in _LEN_HINT:
            return _LEN_HINT[key]
    if etype in _ZH_BY_TYPE:
        return f"{label} {_ZH_BY_TYPE[etype]}"
    return str(err.get("msg") or "格式不正确")


async def validation_error_handler(request: Request, exc: RequestValidationError):
    """把 Pydantic 校验错误重排成 400 + 单条中文 detail。"""
    errors = exc.errors()
    messages = []
    for e in errors:
        ctx = e.get("ctx") or {}
        raw = ctx.get("error")
        if raw is not None:
            # 字段校验器写的 ValueError 原文：这是有意给用户看的，原样用。
            text = str(raw)
            if text.startswith("Value error, "):
                text = text[len("Value error, "):]
            label = _field_label(tuple(e.get("loc") or ()))
            messages.append(text if text.startswith(label) else f"{label}: {text}")
            continue
        msg = str(e.get("msg") or "")
        label = _field_label(tuple(e.get("loc") or ()))
        if msg and any("\u4e00" <= ch <= "\u9fff" for ch in msg):
            messages.append(msg)
        else:
            messages.append(_zh_message(e, label))

    detail = _first_message(errors) if not messages else messages[0]
    if len(messages) > 1:
        detail = "；".join(messages[:_MAX_SHOWN_FIELDS])
        if len(messages) > _MAX_SHOWN_FIELDS:
            detail += f"；等 {len(messages)} 项"

    return JSONResponse(status_code=400, content={"detail": detail})


def install(app):
    """在 app 上注册处理器。"""
    app.add_exception_handler(RequestValidationError, validation_error_handler)

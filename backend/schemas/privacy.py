"""隐私安全设置请求模型。"""
from pydantic import Field

from .base import RequestModel


class PrivacySettingsUpdate(RequestModel):
    """settings 是 {设置键: 布尔} 的映射。

    未知的键会被路由层按 config.PRIVACY_DEFAULTS 白名单过滤掉（静默忽略），
    与旧行为一致——这里只校验形状。
    """

    settings: dict[str, bool] = Field(default_factory=dict)

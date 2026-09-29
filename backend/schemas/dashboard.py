"""看板 / 预警阈值请求模型。

阈值是「部分更新」语义：只更新请求里出现的键，其余保持不变。
旧代码 `if name in payload` 的判定，这里换成 `model_fields_set`。
"""
from pydantic import field_validator

from .base import RequestModel

# 阈值的合理取值范围。旧代码完全没校验——教师误填 -1 会让「连续步数超时」
# 立刻触发（任何正数都 > -1），看板瞬间刷满预警。
THRESHOLD_BOUNDS = {
    "step_warn": (1, 3600),
    "step_crit": (1, 3600),
    "off": (0, 3600),
}


class ThresholdsUpdate(RequestModel):
    step_warn: int | None = None
    step_crit: int | None = None
    off: int | None = None

    @field_validator("step_warn", "step_crit", "off")
    @classmethod
    def _in_range(cls, v, info):
        if v is None:
            return v
        low, high = THRESHOLD_BOUNDS[info.field_name]
        if not (low <= v <= high):
            raise ValueError(f"{info.field_name} 需在 {low}~{high} 之间")
        return v

    def provided(self) -> dict[str, int]:
        """返回「本次显式传入」的阈值项。"""
        return {k: getattr(self, k) for k in self.model_fields_set
                if getattr(self, k) is not None}

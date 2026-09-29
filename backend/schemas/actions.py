"""动作模板请求模型（rule 规则 / sequence 骨骼序列）。"""
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from .base import RequestModel

# 可供规则引用的关节特征 key。路由层的 JOINT_FIELDS 是「给人看的说明表」，
# 这里是「给机器校验的白名单」——两者都源自同一个特征集，一致性由
# tests/test_architecture.py::test_rule_authorable_joints_match_feature_vector 钉住。
VALID_JOINT_KEYS = frozenset({
    "trunk_inclination", "trunk_lateral_lean",
    "left_elbow_angle", "right_elbow_angle",
    "left_knee_angle", "right_knee_angle",
    "left_hip_angle", "right_hip_angle",
    "left_shoulder_angle", "right_shoulder_angle",
    "hand_height_left", "hand_height_right",
    "hands_distance", "body_height", "hip_center_height",
    "head_height",
})

TEMPLATE_TYPES = ("rule", "sequence")


class Condition(RequestModel):
    """一条角度判定条件：关节特征 + 比较符 + 阈值。"""

    joint: str
    op: str = ""
    value: float = 0.0

    @field_validator("joint")
    @classmethod
    def _known_joint(cls, v: str) -> str:
        if v not in VALID_JOINT_KEYS:
            raise ValueError(f"未知关节特征: {v}")
        return v


class ActionPayload(RequestModel):
    """创建 / 更新动作模板的请求体。

    create 与 update 共用一个模型：update 的「不传=保持原值」语义由路由层
    用「字段是否出现在 model_fields_set 里」判定，模型本身不区分两者。
    """

    name: str = ""
    category: str = "通用"
    description: str = ""
    duration: float = 1.0
    sample_ref: str = ""
    template_type: Literal["rule", "sequence"] | None = None
    conditions: list[Condition] = Field(default_factory=list)
    template_data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_template(self):
        ttype = self.template_type or "rule"
        if ttype == "rule":
            if not self.conditions:
                raise ValueError("规则类型至少需要一条判定条件")
        else:  # sequence
            vectors = self.template_data.get("vectors")
            if not isinstance(vectors, list) or len(vectors) < 2:
                raise ValueError("序列类型需要有效的骨骼序列数据(vectors)")
            self.template_data.setdefault("threshold", 8.0)
            self.template_data.setdefault("frames", len(vectors))
        return self

    @property
    def resolved_template_type(self) -> str:
        return self.template_type or "rule"

    @field_validator("duration")
    @classmethod
    def _duration_positive(cls, v: float) -> float:
        # 旧代码完全没校验 duration；0/负数会让 pose_engine 的持续判定永远不成立。
        if v <= 0:
            raise ValueError("持续时间必须大于 0")
        return v

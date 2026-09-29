"""培训记录请求模型。"""
from pydantic import Field

from .base import RequestModel


class TrainingRecordCreate(RequestModel):
    process_id: str = ""
    score: float = 0.0
    duration: int = 0
    completed_steps: list = Field(default_factory=list)
    missed_steps: list = Field(default_factory=list)

    @property
    def score_on_hundred(self) -> float:
        """归一化到 0~100。旧代码只在结果页约束，接口本身没校验。"""
        return max(0.0, min(100.0, self.score))

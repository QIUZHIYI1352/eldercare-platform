"""站内消息请求模型。"""
from typing import Literal

from pydantic import Field

from .base import RequestModel

# 「留言(note)」是教师单向留档的消息类型，学生回复时会被强制改回 message。
NoteKind = Literal["message", "note"]


class MessageSend(RequestModel):
    to_user_id: str
    body: str = Field(min_length=1, max_length=1000)
    kind: NoteKind = "message"
    related_record_id: str = ""

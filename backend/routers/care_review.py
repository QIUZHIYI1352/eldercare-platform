"""登录后按流程复核视频。原片仅在本次请求期间保留。"""
import json
import tempfile
import threading
from contextlib import ExitStack
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from backend.repositories import actions as actions_repo
from backend.repositories import processes as processes_repo
from backend.vision.review_stream import review_stream
from .auth_router import current_user

router = APIRouter(prefix="/api/assessment", tags=["assessment"])
MAX_BYTES = 128 * 1024 * 1024
_slots = threading.BoundedSemaphore(2)


class ReviewResponse(StreamingResponse):
    """断开连接时也关闭推理迭代器，再清除临时目录并归还名额。"""
    def __init__(self, stream, resources):
        self.resources = resources
        self.resources.callback(stream.close)

        async def chunks():
            while True:
                item = await run_in_threadpool(next, stream, None)
                if item is None:
                    break
                yield json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n"

        super().__init__(chunks(), media_type="application/x-ndjson",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        with self.resources:
            await super().__call__(scope, receive, send)


async def _receive_mp4(request, folder):
    if request.headers.get("content-type", "").split(";")[0] != "video/mp4":
        raise HTTPException(415, "请选择 MP4 文件")
    size = 0
    with tempfile.NamedTemporaryFile(suffix=".mp4", dir=folder, delete=False) as video:
        async for part in request.stream():
            size += len(part)
            if size > MAX_BYTES:
                raise HTTPException(413, "视频超过 128 MB，请分段上传")
            video.write(part)
        video.seek(0)
        if video.read(12)[4:8] != b"ftyp":
            raise HTTPException(400, "无法识别 MP4 文件头")
        return video.name


@router.post("/review")
async def review(request: Request, process_id: str, mode: Literal["file", "camera"],
                 uniform: Literal["dark", "light"] = "dark", user=Depends(current_user)):
    process = await run_in_threadpool(processes_repo.get, process_id)
    if not process or not process["steps"]:
        raise HTTPException(400, "请选择包含步骤的护理流程")
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "当前复核任务已满，请稍后再试")
    with ExitStack() as resources:
        resources.callback(_slots.release)
        path = None
        if mode == "file":
            folder = resources.enter_context(tempfile.TemporaryDirectory(prefix="care-review-"))
            path = await _receive_mp4(request, folder)
        actions = await run_in_threadpool(actions_repo.list_all, summary=True)
        stream = review_stream(path, process["steps"], {a["id"]: a for a in actions}, uniform)
        return ReviewResponse(stream, resources.pop_all())

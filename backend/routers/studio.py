"""班级发布、自查、双端提醒、观察证据与人工复核。"""
import asyncio
from contextlib import ExitStack
import tempfile
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from backend import auth, database as db, studio as engine
from backend.repositories import studio as repo
from backend.roles import TEACHER_ROLES
from backend.vision.review_stream import review_stream
from .auth_router import current_user
from .care_review import ReviewResponse, _receive_mp4, _slots

router = APIRouter(prefix="/api/studio", tags=["studio"])
Value = Annotated[str, StringConstraints(max_length=300)]


class Publish(BaseModel):
    class_id: engine.Text
    lesson: engine.Lesson


class Start(BaseModel):
    lesson_id: engine.Code


class Action(BaseModel):
    action: Literal["step", "end", "pass", "redo", "guide", "accept", "reject"]
    event: int = Field(default=-1, ge=-1)
    code: str = Field(default="", max_length=24)
    values: list[Value] = Field(default_factory=list, max_length=8)
    note: Value = ""
    revision: engine.Text


class Observation(BaseModel):
    event_id: engine.Code
    source: Literal["radar", "infrared"]
    signal: Literal["presence", "motion", "still"]
    simulated: bool
    observed_at: int = Field(ge=0)
    confidence: float = Field(ge=0, le=1)


# 信号只触发重新鉴权读取，不在流中传输班级或学员数据。
_watchers = {}


def notify(run):
    with repo.lock:
        for event, (loop, groups, alias_id, admin) in list(_watchers.items()):
            if admin or run["class_id"] in groups or alias_id == run["alias_id"]:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(event.set)


@router.get("/changes")
async def changes(user=Depends(current_user)):
    teacher = user["role"] in TEACHER_ROLES
    groups = await run_in_threadpool(repo.group_list, user) if teacher else []
    aid = await run_in_threadpool(repo.lookup_alias, user["id"])
    await run_in_threadpool(audit, user, "watch")

    async def updates():
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        with repo.lock:
            _watchers[event] = (loop, {g["id"] for g in groups}, aid, user["role"] == "admin")
        try:
            yield ": connected\n\n"
            for _ in range(12):
                try:
                    await asyncio.wait_for(event.wait(), timeout=15)
                    event.clear()
                    yield "data: changed\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            with repo.lock:
                _watchers.pop(event, None)
    return StreamingResponse(updates(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def audit(user, action, rid=""):
    auth.audit(user, "studio_" + action, rid)


# The local web server can spend minutes decoding a clip. Do not count that
# wait as practice time. Keep the temporary pause out of persisted records.
_file_started = {}


def file_wait(run, now):
    start = _file_started.get(run["id"], now)
    return max(0, now - max(start, run["since"]))


def resume_timer(user, rid):
    with repo.lock:
        start = _file_started.pop(rid, None)
        if start is None:
            return
        rows = repo.read(user, rid)
        if rows:
            run, own = rows[0]
            delay = db.now() - max(start, run["since"])
            if own and delay > 0 and run["status"] == "active":
                run["since"] += delay
                repo.save(run)
                notify(run)


def view(run, own, summary=False):
    data = {k: run[k] for k in ("id", "revision", "updated_at", "status", "class_id", "since")}
    steps = run["lesson"]["steps"]
    data.update(mine=own, alias=run["alias_id"][:8], title=run["lesson"]["title"],
                server_time=db.now(), count=len(run["answers"]), total=len(steps),
                alerts=list(run["alerts"].values()), latest=run["history"][-1])
    data["since"] += file_wait(run, data["server_time"])
    data["analyzing_file"] = run["id"] in _file_started
    if summary:
        data["latest"] = {k: data["latest"][k] for k in ("kind", "at", "note")}
    else:
        data.update(lesson=run["lesson"], answers=run["answers"], history=run["history"])
    return data


def advance(run):
    n = len(run["history"])
    now = db.now()
    engine.tick(run, now - file_wait(run, now))
    if len(run["history"]) != n:
        repo.save(run)
        notify(run)


def load_run(user, rid):
    rows = repo.read(user, rid)
    if not rows:
        raise HTTPException(404, "实训不存在或不可访问")
    run, own = rows[0]
    advance(run)
    return run, own


@router.get("/catalog")
def catalog(user=Depends(current_user)):
    groups = repo.group_list(user)
    audit(user, "catalog")
    from backend.vision.care_model import load_models
    from backend.vision import bed_tracker, scene_models
    return dict(fusion_modules=scene_models.capabilities() if scene_models.enabled() else [], bed_tracker=bed_tracker.session() is not None, research_models=sorted(load_models()), groups=groups, teacher=user["role"] in TEACHER_ROLES,
                lessons=repo.lessons(groups) + engine.CATALOG)


@router.post("/lessons")
def publish(payload: Publish, user=Depends(current_user)):
    if user["role"] not in TEACHER_ROLES or payload.class_id not in {g["id"] for g in repo.group_list(user)}:
        raise HTTPException(403, "仅限本班教师发布")
    with db.transaction():
        lid = repo.publish(payload.class_id, payload.lesson.model_dump())
        audit(user, "publish", lid)
    return {"id": lid}


@router.get("/runs")
def recent(offset: int = Query(0, ge=0), user=Depends(current_user)):
    with repo.lock:
        rows = repo.read(user, offset=offset)
        for run, _ in rows:
            advance(run)
        audit(user, "list")
        return {"items": [view(run, own, True) for run, own in rows]}


@router.post("/runs")
def start(payload: Start, user=Depends(current_user)):
    lessons = repo.lessons(repo.group_list(user)) + engine.CATALOG
    lesson = next((l for l in lessons if l["id"] == payload.lesson_id), None)
    if not lesson or (lesson["class_id"] and user["role"] in TEACHER_ROLES):
        raise HTTPException(403, "请选择可用的自主练习或本班任务")
    now = db.now()
    with repo.lock, db.transaction():
        run = dict(id=db.gen_id("run"), alias_id=repo.alias(user["id"]), class_id=lesson["class_id"],
                   status="active", lesson=lesson, history=[], answers={}, alerts={}, since=now)
        engine.log(run, now, "开始", lesson["title"])
        repo.save(run, new=True)
        audit(user, "start", run["id"])
    notify(run)
    return view(run, True)


@router.get("/runs/{rid}")
def detail(rid: str, user=Depends(current_user)):
    with repo.lock:
        run, own = load_run(user, rid)
        audit(user, "read", rid)
        return view(run, own)


@router.post("/runs/{rid}")
def change(rid: str, payload: Action, user=Depends(current_user)):
    with repo.lock:
        run, own = load_run(user, rid)
        if payload.revision != run["revision"]:
            raise HTTPException(409, "进度刚刚更新，请核对提示后重试")
        now = db.now()
        action = payload.action
        if run["status"] not in ("active", "submitted"):
            raise HTTPException(409, "实训已结束")
        try:
            if action in ("step", "end"):
                if not own or run["status"] != "active":
                    raise HTTPException(403, "仅练习者可以操作进行中的实训")
                if action == "step":
                    engine.submit_step(run, now, payload.code, payload.values)
                else:
                    for s in engine.pending(run):
                        engine.alert(run, now, s["code"], "漏项", "未提交 " + s["title"])
                    run["status"] = "ended"
                    engine.log(run, now, "中止", "提前结束，未通过")
            else:
                if own or user["role"] not in TEACHER_ROLES or not run["class_id"]:
                    raise HTTPException(403, "仅本班教师可复核")
                if not payload.note.strip():
                    raise HTTPException(400, "请填写指导或复核依据")
                if payload.code and payload.code not in {s["code"] for s in run["lesson"]["steps"]}:
                    raise HTTPException(400, "步骤不存在")
                if action in ("accept", "reject"):
                    engine.judge(run, now, payload.event, payload.code, action, payload.note.strip())
                else:
                    engine.feedback(run, now, action, payload.code, payload.note.strip())
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        with db.transaction():
            repo.save(run)
            audit(user, action, rid)
        notify(run)
        return view(run, own)


@router.post("/runs/{rid}/observations")
def observe(rid: str, payload: Observation, user=Depends(current_user)):
    with repo.lock:
        run, own = load_run(user, rid)
        if not payload.simulated and (user["role"] not in TEACHER_ROLES or own):
            raise HTTPException(403, "真实网关数据需由负责教师接入班级实训")
        if run["status"] != "active":
            raise HTTPException(409, "实训已结束")
        if any(h.get("event_id") == payload.event_id for h in run["history"]):
            return {"duplicate": True}
        now = db.now()
        if abs(payload.observed_at - now) > 30:
            raise HTTPException(400, "设备时间与服务端偏差超过 30 秒")
        label = "雷达" if payload.source == "radar" else "红外"
        state = {"motion": "检测到移动", "still": "静止", "presence": "有人在场"}[payload.signal]
        engine.log(run, now, ("模拟" if payload.simulated else "网关上报") + label,
                   f"{state} · 信号置信度 {payload.confidence:.0%}", **payload.model_dump())
        with db.transaction():
            repo.save(run)
            audit(user, "observe", rid)
        notify(run)
        return {"duplicate": False}


def evidence_stream(stream, user, rid, mode):
    """只让推理引擎生成视觉线索，不接收前端提交的动作结论。"""
    seen = {}
    paused = False
    try:
        if mode == "file":
            with repo.lock:
                if rid in _file_started:
                    raise HTTPException(409, "本次实训已有视频正在分析")
                _file_started[rid] = db.now()
                paused = True
        for part in stream:
            final = part.get("done")
            events = part.get("events" if final else "recent", [])
            changes = [e for e in events if e["orders"] and
                       (e["kind"], e["start"]) not in seen]
            if changes or final:
                with repo.lock:
                    run, own = load_run(user, rid)
                    if not own or run["status"] != "active":
                        raise HTTPException(409, "实训已结束，停止采集")
                    for e in changes:
                        codes = [run["lesson"]["steps"][i-1]["code"] for i in e["orders"]]
                        key = (e["kind"], e["start"])
                        engine.check_candidate(run, db.now(), codes, mode, seen)
                        seen[key] = len(run["history"])
                        engine.log(run, db.now(), "视频候选" if mode == "file" else "相机候选",
                                   f'{e["start"]} 秒 · {e["label"]} · 待核验 ' + " / ".join(codes),
                                   codes=codes, evidence=e)
                    if final:
                        for e in events:
                            idx = seen.get((e["kind"], e["start"]))
                            if idx is not None:
                                run["history"][idx]["evidence"] = e
                        windows = part.get("model_windows", {})
                        labels = {"mouth": "手口接近", "roll": "翻身", "lift": "坐起"}
                        coverage = "".join(f" · {labels[k]} {n} 个有效窗口" if n else f" · {labels[k]}轨迹不足"
                                           for k,n in sorted(windows.items()))
                        bed = part.get("bed_tracking")
                        if bed:
                            coverage += f' · 床旁双人定位 {bed["paired"]} 帧，短时中断后恢复 {bed["recovered"]} 次'
                        fusion = part.get("fusion")
                        if fusion:
                            coverage += f' · 时序模型 {fusion["total_segments"]} 段辅助线索，须人工核对'
                        engine.log(run, db.now(), "采集结束", f'采样 {part["samples"]} 帧，关联 {len(seen)} 条候选' + coverage,
                                   model_windows=windows, bed_tracking=bed, fusion=fusion)
                    if final and paused:
                        run["since"] += file_wait(run, db.now())
                    repo.save(run)
                    if final and paused:
                        _file_started.pop(rid)
                        paused = False
                    notify(run)
            yield part
    except HTTPException as error:
        yield {"error": error.detail}
    finally:
        try:
            stream.close()
        finally:
            if paused:
                resume_timer(user, rid)


@router.post("/runs/{rid}/vision")
async def vision(rid: str, request: Request, mode: Literal["file", "camera"],
                 uniform: Literal["dark", "light"] = "dark", user=Depends(current_user)):
    data = await run_in_threadpool(detail, rid, user)
    if not data["mine"] or data["status"] != "active":
        raise HTTPException(403, "仅本人可为进行中的实训采集")
    steps = [dict(name=s["title"], evidence=s["signal"], order=i)
             for i, s in enumerate(data["lesson"]["steps"], 1)]
    if not any(s["evidence"] != "manual" for s in steps):
        raise HTTPException(400, "此课程没有配置视觉线索")
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "采集繁忙，请稍后再试")
    with ExitStack() as resources:
        resources.callback(_slots.release)
        path = None
        if mode == "file":
            folder = resources.enter_context(tempfile.TemporaryDirectory(prefix="studio-"))
            path = await _receive_mp4(request, folder)
        await run_in_threadpool(audit, user, "vision_" + mode, rid)
        stream = evidence_stream(review_stream(path, steps, {}, uniform), user, rid, mode)
        return ReviewResponse(stream, resources.pop_all())

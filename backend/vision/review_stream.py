"""同一套护理复核逻辑用于上传的 MP4 和服务器摄像头。"""
import base64
import logging
import math
import time

from .care_review import CareReview
from . import bed_tracker, scene_models
from .fusion import Fusion
from .meal_interactions import match_steps, preview_event
from .pose_engine import PoseEngine, cv2
from .video_source import VideoSource

logger = logging.getLogger(__name__)
SAMPLE_HZ = 6
MAX_SECONDS = 600


def review_stream(path, steps, actions, uniform):
    if cv2 is None:
        yield {"error": "服务器未安装 OpenCV"}
        return
    source = VideoSource(path or "0")
    engine = fusion = None
    try:
        if not source.open():
            yield {"error": "无法读取 MP4，请检查编码" if path else "无法打开服务器摄像头"}
            return
        fps = source.fps
        count = source.cap.get(cv2.CAP_PROP_FRAME_COUNT)
        if path and (not math.isfinite(fps) or not 1 <= fps <= 120 or
                     not math.isfinite(count) or count < 1 or count / fps > MAX_SECONDS):
            yield {"error": "仅支持时长不超过 10 分钟、帧率 1–120 的有效 MP4"}
            return
        if source.cap.get(cv2.CAP_PROP_FRAME_WIDTH) * source.cap.get(cv2.CAP_PROP_FRAME_HEIGHT) > 4096*2160:
            yield {"error": "视频分辨率过高，请使用 4K 或更低分辨率"}
            return
        engine = PoseEngine(num_poses=2, fps=SAMPLE_HZ, min_detection=.35, min_presence=.35)
        if not engine.available:
            yield {"error": "MediaPipe 姿态模型未就绪，请检查服务器依赖和模型文件"}
            return
        review = CareReview(steps, actions, uniform)
        bed = bed_tracker.BedTracker(review.groups)
        locator = bed_tracker.session() if bed.kinds else None
        if scene_models.enabled():
            try:
                fusion = Fusion(review.groups, uniform)
            except Exception:
                logger.exception("协同识别初始化异常，保留普通复核")
        use_interactions = bool(fusion and fusion.interactions)
        start = time.monotonic()
        last, due, frame_no, previous = -1, 0., 0, None
        while True:
            if not source.cap.grab():
                if not path or not review.samples or frame_no + 2 < count:
                    yield {"error": "视频解码中断，结果不完整，请检查视频或设备"}
                    return
                break
            # 优先采用容器的显示时间戳，解码器不提供时按帧序号换算。
            t = time.monotonic() - start
            if path:
                pts = source.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                t = pts if math.isfinite(pts) and pts > last and pts >= 0 else max(frame_no / fps, last + 1/fps)
            frame_no += 1
            last = t
            if t > MAX_SECONDS or frame_no > 120*MAX_SECONDS:
                if path:
                    yield {"error": "视频超过处理上限，已停止"}
                    return
                break
            if t + .0001 < due:
                continue
            due = max(due + 1/SAMPLE_HZ, t + .001)
            ok, frame = source.cap.retrieve()
            if not ok:
                yield {"error": "无法读取视频帧"}
                return
            thumb = cv2.resize(frame, (48, 27), interpolation=cv2.INTER_AREA)
            cut = previous is not None and cv2.absdiff(previous, thumb).mean() > 42
            previous = thumb
            poses = engine.detect_all(frame, round(t*1000))
            note = review.update(t, frame, poses, cut)
            if locator is not None:
                try:
                    hit = bed.update(t, bed_tracker.points(locator, frame), cut)
                    if bed.current is not None:
                        note = "床旁双人定位 · 黄线为模拟人，蓝点为护理员 · 仅供复核"
                    elif bed.partial_now:
                        note = "床旁部分遮挡 · 暂存角色轨迹，等待重新定位，不判动作"
                    if hit:
                        review.add_bed_candidate(t, *hit)
                    bed.extend_candidate(review.events)
                except Exception:
                    logger.exception("床旁定位异常，本次采集继续使用原姿态引擎")
                    locator = None
                    bed.reset()
            if fusion:
                try:
                    fusion.update(t, frame, poses, bed, cut)
                except Exception:
                    logger.exception("协同识别中断，保留普通复核")
                    fusion.close()
                    fusion = None
            if path and review.samples % 6 and not review.current:
                continue
            if path and review.samples % 3:
                continue
            for p, _ in poses:
                engine.draw(frame, p)
            bed_tracker.draw_bed(frame, bed.current)
            if fusion:
                fusion.draw(frame)
            width = min(640, frame.shape[1])
            height = max(1, int(frame.shape[0] * width / frame.shape[1]))
            ok, jpg = cv2.imencode(".jpg", cv2.resize(frame, (width, height)),
                                   [cv2.IMWRITE_JPEG_QUALITY, 70])
            def preview(events):
                if not use_interactions:
                    return events
                return [preview_event(e, steps, fusion.interactions if fusion else None, t)
                        for e in events]

            yield {"time": round(t, 2), "duration": round(count / fps, 2) if path else None,
                   "note": note, "current": preview(review.current),
                   "preview": base64.b64encode(jpg).decode("ascii") if ok else None,
                   "recent": preview(review.events[-5:])}
        evidence = None
        if fusion:
            try:
                evidence = fusion.finish(review.events, steps if use_interactions else None)
            except Exception:
                logger.exception("辅助证据汇总失败")
        if use_interactions and not evidence:
            for event in review.events:
                match_steps(event, steps)
        yield {"done": True, "fusion": evidence, "samples": review.samples, "pairs": review.pairs,
               "raw_pairs": review.raw_pairs, "caregivers": review.caregivers,
               "events": review.events, "groups": review.groups,
               "research_models": sorted(review.trajectory.kinds),
               "model_windows": review.trajectory.windows,
               "bed_tracking": bed.stats() if locator is not None else None}
    except Exception:
        logger.exception("双人动作复核失败")
        yield {"error": "识别中断，请检查视频和服务端日志"}
    finally:
        source.release()
        if fusion:
            fusion.close()
        if engine is not None:
            engine.close()

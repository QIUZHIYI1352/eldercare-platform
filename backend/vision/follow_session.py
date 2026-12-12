"""Web 内嵌「跟练参照」会话：后台线程读摄像头 → 锁护理员 → 逐帧 3D 特征
→ 与示范模板在线对齐，输出实时进度 + 相似度 + 画面。

与 MonitorSession（离散动作命中 + 流程步骤比对）不同，本会话做的是
「连续跟练对齐」：示范视频是一整段姿态序列，学员照做，摄像头姿态与序列
逐帧对齐，回答「跟到哪了、像不像」。

左右语义说明：摄像头画面**不做镜像翻转**（与示范视频保持一致的左右语义，
否则 l/r 特征会互换，对齐失真）。「照镜子」的体验交给前端用 CSS 镜像显示，
不影响后端特征。
"""
import logging
import threading
import time

import numpy as np

import config
from backend.vision.video_source import VideoSource, use_video_clock
from backend.vision.pose_engine import PoseEngine
from backend.vision.hand_engine import HandEngine, draw_hands
from backend.vision.person_lock import pick_caregiver_index
from backend.vision.follow_align import FollowAligner
from backend.vision.template_matcher import features_to_vector, missing_keys
from backend.vision import feature_guard as guard_mod
from backend.vision.session_security import (
    COMPLETED_SESSION_RETENTION_SECONDS, MAX_ACTIVE_SESSIONS,
    MAX_ACTIVE_SESSIONS_PER_USER, SessionLimitError, frame_tokens,
)

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

logger = logging.getLogger(__name__)


class FollowSession:
    def __init__(self, source, template, user_id=""):
        self.source = source
        self.template = template
        self.user_id = user_id
        self.space = (template.get("space") or "3d").strip().lower()
        self.aligner = FollowAligner(template["vectors"], template["ts"])

        self._running = False
        self._finished_at = 0.0
        self._thread = None
        self._error = None
        self._lock = threading.Lock()
        self._jpeg = None
        self._jpeg_lock = threading.Lock()
        self._jpeg_ts = 0.0
        self._last_consumer = time.time()
        self._guard = None
        self._state = self._empty_state()

    def _empty_state(self):
        tpl = self.template
        return {
            "running": True, "error": None,
            "template": {
                "id": tpl.get("id", ""), "name": tpl.get("name", ""),
                "video": tpl.get("video_served", ""),
                "duration": tpl.get("duration", 0),
                "frames": tpl.get("frames", 0),
            },
            "progress_sec": 0.0, "progress": 0.0,
            "demo_sec": 0.0,
            "sim": 0.0, "score": 0.0,
            "locked": False, "lock_mode": None, "off_screen": 0,
            "n_scored": 0, "n_locked": 0, "n_gated": 0,
            "unstable_frames": 0, "hands_seen": False,
            "pose_now": None,
        }

    def start(self):
        self._start_wall = time.time()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def get_jpeg(self):
        self._last_consumer = time.time()
        with self._jpeg_lock:
            return self._jpeg, self._jpeg_ts

    def get_state(self):
        with self._lock:
            return dict(self._state)

    def _set_state(self, **kw):
        with self._lock:
            self._state.update(kw)

    def _publish_jpeg(self, frame):
        now = time.time()
        if self._jpeg is not None and (now - self._last_consumer) > config.PREVIEW_IDLE_SEC:
            return
        min_interval = 1.0 / max(1.0, config.PREVIEW_FPS)
        if (now - self._jpeg_ts) < min_interval:
            return
        try:
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            if ok:
                with self._jpeg_lock:
                    self._jpeg = buf.tobytes()
                    self._jpeg_ts = time.time()
        except Exception:
            pass

    def _lock_person(self, frame, poses):
        """锁护理员：深色衣服优先；单人场景回退到唯一的人；多人无深色则不锁。"""
        idx = pick_caregiver_index(frame, poses)
        if idx is not None:
            return idx, "dark"
        if len(poses) == 1:
            return 0, "single"
        return None, None

    @staticmethod
    def _pose_now(pts2d):
        """把当前帧的 2D 关键点压成人类可读的姿态读数（用于「识别到我了」反馈）。

        与对齐用的 3D 特征空间无关：这里刻意用 2D 图像空间特征，语义直观
        （躯干前倾角度、手相对肩的高度、肘角），并带上关键点可见度，供前端
        显示「系统读到你的姿态了」，同时提示半身入镜（可见度低）的问题。
        """
        if not pts2d or len(pts2d) < 33:
            return None
        f = PoseEngine.compute_features(pts2d)
        if not f:
            return None
        return {
            "trunk": round(f.get("trunk_inclination", 0.0), 1),
            "l_hand": round(f.get("hand_height_left", 0.0), 2),
            "r_hand": round(f.get("hand_height_right", 0.0), 2),
            "l_elbow": int(round(f.get("left_elbow_angle", 0.0))),
            "r_elbow": int(round(f.get("right_elbow_angle", 0.0))),
            "vis": int(round(f.get("visibility", 0.0) * 100)),
        }

    def _run(self):
        try:
            self._run_impl()
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._error = str(e)
            self._set_state(running=False, error=str(e))
            self._running = False
        finally:
            self._finished_at = time.time()

    def _run_impl(self):
        if cv2 is None:
            self._error = "未安装 opencv，无法启动跟练"
            self._running = False
            return
        cap = VideoSource(self.source)
        if not cap.open():
            self._error = f"无法打开视频源: {self.source}"
            self._running = False
            return
        engine = PoseEngine(fps=cap.fps, num_poses=2, min_detection=0.3,
                            min_presence=0.3)
        hand_engine = HandEngine()
        self._guard = guard_mod.FeatureGuard(fps=cap.fps)

        off_since = None
        n_locked = n_gated = 0
        fidx = 0
        # 示范视频播放时间轴：文件源按视频时间轴（测试/回放），
        # 摄像头/流按墙钟（学员跟着前端播放的示范视频同步做）。
        video_clock = use_video_clock(self.source)
        while self._running:
            ok, frame = cap.read()
            if not ok:
                if cap.eof:
                    break
                time.sleep(0.05)
                continue
            fidx += 1
            # 不做镜像翻转：保持与示范模板一致的左右语义（见模块文档）
            poses = engine.detect_all(frame)
            idx, lock_mode = self._lock_person(frame, poses)
            if idx is None:
                if off_since is None:
                    off_since = time.time()
                off = int(time.time() - off_since) if off_since else 0
                self._set_state(locked=False, lock_mode=None, off_screen=off)
                self._publish_jpeg(frame)
                continue
            off_since = None
            n_locked += 1
            pts2d, pts3d = poses[idx]
            engine.draw(frame, pts2d)
            # 手部细节：ROI 检测 + 骨架叠加（进食护理的拿勺/喂饭/擦嘴在此可见）
            hands_list = hand_engine.detect_for_poses(
                frame, [poses[idx]], ts_ms=int(fidx * 1000 / cap.fps))
            hands = hands_list[0] if hands_list else {"left": None, "right": None}
            draw_hands(frame, hands)
            self._publish_jpeg(frame)
            # 实时姿态读数：与「跟示范像不像」解耦，先让用户确认「识别到我本人」。
            pose_now = self._pose_now(pts2d)

            if not pts3d:
                # 3D 关键点拿不到：这一帧不做对齐，但画面照常推、姿态照常读
                self._set_state(locked=True, lock_mode=lock_mode, off_screen=0,
                                pose_now=pose_now)
                continue

            feats = PoseEngine.compute_features_3d(pts3d, hands=hands, pts2d=pts2d)
            gate_ok, _why, bad = self._guard.check(feats, time.time())
            if not gate_ok:
                n_gated += 1
                feats = self._guard.repair(feats, bad)
            miss = missing_keys(feats, self.space)
            if miss:
                self._set_state(locked=True, lock_mode=lock_mode, off_screen=0)
                continue
            vec = features_to_vector(feats, self.space)
            demo_sec = (fidx / cap.fps) if video_clock else (time.time() - self._start_wall)
            progress_sec, sim, dist = self.aligner.update(vec, demo_sec)
            self._set_state(
                locked=True, lock_mode=lock_mode, off_screen=0,
                demo_sec=round(demo_sec, 2),
                progress_sec=round(progress_sec, 2),
                progress=round(self.aligner.progress, 4),
                sim=round(sim, 3), score=self.aligner.avg_score,
                n_scored=self.aligner.n_scored, n_locked=n_locked,
                n_gated=n_gated, unstable_frames=self._guard.gated,
                hands_seen=bool(hands.get("left") or hands.get("right")),
                pose_now=pose_now,
            )

        cap.release()
        engine.close()
        hand_engine.close()
        self._set_state(running=False)
        self._running = False


class FollowManager:
    _instance = None

    def __init__(self):
        self._sessions = {}
        self._lock = threading.Lock()

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def start(self, source, template, user_id=""):
        import uuid
        with self._lock:
            self._prune_finished_locked()
            active = [s for s in self._sessions.values()
                      if s._thread and s._thread.is_alive()]
            if len(active) >= MAX_ACTIVE_SESSIONS:
                raise SessionLimitError("平台跟练会话已满，请稍后重试")
            if user_id and sum(1 for s in active if s.user_id == user_id) >= MAX_ACTIVE_SESSIONS_PER_USER:
                raise SessionLimitError("你已达到同时运行的识别会话上限")
            sid = "follow_" + uuid.uuid4().hex[:12]
            sess = FollowSession(source, template, user_id)
            self._sessions[sid] = sess
            try:
                sess.start()
            except Exception:
                self._sessions.pop(sid, None)
                raise
        return sid

    def stop(self, sid):
        with self._lock:
            sess = self._sessions.get(sid)
        if sess:
            sess.stop()
        frame_tokens.revoke_session(sid)
        if sess and sess._thread and sess._thread is not threading.current_thread():
            sess._thread.join(timeout=2.0)
            if not sess._thread.is_alive():
                with self._lock:
                    if self._sessions.get(sid) is sess:
                        self._sessions.pop(sid, None)

    def _prune_finished_locked(self):
        cutoff = time.time() - COMPLETED_SESSION_RETENTION_SECONDS
        expired = [sid for sid, sess in self._sessions.items()
                   if sess._finished_at and sess._finished_at < cutoff]
        for sid in expired:
            self._sessions.pop(sid, None)
            frame_tokens.revoke_session(sid)

    def get(self, sid):
        with self._lock:
            self._prune_finished_locked()
            return self._sessions.get(sid)

    def list_sessions(self):
        with self._lock:
            self._prune_finished_locked()
            return list(self._sessions.keys())


manager = FollowManager.instance()

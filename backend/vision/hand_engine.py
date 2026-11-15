"""手部识别引擎：MediaPipe HandLandmarker 21 关键点/手 + 手腕 ROI 裁剪放大。

## 为什么需要它

进食护理的核心动作（拿勺、喂饭、擦嘴、递杯）细节全在**手部**，而身体姿态
模型（PoseLandmarker）只给出手腕一个点——手指弯曲、抓握、手掌朝向完全
不可见，这正是「动作识别细节不到位」的根因之一。

## 为什么用 ROI 裁剪而不是全图检测

示范视频多为远景，手在画面里只占很小一块。以身体姿态给出的**手腕为中心、
肘腕距离为半径**裁剪局部区域并放大后再检测，让小手占满检测器视野。
实测（163s 双人进食护理视频）：全图检测与 ROI 检出率接近（47%/48%），
但 ROI 能**定位到具体哪只手**（左/右各检一次），全图模式无法区分手归属。

## 运行模式：VIDEO（帧间跟踪）—— IMAGE 已弃用

第一版固定用 IMAGE 模式，理由是「同进程混用 VIDEO 与 IMAGE 会触发
mediapipe 崩溃（实测 stack buffer overflow）」。这个结论只对 IMAGE 成立；
实测 PoseLandmarker(VIDEO) + HandLandmarker(VIDEO) 同进程**不崩**。

而 IMAGE 模式的代价是实打实的：每帧独立检测、无帧间跟踪，进食护理中
手频繁被老人/被子短暂遮挡，遮挡即漏检——实测（163s 双人进食护理视频）
手部检出率只有 66%。改 VIDEO 模式后，帧间跟踪能跨遮挡维持手部位置，
检出率升到 **96%**。这正是「细节识别不到位」的根因之一。

注意：VIDEO 模式要求单调递增时间戳，且跟踪状态绑定固定手。因此左右手
各用**一个独立的 landmarker**（num_hands=1），各自维护时间戳，互不影响。

## 手部缺失的约定（重要）

手检不出（遮挡/出画）时输出 None。手部特征约定 **0.0 = 未检出哨兵**：
- grip / hand_to_face 都是正数比值，0.0 不可能是真实值；
- 录制侧对缺失帧用「有效帧均值」回填（见 follow_template.py）；
- 对齐侧用「模板均值」替代（Z-score 后恰为 0，对距离零贡献），
  见 follow_align.py。两侧都不让缺失值变成噪声混进相似度。
"""
import logging
import os
import urllib.request

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

try:
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision
    _HAS_MP = True
except Exception:  # pragma: no cover
    mp = None
    mp_python = None
    vision = None
    _HAS_MP = False

logger = logging.getLogger(__name__)

# MediaPipe 手部 21 关键点索引
HAND_LM = {
    "wrist": 0,
    "thumb_cmc": 1, "thumb_mcp": 2, "thumb_ip": 3, "thumb_tip": 4,
    "index_mcp": 5, "index_pip": 6, "index_dip": 7, "index_tip": 8,
    "middle_mcp": 9, "middle_pip": 10, "middle_dip": 11, "middle_tip": 12,
    "ring_mcp": 13, "ring_pip": 14, "ring_dip": 15, "ring_tip": 16,
    "pinky_mcp": 17, "pinky_pip": 18, "pinky_dip": 19, "pinky_tip": 20,
}

# 手部骨架连接（画叠加用）
HAND_CONNECTIONS = [
    # 掌部五边形
    (0, 1), (1, 2), (2, 3), (3, 4),          # 拇指
    (0, 5), (5, 6), (6, 7), (7, 8),          # 食指
    (5, 9), (9, 10), (10, 11), (11, 12),     # 中指
    (9, 13), (13, 14), (14, 15), (15, 16),   # 无名指
    (13, 17), (17, 18), (18, 19), (19, 20),  # 小指
    (0, 17),                                  # 掌根
]

_HAND_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/"
                   "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task")
_HAND_MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "models", "hand_landmarker.task")

# ROI 半宽 = 肘腕距离 × 该系数；再小会切掉指尖，再大会引入别人/背景的手
_ROI_ARM_SCALE = 1.8
# ROI 裁剪块 resize 到该尺寸再检测（让小手占满检测器视野）
_ROI_SIZE = 256


def ensure_hand_model(path=None):
    """手部模型文件不存在时自动下载，返回路径（失败返回 None）。"""
    path = os.path.abspath(path or _HAND_MODEL_PATH)
    if os.path.exists(path):
        return path
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        logger.info("正在下载 HandLandmarker 模型到 %s ...", path)
        urllib.request.urlretrieve(_HAND_MODEL_URL, path)
        return path
    except Exception as e:  # pragma: no cover
        logger.error("手部模型下载失败: %s", e)
        return None


class HandEngine:
    """手腕 ROI 手部检测 + VIDEO 帧间跟踪：给定每人的身体关键点，输出左右手 21 点。

    输出约定：detect_for_poses 返回 [{...}, ...]，与传入的 poses 一一对应，
    每项是 {"left": [(x,y,z)...] | None, "right": [...]}。
    坐标为**整幅图像**的归一化坐标（ROI 内坐标已换算回全图）。

    升级（IMAGE → VIDEO）：VIDEO 模式带帧间跟踪，能跨短暂遮挡维持手部位置，
    把进食护理场景的手部检出率从 66% 提到 96%（实测）。这是「细节识别」的关键。

    时间戳：左右手各一个独立 landmarker，各自维护单调递增时间戳。
    detect_for_poses 每处理一帧，两只手各走一个时间步；不传 ts_ms 时按
    约 30fps 内部步进。调用方最好传入与视频/墙钟对齐的 ts_ms，让跟踪器的
    平滑参数与真实时间轴一致。
    """

    def __init__(self, model_path=None, min_detection=0.15):
        self.available = False
        self._trackers = None
        self._ts = None
        if not _HAS_MP or cv2 is None:
            return
        model = ensure_hand_model(model_path)
        if not model:
            return
        try:
            def _mk():
                return vision.HandLandmarker.create_from_options(
                    vision.HandLandmarkerOptions(
                        base_options=mp_python.BaseOptions(model_asset_path=model),
                        running_mode=vision.RunningMode.VIDEO,
                        num_hands=1,
                        min_hand_detection_confidence=min_detection,
                        min_hand_presence_confidence=min_detection,
                        min_tracking_confidence=min_detection,
                    ))
            self._trackers = {"left": _mk(), "right": _mk()}
            self._ts = {"left": 0, "right": 0}
            self.available = True
        except Exception as e:  # pragma: no cover
            logger.error("HandLandmarker 初始化失败: %s", e)

    def close(self):
        if self._trackers:
            for t in self._trackers.values():
                try:
                    t.close()
                except Exception:
                    pass

    def _detect_roi(self, side, crop, ts_ms):
        """对某只手的 ROI 裁剪块做一次 VIDEO 跟踪检测，返回 21 点或 None。"""
        img = mp.Image(image_format=mp.ImageFormat.SRGB,
                       data=cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
        try:
            r = self._trackers[side].detect_for_video(img, ts_ms)
        except Exception:
            return None
        if not r.hand_landmarks:
            return None
        return [(lm.x, lm.y, lm.z) for lm in r.hand_landmarks[0]]

    def detect_for_poses(self, frame, poses, ts_ms=None):
        """对每个人的左右手腕各做一次 ROI 检测（VIDEO 帧间跟踪）。

        poses: PoseEngine.detect_all 的输出 [(pts2d, pts3d), ...]。
        返回 [{"left": ...|None, "right": ...|None}, ...]，与 poses 对齐。
        ts_ms: 可选，与视频/墙钟对齐的时间戳（毫秒），让帧间跟踪的平滑参数
        与真实时间一致。不传时内部按约 30fps 步进。

        手腕可见度低时不再直接跳过：坐标仍有估计值，VIDEO 跟踪可自我纠正，
        只有坐标越界（跑到画面外）才放弃。
        """
        out = []
        if not self.available or frame is None or not poses:
            return [{"left": None, "right": None} for _ in poses]
        from backend.vision.pose_engine import LM
        h, w = frame.shape[:2]
        for pts2d, _ in poses:
            hands = {"left": None, "right": None}
            if len(pts2d) < 33:
                out.append(hands)
                continue
            for side in ("left", "right"):
                wp = pts2d[LM[f"{side}_wrist"]]
                ep = pts2d[LM[f"{side}_elbow"]]
                # 坐标越界直接放弃（此时手腕点必是坏值，做 ROI 只会喂垃圾）
                if not (0.0 <= wp[0] <= 1.0 and 0.0 <= wp[1] <= 1.0):
                    continue
                d = float(np.hypot(wp[0] - ep[0], wp[1] - ep[1]))
                r = max(d * _ROI_ARM_SCALE, 0.06)
                cx, cy = wp[0] * w, wp[1] * h
                rw, rh = r * w, r * h
                x0, y0 = max(0, int(cx - rw)), max(0, int(cy - rh))
                x1, y1 = min(w, int(cx + rw)), min(h, int(cy + rh))
                if x1 - x0 < 24 or y1 - y0 < 24:
                    continue
                crop = cv2.resize(frame[y0:y1, x0:x1], (_ROI_SIZE, _ROI_SIZE))
                if ts_ms is not None:
                    cur = int(ts_ms)
                else:
                    self._ts[side] += 33
                    cur = self._ts[side]
                pts = self._detect_roi(side, crop, cur)
                if not pts:
                    continue
                # ROI 内归一化坐标 -> 全图归一化坐标
                hands[side] = [
                    ((p[0] * (x1 - x0) + x0) / w,
                     (p[1] * (y1 - y0) + y0) / h,
                     p[2])
                    for p in pts
                ]
            out.append(hands)
        return out


def _d2(a, b):
    return float(np.hypot(a[0] - b[0], a[1] - b[1]))


def compute_hand_features(hand_pts):
    """由一只手的 21 点计算无量纲细节特征（比值特征，与手在画面中的大小无关）。

    返回 {"grip": 手指抓握度, "spread": 手掌张开度}；手点不足时返回 None。

    - grip：四指指尖到腕的距离均值 / 掌长。握拳时指尖收向掌心 → 比值小；
      张开手掌 → 比值大。拇指单独排除（拇指运动平面与四指不同，混入会糊掉判别）。
    - spread：拇指尖与小指尖距离 / 掌长。持物（勺/杯）时通常小于自然张开。
    """
    if not hand_pts or len(hand_pts) < 21:
        return None
    p = {k: hand_pts[v] for k, v in HAND_LM.items()}
    palm = _d2(p["wrist"], p["middle_mcp"])
    if palm < 1e-6:
        return None
    tips = ["index_tip", "middle_tip", "ring_tip", "pinky_tip"]
    grip = float(np.mean([_d2(p["wrist"], p[t]) for t in tips])) / palm
    spread = _d2(p["thumb_tip"], p["pinky_tip"]) / palm
    return {"grip": grip, "spread": spread}


def hand_to_face(hand_pts, face_pts2d, scale_px):
    """手中心到面部参考点（鼻子）的距离，除以身体尺度（肩宽），无量纲。

    hand_pts: 某只手 21 点；face_pts2d: pose 的鼻子点 (x, y, visibility)；
    scale_px: 肩宽（归一化坐标距离）。喂食/擦嘴类动作的**核心细节量**：
    手够没够到嘴边，身体姿态特征表达不了，只有它能表达。
    """
    if not hand_pts or len(hand_pts) < 21 or face_pts2d is None:
        return None
    if scale_px < 1e-6:
        return None
    tips = ["index_tip", "middle_tip", "ring_tip", "pinky_tip", "wrist"]
    cx = float(np.mean([hand_pts[HAND_LM[t]][0] for t in tips]))
    cy = float(np.mean([hand_pts[HAND_LM[t]][1] for t in tips]))
    return _d2((cx, cy), face_pts2d) / scale_px


def draw_hands(frame, hands, color=(0, 0, 255)):
    """把一只手（或 {"left":..., "right":...} 双手 dict）的骨架叠到画面。"""
    if frame is None or not hands:
        return frame
    h, w = frame.shape[:2]
    if isinstance(hands, dict):
        draw_hands(frame, hands.get("left"), color)
        draw_hands(frame, hands.get("right"), color)
        return frame
    if len(hands) < 21:
        return frame
    pts = [(int(p[0] * w), int(p[1] * h)) for p in hands]
    for a, b in HAND_CONNECTIONS:
        cv2.line(frame, pts[a], pts[b], color, 1)
    for p in pts:
        cv2.circle(frame, p, 2, color, -1)
    return frame

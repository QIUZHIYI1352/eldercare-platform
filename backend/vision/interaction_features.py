"""双人交互特征：护理员 ↔ 老人 的相对几何，服务于「扶起 / 协助转移」这类
依赖对象交互的动作判定。

## 为什么需要（误判根因）

现有 3D 特征（`FEATURE_ORDER_3D` 22 维）全是「护理员一个人」的姿态运动学。
「扶起」= 弯腰靠近 + 手接触老人 + 发力 + 老人被抬起，而单人姿态回答不了
两个关键问题：

1. 护理员的手有没有碰到老人？
2. 老人有没有真的被抬起来（躯干从水平→直立、重心上升）？

于是「弯腰整理被子」与「扶起老人」在单人特征上几乎相同 —— 必然误判。
本模块补上「交互」这一半：全部是无量纲比值（/老人肩宽），与既有特征同一套
尺度约定，机位敏感性与既有手部/距离类特征一致。

## 为什么跨人距离用 2D、不拼世界坐标

mediapipe 的 `pose_world_landmarks` 以**每个人的髋中心为原点**，多人时各自
原点独立、不在同一个坐标系里 —— 两人世界坐标的相对位置不可靠。而 2D 归一化
图像坐标里两人同在**同一画布**，相对距离是可靠的。比值化（/肩宽）后对
「近正面机位」的视点变化不敏感，这与既有手部/距离类特征用 2D 是同一套权衡
（见 `template_matcher` 的注释）。

## 缺失哨兵（必须读）

老人不在画面（只有护理员一个人）时，交互特征**不能**像手部那样回填 0.0：
`elder_trunk_lean` 的 0.0 语义是「躯干完全直立」，会被 `<= 45` 这类条件
**误判成已满足** —— 单人弯腰也会误报「扶起」。

因此缺失时用一组**安全哨兵**（`NO_ELDER`）：每个量取一个「天然无法满足其
目标条件」的值（躯干角取 90=水平、手到躯干取 5.0=很远、髋高取 0=最低），
并额外输出 `elder_present=0.0`。这样即使状态机规格漏写了 `elder_present`
条件，缺失时也不会误报；写对了更会用 `elder_present == 1` 显式把关。
"""

import numpy as np

from backend.vision.pose_engine import LM, PoseEngine

# 老人不在画面时，各交互特征的安全哨兵（天然不满足目标条件的值）。
# 目标条件约定：elder_trunk_lean 用 <=，elder_hip_height 用 >=，
# hand_to_torso / body_distance 用 <=。哨兵取相反方向，确保误报不可能。
NO_ELDER = {
    "elder_present": 0.0,
    "elder_trunk_lean": 90.0,   # 90° = 躯干水平，绝不满足「已坐起」
    "elder_hip_height": 0.0,    # 最低，绝不满足「被抬高」
    "l_hand_to_torso": 5.0,     # 很远，绝不满足「接触」
    "r_hand_to_torso": 5.0,
    "hand_to_torso": 5.0,
    "body_distance": 5.0,
}

# 老人侧特征（由老人关键点算出）。这些量只在 elder_present==1 时有意义，
# 状态机规格若引用了它们却没用 elder_present 把关，validate_state_spec 会告警。
ELDER_SIDE_KEYS = (
    "elder_trunk_lean", "elder_hip_height",
    "l_hand_to_torso", "r_hand_to_torso", "hand_to_torso", "body_distance",
)

FEATURE_NAMES = tuple(NO_ELDER.keys())


def _dist2(a, b):
    return float(np.hypot(a[0] - b[0], a[1] - b[1]))


def _seg_dist2(p, a, b):
    """点 p 到线段 ab 的二维距离（护理员手到老人躯干的「最近点」）。"""
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    denom = dx * dx + dy * dy
    if denom < 1e-12:
        return _dist2(p, a)
    t = ((p[0] - ax) * dx + (p[1] - ay) * dy) / denom
    t = max(0.0, min(1.0, t))
    return _dist2(p, (ax + t * dx, ay + t * dy))


def _mid(pts2d, i, j):
    return ((pts2d[i][0] + pts2d[j][0]) / 2.0,
            (pts2d[i][1] + pts2d[j][1]) / 2.0)


def compute_pair_features(caregiver_pts2d, elderly_pts2d):
    """计算护理员↔老人的交互特征。

    caregiver_pts2d / elderly_pts2d：`PoseEngine.detect_all` 输出的各自 2D
    归一化关键点 `[(x, y, visibility), ...]`（需 ≥33 点，索引与 mediapipe 一致）。

    返回 dict（键见 `FEATURE_NAMES`），值全为 float：
    - l/r_hand_to_torso  护理员左右手腕到老人躯干（肩中点—髋中点线段）的最近距离 / 老人肩宽
    - hand_to_torso      上述两者的较小值（「最近的那只手」）
    - elder_trunk_lean   老人躯干倾角（0=直立、90=水平，>90=头低于髋）
    - elder_hip_height   老人髋中心相对身体顶端的归一化高度（越大越「立起来」）
    - body_distance      两人躯干中心距离 / 老人肩宽
    - elder_present      老人是否在画面（0.0/1.0）

    老人缺失时返回 `NO_ELDER` 安全哨兵（见模块文档，绝不误判「已接触/已坐起」）。
    """
    if (not caregiver_pts2d or not elderly_pts2d
            or len(caregiver_pts2d) < 33 or len(elderly_pts2d) < 33):
        return dict(NO_ELDER)

    sw = _dist2(elderly_pts2d[LM["left_shoulder"]],
                elderly_pts2d[LM["right_shoulder"]])
    if not sw or sw < 1e-6:
        return dict(NO_ELDER)
    scale = sw

    esh = _mid(elderly_pts2d, LM["left_shoulder"], LM["right_shoulder"])
    ehip = _mid(elderly_pts2d, LM["left_hip"], LM["right_hip"])

    lw = caregiver_pts2d[LM["left_wrist"]]
    rw = caregiver_pts2d[LM["right_wrist"]]
    out = {}
    out["l_hand_to_torso"] = _seg_dist2((lw[0], lw[1]), esh, ehip) / scale
    out["r_hand_to_torso"] = _seg_dist2((rw[0], rw[1]), esh, ehip) / scale
    out["hand_to_torso"] = min(out["l_hand_to_torso"], out["r_hand_to_torso"])

    # 老人侧响应：躯干倾角与髋中心高度（「被抬起」的客观证据）
    ef = PoseEngine.compute_features(elderly_pts2d)
    out["elder_trunk_lean"] = float(ef.get("trunk_inclination", 90.0))
    out["elder_hip_height"] = float(ef.get("hip_center_height", 0.0))

    csh = _mid(caregiver_pts2d, LM["left_shoulder"], LM["right_shoulder"])
    out["body_distance"] = _dist2(csh, esh) / scale
    out["elder_present"] = 1.0
    return out

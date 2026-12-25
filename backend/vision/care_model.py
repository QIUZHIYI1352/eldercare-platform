"""Research-only trajectory evidence. Predictions never complete a care step."""
from collections import deque
from functools import lru_cache
import json
import logging
import math
import os
from pathlib import Path

from .pose_engine import cv2

MODEL = Path(__file__).resolve().parents[2] / "data" / "care_research" / "candidate.json"
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def load_models():
    if os.getenv("CARE_RESEARCH_MODEL") != "1" or cv2 is None:
        return {}
    try:
        data = json.loads(MODEL.read_text("utf-8"))
        if data["schema"] != 1:
            raise ValueError("model version")
        # Seven-frame and three-frame wrist features have equal dimensions but different semantics.
        models = {k: data["models"][k] for k in ("roll", "lift")}
        models["mouth"] = data["models"]["mouth_short"]
        for kind, features in (("roll",112), ("lift",42), ("mouth",28)):
            model = models[kind]
            if not 0 < model["threshold"] <= model["strict"] <= 1.01 or not model["trees"]:
                raise ValueError("model metadata")
            for tree in model["trees"]:
                if not tree:
                    raise ValueError("empty tree")
                for j, (k, t, left, right, p) in enumerate(tree):
                    if not all(type(v) is int for v in (k, left, right)) or not math.isfinite(t):
                        raise ValueError("invalid node type")
                    if not 0 <= p <= 1 or not (k == -2 or
                            (0 <= k < features and j < left < len(tree) and j < right < len(tree))):
                        raise ValueError("invalid decision tree")
        return models
    except (OSError, KeyError, ValueError, TypeError):
        logger.warning("研究模型不可用，保留规则与人工核对", exc_info=True)
        return {}


def predict(model, features):
    total = 0.
    for tree in model["trees"]:
        index = 0
        while True:
            key, threshold, left, right, probability = tree[index]
            if key == -2:
                total += probability
                break
            index = left if features[key] <= threshold else right
    return total / len(model["trees"])


class Trajectories:
    """Keep only a few seconds of visible, contiguous two-person tracks."""
    def __init__(self, groups, models=None):
        self.models = load_models() if models is None else models
        self.kinds = set(self.models).intersection(groups)
        self.windows = {k: 0 for k in self.kinds}
        self.reset()

    def reset(self):
        self.body = deque(maxlen=13)
        self.wrists = {15: deque(maxlen=3), 16: deque(maxlen=3)}
        self.scores = {}
        self.last = None
        self.last_roll = -100
        self.roll_hits = 0

    def detail(self, kind, t, wrist=None):
        if kind not in self.kinds:
            return ""
        key = (kind, wrist)
        if key not in self.scores or t-self.scores[key][0] > 1.5:
            return " · 模型轨迹不足"
        value = self.scores[key][1]
        level = "较强" if value >= self.models[kind]["strict"] else (
            "一般" if value >= self.models[kind]["threshold"] else "较弱")
        target = {"lift": "躯干上升", "roll": "翻身", "mouth": "手向头部移动"}[kind]
        return f" · {target}模型信号{level}（{value:.2f}，非合格概率）"

    def record(self, kind, t, x, wrist=None):
        value = predict(self.models[kind], x.astype("float32"))
        self.windows[kind] += 1
        key = (kind, wrist)
        prior = self.scores.get(key)
        if kind == "mouth" or prior is None or t-prior[0] > 1.5 or value >= prior[1]:
            self.scores[key] = (t, value)
        return value

    def update(self, t, a, b, observed, visible_wrists, head_ok):
        if not self.kinds:
            return None
        from .trajectory_features import torso, reach
        import numpy as np
        if self.last is not None and not 0 < t-self.last <= .36:
            self.reset()
        self.last = t
        if "mouth" in self.kinds:
            for i, seq in self.wrists.items():
                if not head_ok or i not in visible_wrists or np.linalg.norm(np.subtract(b[11],b[12])) < 30:
                    seq.clear()
                    self.scores.pop(("mouth",i), None)
                    continue
                seq.append((t,[b[0], a[i], b[11], b[12]]))
                if len(seq) == 3 and .24 <= t-seq[0][0] <= .52:
                    data = np.asarray([row for _,row in seq])
                    widths = np.linalg.norm(data[:,2]-data[:,3],axis=1)
                    jumps = np.linalg.norm(np.diff(data,axis=0),axis=2)
                    if np.isfinite(data).all() and jumps.max() < 1.3 * widths.mean():
                        self.record("mouth", t, reach(data[None])[0], i)
                    else:
                        self.scores.pop(("mouth",i),None)
                else:
                    self.scores.pop(("mouth",i),None)
        if not self.kinds.intersection({"roll", "lift"}):
            return None
        body = np.asarray([b[i] for i in (11,12,23,24)], dtype=float)
        shoulder, hip = body[:2].mean(0), body[2:].mean(0)
        size = float(np.linalg.norm(shoulder-hip))
        if (not observed or size < 35 or not np.isfinite(body).all() or
                (self.body and np.linalg.norm(body-self.body[-1][1],axis=1).max() > .6*size)):
            self.body.clear()
            self.scores.pop(("lift",None),None)
            self.scores.pop(("roll",None),None)
            self.roll_hits = 0
            return None
        near = any(np.linalg.norm(body-a[i],axis=1).min() <= .7*size for i in visible_wrists)
        self.body.append((t,body,near))
        if len(self.body) < 13 or not 1.6 <= t-self.body[0][0] <= 2.6:
            self.roll_hits = 0
            return None
        window = np.stack([row for _,row,_ in self.body])
        lift, roll = torso(window[None])
        if "lift" in self.kinds:
            self.record("lift",t,lift[0])
        if "roll" not in self.kinds:
            return None
        value = self.record("roll",t,roll[0])
        # Reject still poses, vertical trunks, and unassisted movement. Require change in shoulder
        # or hip orientation relative to the trunk, not just translation through the frame.
        change = max(np.linalg.norm((window[-2:,j]-window[-2:,j+1]).mean(0) -
                                    (window[:2,j]-window[:2,j+1]).mean(0)) for j in (0,2))/size
        plausible = (abs(shoulder[0]-hip[0]) > .52*size and change > .14
                     and sum(nearby for _,_,nearby in self.body) >= 3)
        self.roll_hits = self.roll_hits+1 if plausible and value >= self.models["roll"]["strict"] else 0
        if self.roll_hits >= 2 and t-self.last_roll > 3:
            self.last_roll = t
            return (self.body[0][0], "肩髋方向变化且护理员手腕靠近，需核对起止体位" + self.detail("roll",t))
        return None

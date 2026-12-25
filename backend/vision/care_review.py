"""护理双人复核。只输出可复核的视觉证据，不写入学员成绩。"""
from collections import deque
from dataclasses import dataclass
from math import atan2, degrees, dist

from .action_recognizer import evaluate_conditions
from .obs_guard import LANDMARK_DEPS, VIS_LIMIT
from .person_lock import torso_brightness
from .care_model import Trajectories
from .pose_engine import LM, PoseEngine


def visible(p, *indices):
    return all(0 <= p[i][0] <= 1 and 0 <= p[i][1] <= 1 and
               p[i][2] >= VIS_LIMIT for i in indices)


def center(a, b):
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def pixels(p, w, h):
    return [(x*w, y*h) for x, y, _ in p]


def roles(frame, poses, uniform):
    """服装明暗由用户指定。两人颜色太近、重复骨架或单人不确定时拒识。"""
    people = []
    for p, world in poses:
        if len(p) < 33 or not visible(p, 11, 12):
            continue
        value = torso_brightness(frame, p)
        if value is not None:
            people.append((value, p, world))
    people.sort(key=lambda row: row[0], reverse=uniform == "light")
    if not people:
        return None, None
    value, p, world = people[0]
    if len(people) == 1:
        if (uniform == "dark" and value >= 80) or (uniform == "light" and value <= 150):
            return None, None
        return (p, world), None
    other, elder, _ = people[1]
    if (abs(value - other) < 35 or
            dist(center(p[11], p[12]), center(elder[11], elder[12])) < .065):
        return None, None
    return (p, world), elder


@dataclass
class Support:
    """被照护者肩髋与护理员同一手腕的二维相对运动。"""
    lean: float
    height: float
    length: float
    hip: tuple
    wrist: int
    wrist_height: float


def support(p, e, a, b):
    if not visible(e, 23, 24):
        return None
    shoulder, hip = center(b[11], b[12]), center(b[23], b[24])
    length = dist(shoulder, hip)
    if length < 35:
        return None
    # 手部须靠近肩或上躯干。距离是二维投影，不能证明施力。
    targets = [shoulder, b[11], b[12], center(shoulder, hip)]
    choices = [(min(dist(a[i], t) for t in targets), i)
               for i in (15, 16) if visible(p, i)]
    if not choices:
        return None
    gap, wrist = min(choices)
    if gap > .45 * length:
        return None
    height = hip[1] - shoulder[1]
    lean = degrees(atan2(abs(shoulder[0] - hip[0]), height))
    return Support(lean, height, length, hip, wrist, hip[1] - a[wrist][1])


class Lift:
    """持续扶持准备 → 同向上移 → 坐姿稳定。失去观测立即清空。"""
    def __init__(self):
        self.reset()

    def reset(self):
        self.base = self.previous = self.stable = self.end_angle = None
        self.armed = False
        self.moving = 0

    def update(self, t, s):
        if s is None:
            self.reset()
            return None
        if self.base:
            b = self.base
            if (t - self.last > .36 or t - self.start > 9 or
                    b.wrist != s.wrist or not .65 <= s.length/b.length <= 1.5 or
                    dist(s.hip, self.previous.hip) > .32*b.length or
                    abs(s.lean - self.previous.lean) > 23):
                self.reset()
        self.last = t
        if not self.base:
            if 55 <= s.lean <= 110:
                self.start, self.base, self.previous = t, s, s
            return None
        if not self.armed:
            if abs(s.lean - b.lean) > 10:
                self.reset()
                return None
            self.armed = t - self.start >= .30
        elif (s.lean < self.previous.lean - 1 and
              s.height > self.previous.height and
              s.wrist_height > self.previous.wrist_height):
            self.moving += 1
        self.previous = s
        rise = (s.height - b.height) / b.length
        if (self.moving >= 2 and b.lean - s.lean >= 25 and s.lean <= 35
                and rise >= .25 and s.wrist_height - b.wrist_height >= .12*b.length):
            if self.stable is None or abs(s.lean - self.end_angle) > 8:
                self.stable, self.end_angle = t, s.lean
            if t - self.stable >= .8:
                result = self.start, f"躯干偏角 {b.lean:.0f}° → {s.lean:.0f}°，肩相对髋上移 {rise:.2f} 倍初始躯干长，同侧腕随动，坐姿持续 ≥0.8 秒"
                self.reset()
                return result
        else:
            self.stable = None
        return None


def step_kind(step, action):
    # 历史库的「协助坐直」绑定的是通用弯腰，不能直接用它判定扶起。
    if step.get("evidence") in ("manual", "wash", "lift", "mouth", "hands", "roll"):
        return step["evidence"]
    name = step["name"]
    if any(word in name for word in ("扶起", "坐起", "坐直")) or "扶起" in action.get("name", ""):
        return "lift"
    if any(word in name for word in ("协助翻身", "模拟翻身", "翻向侧卧", "翻回仰卧", "协助老人翻身")):
        return "roll"
    if any(word in name for word in ("喂食", "喂饭", "喂水", "递水", "递饮", "饮水", "喝水", "擦嘴", "擦口", "擦拭嘴", "擦拭口", "漱口", "协助进食")):
        return "mouth"
    if any(word in name for word in ("持碗", "递碗", "递餐具", "交接餐具", "餐具交接", "递杯", "递勺")):
        return "hands"
    if "洗手" in name or "搓洗" in name:
        return "wash"
    if action.get("conditions") and action.get("template_type") in (None, "", "rule"):
        return "rule:" + action["id"]
    return "manual"


class CareReview:
    def __init__(self, steps, actions, uniform="dark"):
        self.uniform = uniform
        self.groups = {}
        self.rules = {}
        for step in steps:
            action = actions.get(step.get("action_id"), {})
            kind = step_kind(step, action)
            self.groups.setdefault(kind, []).append(step["order"])
            if kind.startswith("rule:"):
                self.rules[kind] = action
        self.lift = Lift()
        self.trajectory = Trajectories(self.groups)
        self.last = self.anchor = None
        self.samples = self.pairs = self.raw_pairs = self.caregivers = 0
        self.holds = {}
        self.events = []
        self.far = {}
        self.rub = deque()
        self.current = []

    def reset(self):
        self.lift.reset()
        self.trajectory.reset()
        self.holds.clear()
        self.far.clear()
        self.rub.clear()
        self.anchor = None

    def _event(self, kind, start, t, label, detail):
        event = dict(kind=kind, orders=self.groups.get(kind, []), label=label,
                     detail=detail, start=round(start, 2), end=round(t, 2))
        self.events.append(event)
        return event

    def add_bed_candidate(self, t, kind, start, detail):
        # Bed observations are only used by the non-scoring studio / review stream.
        if kind not in self.groups or any(e["kind"] == kind and e["end"] >= start-.5
                                          for e in self.events):
            return
        title = "卧床坐起候选" if kind == "lift" else "卧床翻身候选"
        event = self._event(kind, start, t, title, detail)
        event["source"] = "bed"
        event["trigger"] = round(t, 2)
        self.current.append(event)

    def _hold(self, key, t, seconds, kind, label, detail, gap=.36):
        begin, last, n, event = self.holds.get(key, (t, t, 0, None))
        if t-last > gap:
            begin, n, event = t, 0, None
        n += 1
        if event is None and t-begin >= seconds and n >= 3:
            event = self._event(kind, begin, t, label, detail)
        if event is not None:
            event["end"] = round(t, 2)
            self.current.append(event)
        self.holds[key] = begin, t, n, event

    def update(self, t, frame, poses, cut=False):
        self.current = []
        self.samples += 1
        self.raw_pairs += int(len(poses) == 2)
        caregiver, elder = roles(frame, poses, self.uniform)
        if cut or (self.last is not None and not 0 < t-self.last <= .36):
            self.reset()
        self.last = t
        if not caregiver:
            self.reset()
            return "未锁定护理员，请检查服装明暗、双肩与遮挡"
        self.caregivers += 1
        p, world = caregiver
        h, w = frame.shape[:2]
        a = pixels(p, w, h)
        shoulder = center(a[11], a[12])
        b = pixels(elder, w, h) if elder else None
        target = center(b[11], b[12]) if b else None
        if self.anchor:
            old, old_target = self.anchor
            if (dist(shoulder, old) > .22*w or
                    (target and old_target and dist(target, old_target) > .12*w)):
                self.reset()
        self.anchor = shoulder, target
        self._single(t, p, world, a, shoulder)
        if not elder:
            self.lift.reset()
            self.trajectory.reset()
            self.far.clear()
            for key in ("mouth15", "mouth16", "hands"):
                self.holds.pop(key, None)
            return "仅锁定护理员，暂不判定双人动作"
        self.pairs += 1
        turn = self.trajectory.update(t, a, b, visible(elder, 23, 24),
                                      [i for i in (15,16) if visible(p,i)], visible(elder, 0))
        if turn:
            self.current.append(self._event("roll", turn[0], t, "翻身体位变化候选", turn[1]))
        lift = self.lift.update(t, support(p, elder, a, b))
        if lift:
            self.current.append(self._event("lift", lift[0], t, "扶起轨迹候选", lift[1] + self.trajectory.detail("lift", t)))
        scale = dist(b[11], b[12])
        if scale >= max(30, .045*w):
            self._interaction(t, p, elder, a, b, scale)
        return "双人已锁定" if visible(elder, 23, 24) else "双人已锁定，髋部不清，无法判断坐起"

    def _single(self, t, p, world, a, shoulder):
        if visible(p, 23, 24):
            hip = center(a[23], a[24])
            angle = degrees(atan2(abs(hip[0]-shoulder[0]), hip[1]-shoulder[1]))
            if 28 <= angle <= 85:
                self._hold("bend", t, .5, "bend", "护理员躯干倾斜",
                           f"躯干偏离竖直约 {angle:.0f}°，单独弯腰不能证明扶起")
            else:
                self.holds.pop("bend", None)
        if self.groups.get("wash"):
            self._rub(t, p, a, shoulder)
        if not self.rules:
            return
        feats = PoseEngine.compute_features_3d(world) if world else {}
        feats.update(PoseEngine.compute_features(p))
        for key, rule in self.rules.items():
            conditions = rule["conditions"]
            deps = [LANDMARK_DEPS.get(c.get("joint")) for c in conditions]
            if (all(deps) and all(visible(p, LM[j]) for group in deps for j in group)
                    and evaluate_conditions(feats, conditions)):
                detail = "，".join(f"{c['joint']}={feats[c['joint']]:.2f}" for c in conditions)
                self._hold(key, t, float(rule.get("duration") or .5), key, rule["name"], detail)
            else:
                self.holds.pop(key, None)

    def _rub(self, t, p, a, shoulder):
        # 持碗、放餐具也会双手靠近。只保留身前双腕有相对往返的片段。
        width = dist(a[11], a[12])
        mid = center(a[15], a[16])
        if (not visible(p, 15, 16) or width < 35 or dist(a[15], a[16]) > .75*width
                or not 0 <= mid[1]-shoulder[1] <= 1.35*width
                or abs(mid[0]-shoulder[0]) > .65*width):
            self.rub.clear()
            self.holds.pop("wash", None)
            return
        while self.rub and t-self.rub[0][0] > 1.2:
            self.rub.popleft()
        self.rub.append((t, (a[15][0]-a[16][0])/width, (a[15][1]-a[16][1])/width))
        if len(self.rub) < 4 or t-self.rub[0][0] < .49:
            return
        for axis in (1, 2):
            values = [r[axis] for r in self.rub]
            if any((v - values[0] >= .12 and v - values[-1] >= .12) or
                   (values[0] - v >= .12 and values[-1] - v >= .12)
                   for v in values[1:-1]):
                old = self.holds.get("wash")
                if old and t-old[1] <= .5:
                    event = old[3]
                    event["end"] = round(t, 2)
                else:
                    event = self._event("wash", self.rub[0][0], t, "身前双腕往返",
                                        "双腕靠近且有相对往返，需核对搓洗手法")
                self.holds["wash"] = (event["start"], t, 1, event)
                self.current.append(event)
                break

    def _interaction(self, t, p, e, a, b, scale):
        hands = [i for i in (15, 16) if visible(p, i)]
        if visible(e, 9, 10):
            mouth = center(b[9], b[10])
            for i in hands:
                d = dist(a[i], mouth)/scale
                key = f"mouth{i}"
                # 手持餐具时腕在口外，允许同侧食指补证，但不放宽可见度。
                near = d <= .55 or (d <= .75 and visible(p, i+4)
                                    and dist(a[i+4], mouth) <= .38*scale)
                if d >= .85:
                    self.far[i] = t
                if not near:
                    self.holds.pop(key, None)
                elif (t - self.far.get(i, -99) <= 2 or
                      t - self.holds.get(key, (0, -99))[1] <= .36):
                    self._hold(key, t, .28, "mouth", "手靠近对方口部",
                               f"同侧手从远处靠近，腕口距约 {d:.2f} 倍对方肩宽，需核对餐具或毛巾" +
                               self.trajectory.detail("mouth", t, i))
                    if self.holds[key][3] is not None:
                        self.holds[key][3]["wrist"] = i
        near = [dist(a[i], b[j])/scale for i in hands for j in (15, 16) if visible(e, j)]
        if near and min(near) <= .32:
            self._hold("hands", t, .45, "hands", "双方手腕靠近",
                       "间距 ≤ 0.32 倍对方肩宽，需核对持碗或餐具交接")
        elif near:
            self.holds.pop("hands", None)

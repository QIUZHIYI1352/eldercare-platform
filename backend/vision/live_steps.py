"""摄像头按步骤绑定证据。页面显示、事件记录和结束报告共用步骤编号。"""
from bisect import bisect_left

from .action_recognizer import evaluate_conditions
from .assessment import classify_steps
from .care_review import CareReview, roles, step_kind, visible
from .obs_guard import LANDMARK_DEPS
from .pose_engine import LM, cv2

INTERACTIONS = {"wash", "lift", "mouth", "hands", "roll"}


class LiveSteps:
    def __init__(self, steps, actions, uniform="dark"):
        self.uniform = uniform
        self.elder = None
        self.pair_required = False
        self.steps = []
        special = []
        self.generic = set()
        for step in steps:
            aid = step.get("action_id")
            action = actions.get(aid, {})
            kind = step_kind(step, action)
            row = {"name": step["name"], "order": step["order"], "action_id": aid}
            if kind in INTERACTIONS and action.get("template_type") != "state_machine":
                row["evidence"] = kind
                special.append(row)
            else:
                self.generic.add(aid)
            self.steps.append(row)
        self.review = CareReview(special, actions, uniform) if special else None
        self.note = ""
        self.previous = None
        self.targets = {}
        self.events = []
        self.last_sample = None
        self.event_count = 0
        self.extensions = []
        self.labels = {}
        self.waiting = {}

    def detect(self, engine, frame, t):
        if not (self.review or self.pair_required):
            return engine.detect(frame)
        poses = engine.detect_all(frame)
        person, elder = roles(frame, poses, self.uniform)
        self.elder = elder
        if not self.review:
            return (True, *person) if person else (False, [], [])
        if self.last_sample is None or t - self.last_sample >= .14:
            thumb = cv2.resize(frame, (48, 27), interpolation=cv2.INTER_AREA)
            cut = self.previous is not None and cv2.absdiff(self.previous, thumb).mean() > 42
            self.previous = thumb
            self.last_sample = t
            self.note = self.review.update(t, frame, poses, cut)
        elif not person or (not elder and self.review.anchor and self.review.anchor[1]):
            self.review.reset()
        if elder:
            engine.draw(frame, elder)
        return (True, *person) if person else (False, [], [])

    def collect(self, ts):
        """相同片段不能同时满足两步。仅明确的运动轨迹进入匹配。"""
        if not self.review:
            return
        for raw, match in self.extensions:
            if len(ts) > match["end_idx"] and raw["end"] > ts[match["end_idx"]]:
                match["end_idx"] = min(bisect_left(ts, raw["end"]), len(ts)-1)
        for event in self.review.events[self.event_count:]:
            orders = event["orders"]
            if not orders:
                continue
            if event["kind"] in ("mouth", "hands", "roll") or len(orders) != 1:
                for order in orders:
                    self.waiting[order] = event["label"]
                continue
            order = orders[0]
            step = next(s for s in self.steps if s["order"] == order)
            self.labels[event["kind"]] = event["label"]
            self.events.append({
                "action_id": step["action_id"], "evidence": event["kind"],
                "start_idx": min(bisect_left(ts, event["start"]), max(0, len(ts)-1)),
                "end_idx": max(0, len(ts)-1),
            })
            if ts:
                self.extensions.append((event, self.events[-1]))
        self.event_count = len(self.review.events)

    def rules(self, t, pts, features, templates, idx):
        """须观测到稳定的非目标姿势，再进入目标姿势并保持。丢点不能触发。"""
        active = []
        for rule in templates:
            aid = rule["id"]
            conditions = rule.get("conditions") or []
            deps = [LANDMARK_DEPS.get(c["joint"], ()) for c in conditions]
            if (not pts or not features or not conditions
                    or not all(c["joint"] in features for c in conditions)
                    or not all(visible(pts, LM[j]) for group in deps for j in group)):
                self.targets.pop(aid, None)
                continue
            state = self.targets.setdefault(aid, {})
            if t - state.get("last", t) > .4:
                state.clear()
            state["last"] = t
            if not evaluate_conditions(features, conditions):
                state.pop("start", None)
                state.pop("event", None)
                if t - state.setdefault("outside", t) >= .3:
                    state["armed"] = True
                continue
            state.pop("outside", None)
            if "event" in state:
                state["event"]["end_idx"] = idx
                active.append(aid)
            elif state.get("armed"):
                if "start" not in state:
                    state["start"], state["idx"] = t, idx
                if t - state["start"] >= float(rule.get("duration") or .5):
                    event = dict(action_id=aid, start_idx=state["idx"], end_idx=idx)
                    self.events.append(event)
                    state.update(armed=False, event=event)
                    active.append(aid)
        return active

    def status(self):
        outcomes = classify_steps(self.steps, self.events, by_step=True)
        rows, completed, pending = [], [], []
        for step, outcome in zip(self.steps, outcomes):
            order = step["order"]
            if outcome["result"] == "matched":
                status = "done"
                completed.append(order)
            elif order in self.waiting:
                status = "review"
            else:
                status = "order_error" if outcome["result"] == "order_error" else "pending"
                pending.append(order)
            rows.append(dict(step, status=status, hint=self.waiting.get(order)))
        note = self.note
        if self.waiting:
            note += "。待核验的动作仅供复核，不重复计入进度"
        return dict(steps=rows, score=round(100*len(completed)/len(rows), 1) if rows else 0,
                    completed_steps=completed, missed_steps=[],
                    current_step=pending[0] if pending else -1, evidence_note=note)

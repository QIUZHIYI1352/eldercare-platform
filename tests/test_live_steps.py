"""摄像头与结束报告的进食流程回归。"""
import numpy as np
import pytest

from backend.vision.assessment import build_assessment
from backend.vision.live_steps import LiveSteps
from backend.vision.monitor_session import MonitorSession
from tests.test_care_review import scene


def feeding():
    names = ["洗手准备（双手搓洗）", "协助老人坐直前倾", "屈膝下蹲喂食（视线平齐）", "抬臂擦拭口角"]
    steps = [dict(order=i, name=name, action_id=str(i)) for i, name in enumerate(names, 1)]
    # 即使旧流程的四条通用规则同时满足，也不能越过专门的动作证据。
    actions = [dict(id=str(i), name="旧姿态", conditions=[
        dict(joint="hands_distance", op="<=", value=100)]) for i in range(1, 5)]
    return MonitorSession("0", {"steps": steps}, actions, assess=True)


@pytest.mark.parametrize("people", [0, 1, 2])
def test_idle_is_not_an_action(people):
    sess = feeding()
    assert not sess.rule_actions and not sess.seq_matchers
    frame, poses = scene()
    poses[0][0][15] = poses[0][0][16] = (.25, .5, .98)
    for i in range(100):
        sess.live.review.update(i/6, frame, poses[:people])
        sess.live.collect([])
    state = sess.live.status()
    assert not sess._events
    assert state["score"] == 0 and not state["missed_steps"]
    assert [s["status"] for s in state["steps"]] == ["pending"]*4


def test_rubbing_and_shared_mouth_evidence_match_report():
    sess = feeding()
    frame, poses = scene()
    ts = []
    for i, d in enumerate([.5, .45, .25, .60, .50, 1., 1., 1., 1., 1.]):
        poses[0][0][15] = (.25 + d*.05, .55, 1.)
        poses[0][0][16] = (.25 - d*.05, .55, 1.) if i < 6 else (.73, .3, 1.)
        ts.append(i/6)
        sess.live.review.update(i/6, frame, poses)
        sess.live.collect(ts)
    result = sess.live.status()
    assert result["score"] == 25 and result["completed_steps"] == [1]
    assert result["current_step"] == 2 and result["missed_steps"] == []
    assert [s["status"] for s in result["steps"]] == ["done","pending","review","review"]
    assert len(sess._events) == 1
    for s in sess.steps:
        if s["order"] in sess.live.waiting:
            s["review_hint"] = sess.live.waiting[s["order"]]
    _, segments, _ = build_assessment(sess.steps, sess.action_map, sess._events, {"ts": ts})
    assert [s["result"] for s in segments] == ["matched","unobserved","review","review"]


def test_generic_rule_requires_entry_and_no_duplicate_on_dropout():
    rule = dict(id="r", conditions=[dict(joint="hands_distance", op="<=", value=.55)])
    live = LiveSteps([dict(order=n, name="双手靠近", action_id="r") for n in (2, 5)], {"r":rule})
    pts = [(.3,.4,1.)]*33
    for i, x in enumerate([.2]*15 + [1.]*6 + [.2]*10 + [None] + [.2]*12):
        live.rules(i/10, pts if x else [], {"hands_distance": x}, [rule], i)
    state = live.status()
    assert state["completed_steps"] == [2] and state["current_step"] == 5
    assert state["score"] == 50 and len(live.events) == 1


def test_reused_action_cannot_credit_lift():
    live = LiveSteps([dict(order=1, name="协助坐起", action_id="a"),
                      dict(order=2, name="弯腰", action_id="a")], {})
    live.events.append(dict(action_id="a", start_idx=1, end_idx=3))
    assert live.status()["completed_steps"] == [2]


def test_full_idle_session_does_not_save(monkeypatch):
    from backend.vision import monitor_session as ms
    frame, poses = scene()
    sess = feeding()
    class Engine:
        def __init__(self, **kw):
            assert kw["num_poses"] == 2
        def detect_all(self, frame):
            return poses
        def draw(self, *args):
            pass
        def close(self):
            pass
        compute_features = staticmethod(ms.PoseEngine.compute_features)
    frames = iter([frame]*24)
    class Source:
        fps = 6
        eof = True
        def open(self):
            return True
        def read(self):
            img = next(frames, None)
            return img is not None, img
        def release(self):
            pass
    monkeypatch.setattr(ms, "PoseEngine", Engine)
    monkeypatch.setattr(ms, "VideoSource", lambda source: Source())
    monkeypatch.setattr(sess, "_save_record", lambda: pytest.fail("不应保存空白练习"))
    monkeypatch.setattr(ms.time, "time", lambda: next(clock))
    clock = iter(np.arange(0, 400, .16))
    sess.source = "sample.mp4"
    sess._start_wall = 0
    sess._running = True
    sess._run_impl()
    assert sess.get_state()["score"] == 0 and not sess.record_id


def test_non_recording_camera_has_no_frame_timestamps():
    live = feeding().live
    event = {"orders": [1], "kind": "wash", "start": 0.1, "end": 0.4, "label": "双腕往返"}
    live.review.events.append(event)
    live.collect([])
    event["end"] = 0.9
    live.collect([])
    assert live.status()["completed_steps"] == [1]
    assert len(live.events) == 1


def test_segment_follows_evidence_until_end():
    live = feeding().live
    event = {"orders": [1], "kind": "wash", "start": 0.1, "end": 0.4, "label": "双腕往返"}
    live.review.events.append(event)
    live.collect([0, .1, .3, .4])
    event["end"] = 0.9
    live.collect([0, .1, .3, .4, .6, .9, 1.2])
    assert len(live.events) == 1 and live.events[0]["end_idx"] == 5

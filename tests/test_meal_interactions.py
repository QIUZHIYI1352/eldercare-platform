"""Evidence, step selection and review-only boundaries in meal practice."""
import numpy as np
import pytest

from backend.vision.meal_interactions import (
    MealInteractions, Observation, classify, appearance, match_steps, preview_event,
)
from backend.vision.care_review import step_kind

STEPS = [dict(order=i, name=name) for i, name in enumerate(
    ["模拟协助进食", "递水", "擦拭口角", "餐具交接"], 1)]


def series(**data):
    return [Observation(.5, 0, 16, 1.2),
            Observation(1, 0, 16, .35, **data),
            Observation(1.17, 0, 16, .45, **data),
            Observation(2, 0, 16, 1.2)]


def event(kind="mouth"):
    return dict(kind=kind, start=1, end=1.33, label="双人动作", detail="复核",
                orders=[1, 2, 3] if kind == "mouth" else [4], wrist=16)


@pytest.mark.parametrize("k,code,order", [
    (39, "drink", 2), (41, "drink", 2), (42, "feed", 1), (44, "feed", 1),
    (45, "bowl", None),
])
def test_timed_object_match(k, code, order):
    m = MealInteractions()
    m.rows = series(objects=(k,), close=(k,))
    e = event()
    assert preview_event(e, STEPS, m, 1.5)["orders"] == []
    assert e["orders"] == [1, 2, 3]
    result = preview_event(e, STEPS, m, 3)
    assert result["orders"] == ([order] if order else [])
    assert result["interaction"]["code"] == code
    assert result["interaction"]["requires_teacher"]


@pytest.mark.parametrize("change", [
    "outside_mouth", "one_frame", "other_wrist", "cut", "no_return", "unseen_return",
    "no_approach", "duplicate", "wrong_side", "conflict",
])
def test_reject_weak_or_conflicting_feeding_evidence(change):
    m = MealInteractions()
    m.rows = series(objects=(44,), close=(44,))
    before, a, b, after = m.rows
    if change == "outside_mouth":
        a.close = b.close = ()
    if change == "one_frame":
        a.close = ()
    if change == "other_wrist":
        a.wrist = 15
    if change == "cut":
        b.scene = after.scene = 1
    if change == "no_return":
        after.gap = .5
    if change == "unseen_return":
        after.reliable = False
    if change == "no_approach":
        before.gap = .4
    if change == "duplicate":
        a.t = b.t
    if change == "wrong_side":
        a.wrist = b.wrist = 15
    if change == "conflict":
        a.close = b.close = (41, 44)
    e = preview_event(event(), STEPS, m, 4)
    assert not e["orders"] and e["review_only"]


def test_wipe_needs_changing_patch_and_matching_step():
    m = MealInteractions()
    m.rows = series(wipe=True, light=.45)
    e = event()
    m.explain(e)
    assert e["interaction"]["code"] == "wipe"
    full = e.copy()
    match_steps(full, STEPS)
    assert full["orders"] == [3]
    match_steps(e, STEPS[:1])
    assert not e["orders"] and e["review_only"]
    assert m.summary([e])["observations"][0]["label"] == "疑似擦嘴"
    m.rows[0].light = m.rows[-1].light = .5
    assert classify(m.rows, "mouth", 1, 1.33)["code"] == "unknown"
    assert classify(series(light=.5), "mouth", 1, 1.33)["code"] == "unknown"


def test_bowl_in_view_is_not_a_transfer():
    m = MealInteractions()
    m.rows = series(objects=(45,))
    e = event("hands")
    assert preview_event(e, STEPS, m, 4)["orders"] == []
    m.rows[1].shared = m.rows[2].shared = (45,)
    assert preview_event(e, STEPS, m, 4)["orders"] == [4]


def test_extra_edges_never_generate_steps_or_duplicate_events():
    m = MealInteractions()
    m.rows = [Observation(t, 0, 16, 1., thin=True, reliable=False) for t in (1, 1.17, 1.33)]
    assert classify(m.rows, "mouth", 1, 1.33) is None
    assert len(m.summary([])["replay"]) == 1
    assert not m.summary([event()])["replay"]
    m.rows[-1].scene = 1
    assert not m.summary([])["replay"]


def test_repeat_requires_observed_withdrawal_and_never_identifies_food():
    m = MealInteractions()
    m.rows = series()
    m.rows += [Observation(2.4, 0, 16, .3)]
    a, b = event(), dict(event(), start=2.4, end=2.8)
    for e in (a, b):
        m.explain(e)
    m.rows[3].reliable = False
    m.group_reaches([a, b])
    assert a["interaction"]["code"] == "unknown"
    m.rows[3].reliable = True
    m.group_reaches([a, b])
    assert b["interaction"]["code"] == "repeat"
    match_steps(b, STEPS)
    assert b["orders"] == []


def test_crop_outside_frame_and_legacy_step_types():
    assert appearance(np.ones((100, 100, 3), np.uint8), np.array([0, 0]), 60) == (0., False)
    assert [step_kind(s, {}) for s in STEPS] == ["mouth", "mouth", "mouth", "hands"]


@pytest.mark.parametrize("interrupted", [False, True])
def test_file_time_excluded_and_timer_resumes(client, monkeypatch, interrupted):
    from backend import database as db
    from backend.routers import studio
    from tests.conftest import as_student

    h = as_student(client)
    run = client.post("/api/studio/runs", headers=h, json={"lesson_id": "meal"}).json()
    url = "/api/studio/runs/" + run["id"]
    now = [run["since"] + 3]
    monkeypatch.setattr(db, "now", lambda: now[0])

    def source(*args):
        now[0] += 120
        yield dict(recent=[dict(kind="mouth", start=2, end=2.4, orders=[])])
        if interrupted:
            yield dict(error="视频中断")
            return
        yield dict(done=True, samples=40, events=[dict(kind="mouth", start=2, end=2.4, orders=[])])

    monkeypatch.setattr(studio, "review_stream", source)
    resp = client.post(url + "/vision?mode=file", headers={**h, "Content-Type": "video/mp4"},
                       content=b"0000ftypisom")
    assert resp.status_code == 200
    after = client.get(url, headers=h).json()
    assert not after["analyzing_file"] and not after["alerts"]
    assert after["server_time"] - after["since"] == 3
    assert not any(row.get("codes") for row in after["history"])
    now[0] += 300
    assert client.get(url, headers=h).json()["alerts"][0]["kind"] == "超时"

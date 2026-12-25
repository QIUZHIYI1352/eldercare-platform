"""护理动作复核的合成轨迹与拒识边界，不依赖摄像头或数据库。"""
import math

import numpy as np
import pytest

from backend.vision.care_review import CareReview, Lift, Support, roles


def trajectory(angles, stationary=False, missing=(), switch=False):
    detector = Lift()
    events = []
    for i, deg in enumerate(angles):
        height = 100 * math.cos(math.radians(deg))
        s = Support(deg, height, 100, (200, 200),
                    15 if switch and i >= 5 else 16, 30 if stationary else height)
        hit = detector.update(i / 6, None if i in missing else s)
        if hit:
            events.append(hit)
    return events


RISE = [75]*4 + [65, 50, 35, 25] + [24]*9


def test_lift_requires_ordered_stable_motion():
    assert len(trajectory(RISE)) == 1
    assert not trajectory(RISE[:9])
    assert not trajectory(RISE, stationary=True)
    assert not trajectory(RISE, missing={5})
    assert not trajectory(RISE, switch=True)


@pytest.mark.parametrize("angles", [[25]*20, [75]*20, [75]*4+[20]*15, [75]*4+[68, 61]+[58]*10])
def test_no_lift_from_static_pose_cut_or_small_movement(angles):
    assert not trajectory(angles)


def scene():
    frame = np.full((400, 800, 3), 200, dtype=np.uint8)
    frame[:, :400] = 25
    people = []
    for x in (.25, .75):
        p = [(x, .8, 1.)]*33
        p[11], p[12] = (x-.05, .4, 1.), (x+.05, .4, 1.)
        p[23], p[24] = (x-.05, .7, 1.), (x+.05, .7, 1.)
        p[9], p[10] = (x-.01, .3, 1.), (x+.01, .3, 1.)
        people.append((p, []))
    return frame, people


def test_roles_reversed_and_ambiguous():
    frame, poses = scene()
    assert roles(frame, poses[::-1], "dark")[0] == poses[0]
    assert roles(frame, poses, "light")[0] == poses[1]
    frame[:] = 150
    assert roles(frame, poses, "dark") == (None, None)


def test_shared_mouth_trajectory_keeps_both_candidates():
    frame, poses = scene()
    steps = [{"order": 3, "name": "屈膝喂食"}, {"order": 4, "name": "擦拭口角"}]
    review = CareReview(steps, {})
    for i, x in enumerate([.5, .73, .74, .74, .74]):
        poses[0][0][16] = (x, .3, 1.)
        review.update(i/6, frame, poses)
    assert len(review.events) == 1
    assert review.events[0]["orders"] == [3, 4]
    assert review.events[0]["end"] == .67


@pytest.mark.parametrize("case", ["static", "cut", "hidden", "single", "brief"])
def test_no_mouth_hit_without_visible_approach(case):
    frame, poses = scene()
    review = CareReview([], {})
    for i in range(5):
        x = .73 if case == "static" or i > 0 else .5
        if case == "brief" and i > 1:
            x = .5
        poses[0][0][16] = (x, .3, .1 if case == "hidden" else 1.)
        review.update(i/6, frame, poses[:1] if case == "single" else poses,
                      cut=case == "cut" and i == 1)
    assert not review.events


def test_generic_bend_does_not_credit_sitting_up():
    frame, poses = scene()
    steps = [{"order": 2, "name": "协助老人坐直前倾", "action_id": "a"}]
    rule = {"id": "a", "name": "弯腰操作",
            "conditions": [{"joint": "trunk_inclination", "op": ">=", "value": 0}]}
    review = CareReview(steps, {"a": rule})
    for i in range(12):
        review.update(i/6, frame, poses)
    assert review.groups == {"lift": [2]}
    assert not review.events


@pytest.mark.parametrize("distances,y,count", [
    ([.5, .45, .25, .60, .50], .55, 1),
    ([.5, .5, .5, .5, .5], .55, 0),
    ([.5, .45, .25, .60, .50], .95, 0),
])
def test_rubbing_requires_relative_motion_in_front(distances, y, count):
    frame, poses = scene()
    review = CareReview([{"order": 1, "name": "洗手准备"}], {})
    for i, d in enumerate(distances):
        poses[0][0][15] = (.25 + d*.05, y, 1.)
        poses[0][0][16] = (.25 - d*.05, y, 1.)
        review.update(i/6, frame, poses)
    assert len(review.events) == count


def test_index_finger_can_support_visible_wrist():
    frame, poses = scene()
    review = CareReview([{"order": 3, "name": "喂食"}], {})
    for i in range(4):
        poses[0][0][16] = (.68 if i else .5, .3, 1.)
        poses[0][0][20] = (.73 if i else .5, .3, 1.)
        review.update(i/6, frame, poses)
    assert review.events[0]["orders"] == [3]

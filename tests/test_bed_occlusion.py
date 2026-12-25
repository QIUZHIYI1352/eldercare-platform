"""Regression coverage for bounded role recovery and separate replay/trigger times."""
import numpy as np
import pytest

from backend.vision.bed_tracker import BedTracker, posture, coupled_turn
from backend.vision.care_review import CareReview
from tests.test_bed_tracker import frame


@pytest.mark.parametrize("hidden", [1, 2, 7])
def test_partial_anchor_preserves_roles_but_never_tallies_motion(hidden):
    bed = BedTracker(["lift", "roll"])
    for i in range(12):
        points = frame()
        if i >= 6:
            points[hidden] = 0
        assert bed.update(i/6, points) is None
    assert bed.partial_now and bed.current is None
    assert bed.stats()["paired"] == bed.stats()["nearby"] == 6
    assert bed.stats()["partial"] == 6
    bed.update(2, frame())
    assert bed.current is not None and bed.stats()["resumed"] == 1
    assert len(bed.track) == 7 and not bed.partial_now


@pytest.mark.parametrize("mode", ["long", "cut", "both", "jump", "no_hands", "rewind"])
def test_unreliable_reacquisition_breaks_identity(mode):
    bed = BedTracker(["roll"])
    for i in range(6):
        bed.update(i/6, frame())
    count = 10 if mode == "long" else 6
    for i in range(6, 6 + count):
        p = frame()
        p[7] = 0
        if mode == "both":
            p[0] = 0
        if mode == "no_hands":
            p[8:10] = 0
        bed.update(i/6, p, cut=mode == "cut" and i == 8)
    last = frame()
    if mode == "jump":
        last[:, 0] += 180
    bed.update(.2 if mode == "rewind" else (6+count)/6, last)
    assert bed.generation > 0 and bed.current is None
    assert len(bed.track) == 1


def test_pose_changes_entirely_while_hidden_do_not_count():
    bed = BedTracker(["lift", "roll"])
    for i in range(48):
        p = frame(rise=float(i >= 18))
        if 12 <= i < 18:
            p[7] = 0
        assert not bed.update(i/6, p)


def test_pose_features_ignore_camera_rotation_translation_and_zoom():
    p = frame()[:, :2]
    rot = np.array([[.8, -.6], [.6, .8]])
    shifted = (p @ rot) * 1.3 + [120, -80]
    np.testing.assert_allclose(posture(p), posture(shifted), atol=1e-6)
    assert not coupled_turn(p, shifted, True)


def test_bent_knee_alone_or_missing_joints_do_not_count_as_turn():
    a = frame()[:, :2]
    b = a.copy()
    b[5] += [80, 50]
    assert not coupled_turn(a, b, True)
    b[1, 1] += 26
    b[2, 1] -= 26
    b[3, 1] += 14
    b[4, 1] -= 14
    b[0, 1] += 8
    assert not coupled_turn(a, b, False)


def test_trigger_is_fixed_while_replay_follows_visible_motion():
    bed = BedTracker(["lift"])
    review = CareReview([dict(order=1, name="协助坐起")], {})
    for i in range(44):
        t = i/6
        hit = bed.update(t, frame(rise=min(1., max(0., (i-6)/14))))
        if hit:
            review.add_bed_candidate(t, *hit)
        bed.extend_candidate(review.events)
    event, = review.events
    assert event["start"] < event["trigger"] < event["end"] < 6
    end = event["end"]
    bed.update(8, frame(), cut=True)
    bed.extend_candidate(review.events)
    assert event["end"] == end


def test_single_motion_is_not_reported_twice_but_return_counts():
    bed = BedTracker(["roll"])
    hits = []
    for i in range(90):
        step = min(1., max(0., (i-6)/10))
        step += min(1., max(0., (i-31)/10))
        step -= min(2., max(0., (i-62)/7))
        if bed.update(i/6, frame(turn=step)):
            hits.append(i)
    assert len(hits) == 2 and hits[0] < 31 and hits[1] > 62

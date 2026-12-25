"""研究模型的装载、时序边界及候选处理。只使用合成轨迹与小型决策树。"""
import json

import numpy as np
import pytest

from backend.vision import care_model as model
from backend.vision.live_steps import LiveSteps
from backend.vision.trajectory_features import reach, torso
from tests.conftest import as_student


def forest(p=.99):
    return {"threshold": .6, "strict": .9, "trees": [[[-2, -2, -1, -1, p]]]}


@pytest.fixture
def configured(monkeypatch, tmp_path):
    path = tmp_path / "candidate.json"
    monkeypatch.setattr(model, "MODEL", path)
    monkeypatch.setattr(model, "cv2", object())
    monkeypatch.setenv("CARE_RESEARCH_MODEL", "1")
    model.load_models.cache_clear()
    data = {"schema": 1, "models": {"roll": forest(), "lift": forest(),
                                    "mouth": forest(.25), "mouth_short": forest(.75)}}
    path.write_text(json.dumps(data))
    yield path, data
    model.load_models.cache_clear()


def test_correct_short_model_and_catalog(configured, client):
    assert model.predict(model.load_models()["mouth"], []) == .75
    data = client.get("/api/studio/catalog", headers=as_student(client)).json()
    assert data["research_models"] == ["lift", "mouth", "roll"]
    lessons = {l["id"]: l for l in data["lessons"]}
    assert "roll" in [s["signal"] for s in lessons["turn"]["steps"]]
    assert {"lift", "mouth"} <= {s["signal"] for s in lessons["meal"]["steps"]}


def test_research_off(configured, monkeypatch):
    monkeypatch.delenv("CARE_RESEARCH_MODEL")
    assert model.load_models() == {}


@pytest.mark.parametrize("case", ["stale", "missing", "loop", "bad_index", "nan"])
def test_invalid_model_falls_back_to_rules(configured, case):
    path, data = configured
    if case == "missing":
        path.unlink()
    else:
        if case == "stale":
            del data["models"]["mouth_short"]
        else:
            tree = [[0, .1, 1, 2, .5], [-2, -2, -1, -1, .1], [-2, -2, -1, -1, .9]]
            if case == "loop":
                tree[0][2] = 0
            if case == "bad_index":
                tree[0][0] = 42
            if case == "nan":
                tree[0][1] = float("nan")
            data["models"]["lift"]["trees"] = [tree]
        path.write_text(json.dumps(data))
    assert model.load_models() == {}


def test_features_stable_under_translation_and_scale():
    x = np.random.default_rng(25).uniform(10, 90, (3, 13, 4, 2))
    y = x * 2.5 + [90, 130]
    for a, b, n in zip((*torso(x), reach(x[:, -3:])), (*torso(y), reach(y[:, -3:])), (42,112,28)):
        assert a.shape == (3, n)
        np.testing.assert_allclose(a, b, atol=1e-7)


def feed(track, i, width=30, nearby=True, hips=True, wrists=(15,), head=True):
    a = {15: (105 if nearby else 350, 105), 16: (350, 145)}
    b = {0: (60, 100), 11: (100, 100-width), 12: (100, 100+width),
         23: (200, 80), 24: (200, 120)}
    return track.update(i/6, a, b, hips, wrists, head)


def test_short_window_tracks_same_hand_and_drops_stale_score():
    track = model.Trajectories(["mouth"], {"mouth": forest(), "roll": forest()})
    for i, side in enumerate([15, 16, 15, 15, 15]):
        feed(track, i, wrists=(side,))
    assert track.windows == {"mouth": 1}
    assert "较强" in track.detail("mouth", 4/6, 15)
    assert "不足" in track.detail("mouth", 4/6, 16)
    feed(track, 5, head=False)
    assert "不足" in track.detail("mouth", 5/6, 15)
    feed(track, 6)
    feed(track, 7)
    feed(track, 12)
    assert track.windows["mouth"] == 1


@pytest.mark.parametrize("case", ["static", "distant", "missing", "weak", "turn"])
def test_roll_requires_continuity_motion_support_and_strong_signal(case):
    track = model.Trajectories(["roll"], {"roll": forest(.8 if case == "weak" else .99)})
    events = [feed(track, i, width=30 if case == "static" else 30-i,
                   nearby=case != "distant", hips=case != "missing" or i != 6)
              for i in range(15)]
    assert sum(bool(e) for e in events) == int(case == "turn")


def test_roll_never_completes_live_step(configured):
    live = LiveSteps([{"name": "模拟翻身", "action_id": "roll", "order": 1}], {})
    live.review.events.append({"kind": "roll", "orders": [1], "label": "待核"})
    live.collect([1.0, 2.0])
    assert not live.events
    assert live.waiting == {1: "待核"}

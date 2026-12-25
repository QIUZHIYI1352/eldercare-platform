"""从发布到重练、设备线索与复核，不接触生产数据库或摄像头。"""
from copy import deepcopy

import pytest

from backend import database as db
from backend import studio
from backend.routers import studio as api
from tests.conftest import as_student, as_teacher, as_admin

URL = "/api/studio"


def post(client, who, path, **data):
    res = client.post(URL + path, headers=who, json=data)
    assert res.status_code == 200, res.text
    return res.json()


def act(client, who, run, action, **data):
    return post(client, who, "/runs/" + run["id"], revision=run["revision"], action=action, **data)


def assignment(client):
    t, s = as_teacher(client), as_student(client)
    cid = client.post("/api/classes", json={"name": "示教"}, headers=t).json()["id"]
    client.post(f"/api/classes/{cid}/members", json={"usernames": ["nurse001"]}, headers=t)
    lesson = deepcopy(studio.CATALOG[6])
    lesson["steps"] = lesson["steps"][:2]
    lesson["steps"][0]["seconds"] = 5
    lesson["tolerance"] = 0
    lid = post(client, t, "/lessons", class_id=cid, lesson=lesson)["id"]
    return t, s, post(client, s, "/runs", lesson_id=lid)


def test_chain(client, monkeypatch):
    t, s, run = assignment(client)
    path = URL + "/runs/" + run["id"]
    other = as_student(client, "caregiver001")
    assert client.get(path, headers=other).status_code == 404
    assert client.get(path, headers=t).status_code == 200
    assert client.post(path, headers=s, json=dict(action="pass", revision=run["revision"], note="x")).status_code == 403
    monkeypatch.setattr(db, "now", lambda: run["since"] + 6)
    old = run
    run = client.get(path, headers=t).json()
    assert run["alerts"][0]["kind"] == "超时"
    monkeypatch.setattr(db, "now", lambda: old["since"] + 6)
    assert client.get(path, headers=s).json()["alerts"] == run["alerts"]
    assert client.post(path, headers=s, json=dict(action="step", code="S1", revision=old["revision"])).status_code == 409
    run = act(client, s, run, "step", code="S2")
    assert {a["kind"] for a in run["alerts"]} == {"漏项", "超时", "顺序"}
    run = act(client, t, run, "guide", note="补充依据")
    run = act(client, s, run, "step", code="S1", values=["", "x", "z"])
    assert run["count"] == 0
    for cycle in range(2):
        for step in run["lesson"]["steps"]:
            run = act(client, s, run, "step", code=step["code"], values=["模拟证据"] * len(step["nodes"]))
        assert run["status"] == "submitted" and not run["alerts"]
        if cycle == 0:
            run = act(client, t, run, "redo", code="S1", note="重新评估")
            assert run["count"] == 0
    run = act(client, t, run, "pass", note="已现场核对")
    assert run["status"] == "approved"
    assert len([h for h in run["history"] if h["kind"] == "自查"]) == 4
    raw = db.query_one("SELECT * FROM studio_runs")
    assert "模拟证据" not in raw["payload"] and "user_id" not in raw
    assert client.get(URL + "/runs", headers=as_admin(client)).json()["items"][0]["alias"] == run["alias"]


def test_expired_membership(client):
    t, s, run = assignment(client)
    uid = db.query_one("SELECT id FROM users WHERE username=?", ("nurse001",))["id"]
    db.execute("DELETE FROM class_members WHERE user_id=?", (uid,))
    assert client.get(URL + "/runs/" + run["id"], headers=t).status_code == 404
    assert client.get(URL + "/runs/" + run["id"], headers=s).status_code == 200
    assert not client.get(URL + "/runs", headers=t).json()["items"]


def test_sensors(client):
    t, s, run = assignment(client)
    path = "/runs/" + run["id"] + "/observations"
    sample = dict(event_id="x1", signal="motion", source="radar", confidence=.9,
                  simulated=False, observed_at=db.now())
    assert client.post(URL + path, headers=s, json=sample).status_code == 403
    assert not post(client, t, path, **sample)["duplicate"]
    assert post(client, t, path, **sample)["duplicate"]
    sample.update(simulated=True, event_id="y2", source="infrared")
    post(client, s, path, **sample)
    assert client.get(URL + "/runs/" + run["id"], headers=t).json()["count"] == 0


def test_vision_only_candidates(client, monkeypatch):
    def frames(*args):
        event = dict(kind="lift", orders=[2], label="双人", start=1, end=1.7)
        yield dict(recent=[event])
        yield dict(done=True, samples=10, events=[dict(event, end=2.1)])
    monkeypatch.setattr(api, "review_stream", frames)
    s = as_student(client)
    run = post(client, s, "/runs", lesson_id="meal")
    path = URL + "/runs/" + run["id"]
    res = client.post(path + "/vision?mode=camera", headers=s)
    assert res.status_code == 200
    run = client.get(path, headers=s).json()
    assert run["count"] == 0
    candidates = [h for h in run["history"] if "evidence" in h]
    assert len(candidates) == 1
    assert candidates[0]["codes"] == ["S2"]
    assert candidates[0]["evidence"]["end"] == 2.1
    assert any(h["kind"] == "顺序待核" and h["code"] == "S2" for h in run["history"])
    run = act(client, s, run, "end")
    assert sum(a["kind"] == "漏项" for a in run["alerts"]) == 5
    assert run["status"] == "ended"


@pytest.mark.parametrize("lesson", studio.CATALOG)
def test_practice(client, lesson):
    s = as_student(client)
    run = post(client, s, "/runs", lesson_id=lesson["id"])
    for step in lesson["steps"]:
        run = act(client, s, run, "step", code=step["code"], values=["已核对"] * len(step["nodes"]))
    assert run["status"] == "practice" and not run["alerts"]


def test_dependency_validation(client):
    bad = deepcopy(studio.CATALOG[0])
    bad["steps"][0]["requires"] = ["S2"]
    assert client.post(URL + "/lessons", headers=as_teacher(client),
                       json={"class_id": "a", "lesson": bad}).status_code == 400

def test_adjudication_and_missing_predecessor(client, monkeypatch):
    t, s, previous = assignment(client)
    lesson = deepcopy(studio.CATALOG[0])
    lid = post(client, t, "/lessons", class_id=previous["class_id"], lesson=lesson)["id"]
    run = post(client, s, "/runs", lesson_id=lid)
    path = URL + "/runs/" + run["id"]

    def frames(*args):
        yield dict(done=True, samples=10, events=[
            dict(kind="hands", orders=[3], label="手腕靠近", start=2, end=3)])

    monkeypatch.setattr(api, "review_stream", frames)
    assert client.post(path + "/vision?mode=camera", headers=s).status_code == 200
    run = client.get(path, headers=t).json()
    assert run["alerts"][0]["kind"] == "顺序待核"
    idx = next(i for i, h in enumerate(run["history"]) if "evidence" in h)
    for step in lesson["steps"]:
        run = act(client, s, run, "step", code=step["code"], values=["已核对"] * len(step["nodes"]))
    res = client.post(path, headers=t, json=dict(action="pass", revision=run["revision"], note="已核对"))
    assert res.status_code == 400
    run = act(client, t, run, "reject", event=idx, code="S3", note="无餐具")
    assert run["history"][idx]["judgment"]["result"] == "排除"
    assert act(client, t, run, "pass", note="已另行核对现场演示")["status"] == "approved"


def test_deployment_seed(shim, monkeypatch):
    from backend import seed
    monkeypatch.setenv("SEED_DEMO_USERS", "0")
    monkeypatch.delenv("ADMIN_INITIAL_PASSWORD", raising=False)
    with pytest.raises(RuntimeError):
        seed.seed()
    monkeypatch.setenv("ADMIN_INITIAL_PASSWORD", "nonproduction-test-password")
    seed.seed()
    assert db.query("SELECT username FROM users") == [{"username": "admin"}]

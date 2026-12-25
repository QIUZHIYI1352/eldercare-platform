"""Deterministic auxiliary-evidence and no-credit tests."""
import numpy as np
import pytest

from backend.vision import motion_segments, scene_models, review_rules
from backend.vision.fusion import Fusion
from tests.conftest import as_student


@pytest.fixture
def cascade(monkeypatch):
    monkeypatch.setenv("CARE_RESEARCH_MODEL","1")
    monkeypatch.setenv("CARE_FUSION","1")
    monkeypatch.setattr(scene_models,"capabilities",lambda:("bed","meal"))
    return Fusion(["mouth","roll","lift"],"dark")


class Graph:
    def run(self,names,data):
        assert data["skeleton"].shape==(1,4,48,4)
        logits=np.zeros((1,3,48))
        logits[0,1]=4
        return logits,logits,logits


def test_no_cross_scene_or_short_tracks(monkeypatch):
    monkeypatch.setattr(motion_segments,"load",lambda _:Graph())
    x=np.ones((4,2))
    rows=[(i/6,"a",x) for i in range(9)]
    rows.extend([(2+i/6,"a",x) for i in range(9)])
    rows.extend([(4+i/6,"b",x) for i in range(4)])
    assert not motion_segments.segments("bed",rows)
    span=motion_segments.segments("bed",[(i/6,"a",x) for i in range(64)])
    assert len(span)==1
    assert span[0]["kind"]=="roll" and span[0]["end"]==10.5


def test_only_overlapping_same_action_gets_support(cascade,monkeypatch):
    spans=[dict(kind="roll",start=0,end=2,track="a"),dict(kind="roll",start=8,end=9,track="b")]
    cascade.skeletons["bed"].append(1)
    monkeypatch.setattr(motion_segments,"segments",lambda *a:spans)
    events=[dict(kind=k,start=1,end=3,orders=[1],detail="候选") for k in ("lift","roll")]
    result=cascade.finish(events)
    assert result["raw_segments"]==2 and result["total_segments"]==1
    assert not events[0]["segments"]
    assert events[1]["segments"]==spans[:1]
    assert events[1]["teaching_review"]["requires_teacher"]


def test_object_in_scene_is_not_contact(cascade):
    e=dict(kind="mouth",start=2,end=2.5,orders=[1],wrist=16,detail="候选")
    cascade.frames=[(2.1,15,True,"0-1",[(44,True)]),(2.2,16,True,"0-2",[(45,True),(42,False)])]
    cascade.explain(e,[])
    assert "勺" not in e["objects"]
    assert not e["teaching_review"]["checks"]["手口附近有餐具"]
    cascade.frames.append((2.3,16,True,"0-2",[(44,True)]))
    cascade.explain(e,[])
    assert e["teaching_review"]["checks"]["手口附近有餐具"]


def test_ambiguity_is_not_an_id():
    person=np.full((33,3),.5)
    kp=np.full((17,3),50.)
    tracks=[("a",np.array([0,0,100,100]),kp)]
    assert scene_models.associate(person,tracks,(100,100))=="a"
    assert scene_models.associate(person,tracks+tracks,(100,100)) is None


def test_temporal_failure_does_not_create_or_remove_candidates(cascade,monkeypatch):
    cascade.skeletons["bed"].append(0)
    def bad(*args):
        raise ValueError()
    monkeypatch.setattr(motion_segments,"segments",bad)
    rows=[dict(kind="roll",start=1,end=2,orders=[1],detail="候选")]
    assert "bed" in cascade.finish(rows)["unavailable"]
    assert len(rows)==1
    assert rows[0]["teaching_review"]["requires_teacher"]


def test_rule_unknown_or_missing():
    assert review_rules.assess({"kind":"not-configured"},{}) is None
    row=dict(kind="mouth",start=0,end=.1)
    review_rules.assess(row,{})
    assert not any(row["teaching_review"]["checks"].values())


def test_fusion_history_is_review_only(client,monkeypatch):
    from backend.routers import studio
    def source(*args):
        e=dict(kind="roll",orders=[3],label="翻身",start=2,end=4,detail="辅助")
        yield dict(recent=[e])
        yield dict(done=True,events=[dict(e,teaching_review={"requires_teacher":True})],
                   samples=24,fusion=dict(total_segments=1,raw_segments=5))
    monkeypatch.setattr(studio,"review_stream",source)
    h=as_student(client)
    r=client.post("/api/studio/runs",headers=h,json={"lesson_id":"turn"}).json()
    url="/api/studio/runs/"+r["id"]
    assert client.post(url+"/vision?mode=camera",headers=h).status_code==200
    run=client.get(url,headers=h).json()
    assert not run["answers"]
    assert run["history"][-1]["fusion"]["total_segments"]==1
    assert [h["evidence"]["teaching_review"]["requires_teacher"]
            for h in run["history"] if "evidence" in h]==[True]

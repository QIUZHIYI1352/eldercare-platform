import numpy as np
import pytest

from backend.vision import bed_tracker
from backend.vision.care_review import CareReview


def frame(rise=0., turn=0., hand=True):
    pts=np.ones((10,3))
    hip=np.array([200.,240.])
    axis=np.array([100-50*rise,-20-70*rise])
    shoulder=hip+axis
    pts[0,:2]=hip+1.45*axis
    pts[1,:2]=shoulder+[0,15+30*turn]
    pts[2,:2]=shoulder-[0,15+30*turn]
    pts[3,:2]=hip+[0,10+14*turn]
    pts[4,:2]=hip-[0,10+14*turn]
    pts[7,:2]=(360,80)
    pts[8:,:2]=shoulder if hand else (550,120)
    return pts


def test_short_gap_never_counts_unseen_samples():
    track=bed_tracker.BedTracker(["lift"])
    for i in range(6):
        track.update(i/6,frame())
    track.update(1,np.zeros((10,3)))
    assert track.current is None
    track.update(7/6,frame())
    assert len(track.track)==7
    assert track.stats()==dict(paired=7,torso=7,nearby=7,recovered=1)
    track.update(2,frame())
    assert len(track.track)==1


@pytest.mark.parametrize("case",["static","cut","lost","no_hand","same_person","rise","turn","translation"])
def test_bed_events_require_two_roles_and_change(case):
    track=bed_tracker.BedTracker(["lift","roll"])
    events=[]
    for i in range(24):
        frac=max(0,min(1,(i-5)/8))
        if case in ("lost","cut"):
            frac=float(i>=10)
        pts=frame(0 if case in ("static","translation","turn") else frac,
                  frac if case=="turn" else 0,case!="no_hand")
        if case=="lost" and 8<=i<=13:
            pts[:,2]=0
        if case=="same_person":
            pts[7]=pts[0]
        if case=="translation":
            pts[:,:2]+=np.array([-20,-60])*frac
        e=track.update(i/6,pts,cut=case=="cut" and i==10)
        if e:
            events.append(e[0])
    assert events=={"rise":["lift"],"turn":["roll"]}.get(case,[])


def test_closing_distance_requires_persistent_tracks():
    track=bed_tracker.BedTracker(["lift"])
    x=frame()
    x[7,:2]=x[0,:2]+[0,-30]
    track.update(0,x)
    assert track.current is None
    for i in range(1,6):
        y=frame()
        y[7,:2]=y[0,:2]+[0,-55]
        track.update(i/6,y)
    track.update(1,x)
    assert track.current is not None
    track.update(7/6,x,cut=True)
    assert track.current is None


def test_research_optional_and_deduplicated(monkeypatch):
    monkeypatch.delenv("CARE_RESEARCH_MODEL",raising=False)
    bed_tracker.session.cache_clear()
    try:
        assert bed_tracker.session() is None
        review=CareReview([{"order":3,"name":"模拟翻身"}],{})
        review.add_bed_candidate(4,"roll",1,"abc")
        review.add_bed_candidate(5,"roll",2,"abc")
        review.add_bed_candidate(7,"lift",5,"xyz")
        assert len(review.events)==1
        assert review.events[0]["orders"]==[3]
    finally:
        bed_tracker.session.cache_clear()


def test_heatmap_channels_and_coordinates():
    class Model:
        def run(self, _, feeds):
            assert feeds["rgb"].shape==(1,3,192,256)
            maps=np.zeros((1,10,48,64))
            maps[:,:,19,31]=1
            return [maps]
    pytest.importorskip("cv2")
    pts=bed_tracker.points(Model(),np.zeros((480,640,3),np.uint8))
    np.testing.assert_allclose(pts,np.tile([315.,195.,1.],(10,1)))

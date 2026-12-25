"""Supplementary evidence per stream. No cross-run tracker state, no automatic credit."""
from collections import Counter
import logging

import numpy as np

from . import motion_segments, scene_models as scene
from .care_review import roles, visible
from .review_rules import assess, policy
from .meal_interactions import MealInteractions, match_steps

log=logging.getLogger(__name__)


class Fusion:
    def __init__(self, groups, uniform):
        self.groups=set(groups)
        self.uniform=uniform
        self.meal=bool(self.groups & {"mouth","hands","wash"})
        self.enabled=set(scene.capabilities()) if scene.enabled() else set()
        if not self.meal:
            self.enabled.difference_update(("meal","objects","hands"))
        if not self.groups & {"lift","roll"}:
            self.enabled.discard("bed")
        self.interactions=None
        if not self.groups & {"mouth","hands"}:
            self.enabled.difference_update(("zoom","region"))
        elif self.enabled & {"zoom","region"}:
            self.interactions=MealInteractions()
        self.disabled=[]
        self.people=None
        self.hand_model=None
        self.seen=Counter()
        self.objects=Counter()
        self.skeletons={"bed":[],"meal":[]}
        self.frames=[]
        self.last=None
        self.tags=None
        self.generation=0
        self.due=-1
        self.last_overlay=None
        self.clear_overlay()
        if "pose" in self.enabled:
            try:
                self.people=scene.People("bytetrack" in self.enabled)
            except Exception:
                self.fail("bytetrack")
                self.people=scene.People(False)

    def fail(self,key):
        log.warning("本次复核停用 %s",key,exc_info=True)
        self.enabled.discard(key)
        self.disabled.append(key)

    def clear_overlay(self):
        self.tracks=[]
        self.items=[]
        self.fingers=[]

    def close(self):
        if self.hand_model is not None:
            self.hand_model.close()
            self.hand_model=None

    def get_hands(self,t,frame,care):
        from .hand_engine import HandEngine
        if self.hand_model is None:
            self.hand_model=HandEngine()
            if not self.hand_model.available:
                raise RuntimeError("hands unavailable")
        return self.hand_model.detect_for_poses(frame,[care],round(1000*t))[0]

    def update(self,t,frame,poses,bed,cut):
        if not self.enabled:
            return
        h,w=frame.shape[:2]
        reset=cut or (self.last is not None and not 0<t-self.last<=.36)
        if reset:
            self.tags=None
            self.generation+=1
            self.due=-1
            self.last_overlay=None
            if self.interactions:
                self.interactions.reset()
            self.close()
            if self.people:
                self.people.reset()
        self.last=t
        # Dense 6 Hz trajectory inputs. More expensive scene models run at about 3 Hz.
        tick=t+.0001>=self.due
        if tick:
            self.clear_overlay()
            self.last_overlay=t
            self.due=max(t+.23,self.due+1/3)
        if tick and "pose" in self.enabled:
            try:
                self.tracks=self.people.update(scene.detect("pose",frame))
                self.seen["pose_runs"]+=1
                self.seen["two_tracks"]+=int(sum(k is not None for k,_,_ in self.tracks)>=2)
            except Exception:
                self.fail("pose")
                self.enabled.discard("bytetrack")
        if tick and "objects" in self.enabled:
            try:
                self.items=scene.detect("objects",frame)
                self.objects.update({scene.OBJECTS[k] for _,_,k,_ in self.items})
                self.seen["object_runs"]+=1
            except Exception:
                self.fail("objects")
        care,elder=roles(frame,poses,self.uniform)
        if "bed" in self.enabled:
            if bed.current is not None:
                x=bed.current[1:5,:2]
                self.skeletons["bed"].append((t,f"bed-{self.generation}-{bed.generation}",x))
            elif elder and visible(elder,23,24):
                x=np.array([elder[i][:2] for i in (11,12,23,24)])*[w,h]
                if np.linalg.norm(x[:2].mean(0)-x[2:].mean(0))>=35:
                    self.skeletons["bed"].append((t,f"mp-{self.generation}",x))
        if not care or not self.meal:
            return
        p=care[0]
        tag=scene.associate(p,self.tracks,frame.shape) if tick else None
        other=scene.associate(elder,self.tracks,frame.shape) if tick else None
        linked=tag and other and tag!=other
        if linked:
            if self.tags and self.tags!=(tag,other):
                self.generation+=1
                if self.interactions:
                    self.interactions.reset()
                self.close()
            self.tags=tag,other
            self.seen["linked_pairs"]+=1
        if self.interactions:
            try:
                self.interactions.observe(t,frame,care,elder,tick,self.enabled,self.fail)
            except Exception:
                self.fail("interaction")
                self.interactions=None
        wrist_ids=[i for i in (15,16) if visible(p,i)]
        if not wrist_ids:
            return
        if not tick and not elder:
            return
        hands={}
        if tick and "hands" in self.enabled:
            try:
                hands=self.get_hands(t,frame,care)
                self.seen["hand_runs"]+=1
            except Exception:
                self.fail("hands")
        face=None
        if elder and visible(elder,0):
            head,ls,rs=np.array([elder[i][:2] for i in (0,11,12)])*[w,h]
            if np.linalg.norm(ls-rs)>=30:
                face=head,ls,rs
        width=max(25,np.linalg.norm((np.array(p[11][:2])-p[12][:2])*[w,h]))
        for i in wrist_ids:
            wrist=np.array(p[i][:2])*[w,h]
            if face and "meal" in self.enabled:
                head,ls,rs=face
                name=f"{self.generation}-{i}"
                self.skeletons["meal"].append((t,name,np.stack([head,wrist,ls,rs])))
            if not tick:
                continue
            hand=hands.get("left" if i==15 else "right")
            fingertip=wrist
            found=False
            if hand:
                joints=np.array(hand)[:,:2]*[w,h]
                if np.linalg.norm(joints[0]-wrist)<.42*width:
                    found=True
                    self.fingers.append(joints)
                    fingertip=joints[8]
                    self.seen["hands"]+=1
            nearby=[]
            for box,score,k,_ in self.items:
                if min(np.linalg.norm(pt-np.clip(pt,box[:2],box[2:])) for pt in (wrist,fingertip)) > .20*width:
                    continue
                at_face=face is not None and np.linalg.norm(head-np.clip(head,box[:2],box[2:])) < .65*np.linalg.norm(ls-rs)
                nearby.append((k,bool(at_face)))
            self.frames.append((t,i,found,tag if linked else None,nearby))

    def explain(self,event,spans):
        a,b=event["start"],event["end"]
        rows=[row for row in self.frames if a-.18<=row[0]<=b+.18 and row[1]==event.get("wrist",row[1])]
        items={k for *_,near in rows for k,_ in near}
        related=[s for s in spans if s["kind"]==event["kind"] and s["start"]<=b and s["end"]>=a
                 and ("wrist" not in event or s["track"].endswith("-"+str(event["wrist"])))]
        facts=dict(hand=any(r[2] for r in rows),pair=any(r[3] for r in rows),
                   container=bool(items & {39,41,45}),
                   utensil=any(k in (42,44) and close for *_,near in rows for k,close in near),
                   trajectory=event["kind"] in ("lift","roll"),sequence=bool(related))
        if self.interactions:
            self.interactions.explain(event)
            detail=event.get("interaction")
            if detail:
                facts["utensil"]=detail["code"]=="feed"
                facts["container"]=facts["container"] or detail["code"]=="handoff"
                event["detail"]+=" · "+detail["title"]
                if detail["reasons"]:
                    event["detail"]+="（"+"，".join(detail["reasons"])+"）"
        text=assess(event,facts)
        if not text:
            return
        names=[scene.OBJECTS[k] for k in sorted(items)]
        event["objects"]=names
        event["segments"]=related[:3]
        if names:
            event["detail"]+=" · 手边物品 " + "、".join(names)
        if related:
            event["detail"]+=" · "+("ST-GCN" if event["kind"]=="lift" else "MS-TCN")+" 时间重叠"
        event["detail"]+=" · 试用规则 "+text

    def finish(self,events,steps=None):
        spans=[]
        for name,seq in self.skeletons.items():
            if seq and name in self.enabled:
                try:
                    spans.extend(s for s in motion_segments.segments(name,seq) if s["kind"] in self.groups)
                except Exception:
                    self.fail(name)
        spans.sort(key=lambda s:s["start"])
        for e in events:
            if e["orders"]:
                self.explain(e,spans)
        if self.interactions:
            self.interactions.group_reaches(events)
        if steps is not None:
            for event in events:
                match_steps(event,steps)
        supported={id(s) for event in events if event["orders"] for s in event.get("segments",[])}
        visible_spans=[s for s in spans if id(s) in supported]
        return dict(interactions=self.interactions.summary(events) if self.interactions else None,
                    modules=sorted(self.enabled),unavailable=self.disabled,counts=dict(self.seen),
                    objects=dict(self.objects),segments=visible_spans[:100],total_segments=len(visible_spans),
                    raw_segments=len(spans),
                    rule_version=policy()["version"])

    def draw(self,frame):
        import cv2
        if self.last_overlay is None or self.last-self.last_overlay>.22:
            return
        for tag,box,kp in self.tracks:
            a,b,c,d=np.rint(box).astype(int)
            cv2.rectangle(frame,(a,b),(c,d),(193,202,74),1)
            if tag:
                cv2.putText(frame,"ID "+tag,(a,max(b-3,15)),0,.55,(193,202,74),2)
        for box,p,k,_ in self.items:
            a,b,c,d=np.rint(box).astype(int)
            cv2.rectangle(frame,(a,b),(c,d),(205,98,234),2)
            cv2.putText(frame,{39:"bottle",41:"cup",42:"fork",43:"knife",44:"spoon",45:"bowl"}[k],
                        (a,max(b-2,14)),0,.55,(205,98,234),2)
        for fingers in self.fingers:
            for point in fingers:
                cv2.circle(frame,tuple(np.rint(point).astype(int)),2,(80,245,125),-1)

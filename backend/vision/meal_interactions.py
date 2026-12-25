"""Conservative hand–object evidence. Never generate step completion or feeding claims."""
from collections import Counter
from dataclasses import dataclass

import numpy as np

from . import scene_models as scene
from .care_review import visible


def crop(frame, center, radius):
    h,w=frame.shape[:2]
    x,y=np.rint(center).astype(int)
    r=max(24,int(radius))
    a,b=max(0,x-r),max(0,y-r)
    return frame[b:min(y+r,h),a:min(x+r,w)],np.array([a,b])


def region_scores(img):
    import cv2
    x=cv2.resize(img,(224,224))[:,:,::-1].astype(np.float32)/255
    x=(x-np.float32([.48145466,.4578275,.40821073]))/np.float32([.26862954,.26130258,.27577711])
    return scene.load("region").run(None,{"crop":x.transpose(2,0,1)[None]})[0][0]


def appearance(frame,mouth,size):
    """Light patch over lips, plus a thin bright edge pointing to the mouth.
    Neither feature identifies a particular object on its own.
    """
    import cv2
    x,y=mouth.astype(int)
    r=int(.46*size)
    if r<15 or x<r or y<r or x+r>frame.shape[1] or y+r>frame.shape[0]:
        return 0.,False
    roi=frame[y-r:y+r,x-r:x+r]
    patch=frame[y-int(.08*size):y+int(.15*size),x-int(.19*size):x+int(.19*size)]
    _,sat,light=cv2.split(cv2.cvtColor(patch,cv2.COLOR_BGR2HSV))
    fraction=float(((sat<42)&(light>160)).mean())
    gray=cv2.cvtColor(cv2.resize(roi,(128,128)),cv2.COLOR_BGR2GRAY)
    hp=cv2.morphologyEx(gray,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(13,13)))
    lines=cv2.HoughLinesP((hp>18).astype(np.uint8)*255,1,np.pi/90,9,minLineLength=12,maxLineGap=3)
    for line in ([] if lines is None else lines):
        a,b=line.reshape(2,2)-64
        length=np.linalg.norm(b-a)
        far,close=sorted((np.linalg.norm(a),np.linalg.norm(b)),reverse=True)
        if far-close>.72*length and close<25 and far>22 and abs(a[0]-b[0])>.62*length:
            return fraction,True
    return fraction,False


@dataclass
class Observation:
    t: float
    scene: int
    wrist: int
    gap: float
    shared: tuple=()
    light: float=0.
    wipe: bool=False
    thin: bool=False
    objects: tuple=()
    close: tuple=()
    reliable: bool=True


def persistent(rows, condition, gap=.38):
    """Count only multiple actual observations from one hand, never two boxes in one frame."""
    positive=[r for r in rows if condition(r)]
    return any(0<b.t-a.t<=gap and a.wrist==b.wrist and a.scene==b.scene
               for a,b in zip(positive,positive[1:]))


def classify(rows, kind, start, end):
    rows=[r for r in rows if r.reliable]
    current=[r for r in rows if start-.18<=r.t<=end+.18]
    if not current or len({(r.scene,r.wrist) for r in current})!=1:
        return None
    g,i=current[0].scene,current[0].wrist
    context=[r for r in rows if r.scene==g and r.wrist==i and start-1.6<=r.t<=end+1.6]
    names={k for r in current for k in r.objects}
    def seen(labels, at_lips=False):
        return any(persistent(current,lambda r:k in (r.close if at_lips else r.objects)) for k in labels)
    near=min(r.gap for r in current)
    approach=any(r.t<start and r.gap>max(.82,near+.33) for r in context)
    away=any(r.t>end and r.gap>max(.82,near+.33) for r in context)
    labels=[]
    if kind=="mouth":
        if approach and away:
            labels.append("同侧手靠近后撤回")
        wipe=(persistent(current,lambda r:r.light>.20 and r.wipe)
              and any(r.t<start and r.light<.12 for r in context)
              and any(r.t>end and r.light<.12 for r in context))
        food=seen((42,44),True)
        drink=seen((39,41),True)
        if sum((wipe,food,drink))>1:
            code,title="ambiguous","物品线索冲突"
        elif wipe and approach and away:
            code,title="wipe","疑似擦嘴"
            labels.append("口部出现后消失的浅色遮挡，局部画面与擦拭相似")
        elif drink and approach and away:
            code,title="drink","疑似递饮"
            labels.append("杯或瓶连续靠近手与口部，内容物未知")
        elif food and approach and away:
            code,title="feed","疑似餐具喂食"
            labels.append("勺或叉连续靠近手与口部")
        elif seen((45,),True):
            code,title="bowl","碗靠近口部"
            labels.append("无法区分饮用、进食或接取")
        else:
            code,title="unknown","手口接近，用途未明"
    else:
        shared=any(persistent(current,lambda r:k in r.shared) for k in (39,41,42,44,45))
        code,title=("handoff","疑似餐具或容器交接") if shared else ("unknown","双方手靠近")
        if shared:
            labels.append("同类物品连续靠近双方手部，未确认松手或接稳")
    return dict(code=code,title=title,objects=[scene.OBJECTS[k] for k in sorted(names)],
                reasons=labels,approach=approach,withdrawal=away,requires_teacher=True)



# Match only named, compatible steps. A general hand movement may be
# reviewed even if this course has no step for the observed operation.
STEP_WORDS = {
    "wipe": ("擦嘴", "擦拭口", "擦口", "擦拭嘴"),
    "drink": ("喂水", "递水", "递饮", "饮水", "喝水"),
    "feed": ("喂食", "喂饭", "协助进食"),
    "handoff": ("交接", "递碗", "递餐具", "递杯", "递勺"),
}


def match_steps(event, steps):
    if event["kind"] not in ("mouth", "hands") or not event["orders"]:
        return
    code = event.get("interaction", {}).get("code")
    words = STEP_WORDS.get(code, ())
    event["orders"] = [s["order"] for s in steps if s["order"] in event["orders"]
                       and any(word in s["name"] for word in words)]
    if not event["orders"]:
        event["review_only"] = True


def preview_event(event, steps, interactions, now):
    if event["kind"] not in ("mouth", "hands") or not event["orders"]:
        return event
    # The underlying hold is still mutable. Never commit a provisional
    # match to the history or trigger a sequence alert before withdrawal.
    preview = event.copy()
    if interactions and now > event["end"] + 1.61:
        interactions.explain(preview)
    match_steps(preview, steps)
    return preview


class MealInteractions:
    def __init__(self):
        self.rows=[]
        self.counts=Counter()
        self.items=Counter()
        self.scene=0
        self.last=None
        self.anchor=None

    def reset(self):
        self.scene+=1
        self.last=self.anchor=None

    def observe(self,t,frame,care,elder,tick,enabled,fail):
        if not care or not elder or not visible(elder,9,10,11,12):
            return
        h,w=frame.shape[:2]
        p=care[0]
        mouth,ls,rs=np.array([np.mean([elder[9][:2],elder[10][:2]],0),elder[11][:2],elder[12][:2]])*[w,h]
        size=np.linalg.norm(ls-rs)
        if not 40<=size<=.65*w:
            return
        if self.last is not None and (not 0<t-self.last<=.36 or np.linalg.norm(mouth-self.anchor)>.58*size):
            self.reset()
        self.last,self.anchor=t,mouth
        light,thin=appearance(frame,mouth,size)
        wrists=[np.asarray(elder[i][:2])*[w,h] for i in (15,16) if visible(elder,i)]
        choices=[]
        for i in (15,16):
            hand=np.asarray(p[i][:2])*[w,h]
            gap=float(np.linalg.norm(hand-mouth)/size)
            if not visible(p,i):
                # Uncertain wrists may support a separate replay hint only.
                if thin and gap<1.2 and p[i][2]>.08:
                    self.rows.append(Observation(t,self.scene,i,gap,thin=True,reliable=False))
                continue
            other=min((np.linalg.norm(hand-v)/size for v in wrists),default=10.)
            row=Observation(t,self.scene,i,gap,light=light,thin=thin)
            self.rows.append(row)
            if gap<.82 or (tick and min(gap,other)<1.6):
                choices.append((min(gap,other),i,row,hand))
        if not choices:
            return
        # One crop per frame; prioritize the mouth when the hands are near both targets.
        _,i,row,hand=min(choices,key=lambda c:(c[2].gap>=.82,c[0]))
        if row.gap<.8 and "region" in enabled:
            roi,_=crop(frame,.55*mouth+.45*hand,.72*size)
            try:
                scores=region_scores(roi)
                self.counts["region"]+=1
                row.wipe=bool(scores[3]>max(scores[1],scores[2],scores[4]) and scores[3]>=max(scores)-1.8)
            except Exception:
                fail("region")
        if "zoom" not in enabled:
            return
        roi,offset=crop(frame,hand,1.22*size)
        found=set()
        shared=set()
        close=set()
        try:
            detections=scene.detect("zoom",roi)
            self.counts["zoom"]+=1
        except Exception:
            fail("zoom")
            return
        points=[hand]
        if visible(p,i+4):
            points.append(np.asarray(p[i+4][:2])*[w,h])
        for box,score,k,_ in detections:
            if score<.38 or k==43:
                continue
            box=box+np.tile(offset,2)
            def distance(x):
                return np.linalg.norm(x-np.clip(x,box[:2],box[2:]))/size
            if min(distance(x) for x in points)>.25:
                continue
            found.add(k)
            if distance(mouth)<.24:
                close.add(k)
            if k in (39,41,42,44,45) and any(distance(v)<.26 for v in wrists):
                shared.add(k)
        row.shared=tuple(sorted(shared))
        row.objects,row.close=tuple(sorted(found)),tuple(sorted(close))
        self.items.update(scene.OBJECTS[k] for k in found)

    def explain(self,event):
        if event["kind"] not in ("mouth","hands"):
            return
        options=[]
        for i in (15,16):
            if i!=event.get("wrist",i):
                continue
            result=classify([r for r in self.rows if r.wrist==i],event["kind"],event["start"],event["end"])
            if result:
                options.append(result)
        if options:
            event["interaction"]=max(options,key=lambda r:(r["code"]!="unknown",len(r["objects"])))

    def group_reaches(self,events):
        # Two approaches separated by real withdrawal may represent one operation.
        # Do not treat ambiguous sequential gestures as confirmed spoon use.
        mouths=sorted((e for e in events if e["kind"]=="mouth" and e.get("interaction")),
                      key=lambda e:e["start"])
        for a,b in zip(mouths,mouths[1:]):
            side=a.get("wrist")
            if side is None or side!=b.get("wrist") or not 0<b["start"]-a["end"]<=2:
                continue
            if any(e["interaction"]["code"]!="unknown" for e in (a,b)):
                continue
            rows=[r for r in self.rows if r.reliable and r.wrist==side and a["start"]-.05<=r.t<=b["end"]+.05]
            if not rows or len({r.scene for r in rows})!=1:
                continue
            if not any(a["end"]<r.t<b["start"] and r.gap>.75 for r in rows):
                continue
            for e in (a,b):
                e["interaction"].update(code="repeat",title="反复靠近口部，核对喂食")
                e["detail"]+=" · 同侧手反复靠近口部，餐具未确认，不按次数计分"

    def summary(self,events):
        # Mouth-adjacent edge runs may be utensils, swabs or unrelated edges.
        # They never enter the course events or create a dependency alert.
        hints=[]
        for i in (15,16):
            seq=[]
            for r in self.rows:
                if r.wrist!=i or not r.thin or r.gap>1.2:
                    continue
                if seq and (r.t-seq[-1].t>.26 or r.scene!=seq[-1].scene):
                    seq=[]
                seq.append(r)
                if len(seq)==3:
                    hints.append([seq[0].t,r.t])
                elif len(seq)>3:
                    hints[-1][1]=r.t
        clips=[]
        for a,b in sorted(hints):
            if any(e["kind"]=="mouth" and a<=e["end"]+.3 and b>=e["start"]-.3 for e in events):
                continue
            if clips and a<=clips[-1]["end"]+.3:
                clips[-1]["end"]=round(max(clips[-1]["end"],b),2)
            else:
                clips.append(dict(start=round(a,2),end=round(b,2),label="口部附近细长物线索",
                                  detail="检测到连续细长亮边。请核实物品与操作目的，此处不计步骤。"))
        observations = [
            dict(start=e["start"], end=e["end"], label=e.get("interaction", {}).get("title", e["label"]),
                 objects=e.get("interaction", {}).get("objects", []))
            for e in events if e.get("review_only")
        ]
        return dict(counts=dict(self.counts),objects=dict(self.items),replay=clips[:30],
                    observations=observations[:100])

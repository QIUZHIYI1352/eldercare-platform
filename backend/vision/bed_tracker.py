"""Independent research track for a recumbent manikin and a bedside caregiver.

Do not substitute any of these points for MediaPipe observations in the grading path.
"""
from collections import deque
from functools import lru_cache
import logging
import os
from pathlib import Path

import numpy as np

WEIGHTS = Path(__file__).resolve().parents[2] / "data" / "care_research" / "bed.onnx"
log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def session():
    if os.environ.get("CARE_RESEARCH_MODEL") != "1" or not WEIGHTS.is_file():
        return None
    try:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 3
        opts.inter_op_num_threads = 1
        engine = ort.InferenceSession(str(WEIGHTS), opts, providers=["CPUExecutionProvider"])
        if (engine.get_inputs()[0].name != "rgb" or engine.get_inputs()[0].shape != [1,3,192,256]
                or engine.get_outputs()[0].shape != [1,10,48,64]):
            raise ValueError("unexpected bed pose model")
        return engine
    except Exception:
        log.warning("床旁定位模型未能载入，保留原双人复核", exc_info=True)
        return None


def points(engine, frame):
    import cv2
    image = cv2.resize(frame, (256,192), interpolation=cv2.INTER_AREA)
    x = (image[:,:,::-1].astype(np.float32)/255 - np.float32([.485,.456,.406]))/.225
    maps = engine.run(None, {"rgb": np.ascontiguousarray(x.transpose(2,0,1)[None])})[0][0]
    # Peak-local soft argmax, avoiding averaging the two people across an occlusion.
    iy, ix = np.unravel_index(maps.reshape(10,-1).argmax(1), (48,64))
    dy, dx = np.mgrid[-2:3,-2:3]
    yy = np.clip(iy[:,None]+dy.ravel(),0,47)
    xx = np.clip(ix[:,None]+dx.ravel(),0,63)
    prob = maps[np.arange(10)[:,None],yy,xx]
    weights = prob**2
    weights /= weights.sum(1,keepdims=True).clip(min=1e-9)
    h,w = frame.shape[:2]
    return np.stack([((xx*weights).sum(1)+.5)*w/64,
                     ((yy*weights).sum(1)+.5)*h/48, prob.max(1)],axis=1)

def length(vector):
    return float(np.linalg.norm(vector))


def centers(x):
    return x[1:3].mean(0), x[3:5].mean(0)



def posture(p):
    """Shoulder, pelvic and knee axes in torso coordinates; invariant to image roll."""
    shoulder, hip = centers(p)
    axis = shoulder - hip
    size = length(axis)
    if size < 1:
        return None
    basis = np.array([axis, [axis[1], -axis[0]]]) / size**2
    return (p[[1, 3, 5, 0]] - np.vstack([p[[2, 4, 6]], shoulder])) @ basis.T


def coupled_turn(a, b, knees):
    """For foreshortened turns require agreement beyond the noisy shoulder pair."""
    if not knees:
        return
    before, after = posture(a), posture(b)
    if before is None or after is None:
        return
    shoulder, hip, knee, head = after - before
    ds, dh, dk, dn = map(length, (shoulder, hip, knee, head))
    flexed = max(length(before[2]), length(after[2])) > .68
    strong = ds > .18 and dh > .10
    if not strong and not flexed:
        return
    if (ds < .10 or dh < .015 or dk < .17 or dn < .045
            or (not strong and abs(knee[1]) < .45*dk)
            or np.dot(shoulder, hip) < .55 * ds * dh
            or (not strong and np.dot(shoulder, head) < .30 * ds * dn)
            or (dh < .035 and dn < .06)):
        return
    return f"床旁模型 · 肩髋转动，头部及双膝随动，肩线与膝线变化 {ds:.2f}、{dk:.2f} 倍躯干长"


def observed_motion(rows, kind):
    """Across an extended partial occlusion require movement in a visible run."""
    splits = [i for i in range(1, len(rows)) if rows[i][0] - rows[i - 1][0] > .72]
    if not splits:
        return True
    for lo, hi in zip([0] + splits, splits + [len(rows)]):
        if hi - lo < 4:
            continue
        start = np.mean([r[1] for r in rows[lo:lo+2]], axis=0)
        end = np.mean([r[1] for r in rows[hi-2:hi]], axis=0)
        if kind == "lift":
            if elevation(end) - elevation(start) > .08:
                return True
        else:
            a, b = posture(start), posture(end)
            if a is not None and b is not None and length(b[:2] - a[:2]) > .10:
                return True
    return False


def elevation(p):
    x, y = p[0] - centers(p)[1]
    return np.arctan2(-y, abs(x))


def onset(rows, kind, begin):
    """Trim stationary lead-in; keep a preceding bend of the knees if observed."""
    if kind == "lift":
        block = [r for r in rows if r[0] >= begin]
        initial = np.median([elevation(r[1]) for r in block[:3]])
        for i in range(3, len(block)-1):
            if min(elevation(r[1]) for r in block[i:i+2]) > initial + .08:
                return max(begin, block[i][0] - 1.0)
        return begin
    compare_start = begin
    # Trim an overlong comparison window to the first sustained torso change.
    block = [r for r in rows if r[0] >= begin]
    if len(block) >= 7:
        shape = np.array([posture(r[1])[:2] for r in block])
        change = np.linalg.norm(shape - np.median(shape[:3],axis=0),axis=(1,2))
        for i in range(3, len(block)-2):
            if np.median(change[i:i+3]) > .105:
                begin = max(begin, block[i][0] - .8)
                break
    # Only real, confident measurements of both knees count as preparation.
    valid = [r for r in rows if r[0] <= compare_start + .5 and r[3]]
    if len(valid) < 10 or valid[-1][0] < compare_start - .5:
        return begin
    knees = np.array([posture(r[1])[2] for r in valid])
    rest = np.median(knees[:4], axis=0)
    delta = np.linalg.norm(knees - rest, axis=1)
    if np.median(delta[-3:]) < .32:
        return begin
    quiet = np.flatnonzero(delta < .16)
    if not quiet.size:
        return begin
    j = quiet[-1]
    if length(rest) > .65 or j + 3 >= len(valid) or np.max(np.diff([r[0] for r in valid[j:]])) > .72:
        return begin
    return min(begin, valid[j][0])


class BedTracker:
    """Track independent roles, never promote missing joints to measured evidence."""

    def __init__(self, kinds):
        self.kinds = set(kinds) & {"lift","roll"}
        self.track = deque(maxlen=120)
        self.last_anchor = self.end = -100.
        self.active = self.direction = None
        self.last_hands = (False, False)
        self.partial = self.resumed = 0
        self.partial_now = False
        self.generation = 0
        self.last_event = -100.
        self.body = self.paired = self.bridged = self.contact = 0
        self.current = None
        self.pending = None

    def reset(self):
        self.track.clear()
        self.active = self.direction = None
        self.generation += 1
        self.last_anchor = self.last_event = self.end = -100.
        self.pending = None
        self.current = None

    def stats(self):
        stats = dict(torso=self.body, paired=self.paired, nearby=self.contact, recovered=self.bridged)
        if self.partial:
            stats.update(partial=self.partial, resumed=self.resumed)
        return stats

    def _partial(self, t, pts):
        # Preserve an established identity with a visible head–hip axis and
        # one shoulder, or a visible torso and a nearby, continuous caregiver hand.
        # These frames never count as a pair, a contact, or a movement.
        if len(self.track) < 4:
            return False
        last, prev, *_ = self.track[-1]
        if t - last > 1.4 or t - self.last_anchor > .38:
            return False
        p, c = pts[:, :2], pts[:, 2]
        shoulder, hip = centers(prev)
        size = length(shoulder - hip)
        if (min(c[0], c[3], c[4]) < .4 or max(c[1], c[2]) < .4
                or length(p[3:5].mean(0) - hip) > .32*size
                or length(p[0] - prev[0]) > .85*size):
            return False
        if c[7] >= .38:
            return (.25*size < length(p[0]-p[7]) and length(p[7]-prev[7]) < .65*size)
        return any(c[i] >= .4 and self.last_hands[i-8] and length(p[i]-prev[i]) < .55*size
                   for i in (8, 9))

    def _extend(self, t, seq):
        """Maintain a separate trigger time and extend the clip until motion settles."""
        if not self.active or len(seq) < 5:
            return
        kind, mark, direction = self.active
        if t - self.last_event > 7 or t - self.last_motion > 1.1:
            self.active = None
            return
        last = np.median([r[1] for r in list(seq)[-3:]], 0)
        if kind == "lift":
            moved = elevation(last) - elevation(mark) > .055
        else:
            change = posture(last) - posture(mark)
            moved = (np.dot(change[0], direction) > .05 or
                     np.dot(change[1], direction) > .05 or
                     (seq[-1][3] and length(change[2]) > .18))
        if moved:
            self.last_motion = t
            self.active = kind, last, direction
        if t - self.last_motion <= .55:
            self.end = t

    def extend_candidate(self, events):
        if not self.active:
            return
        for e in reversed(events):
            if e.get("source") == "bed" and e.get("trigger") == round(self.last_event, 2):
                e["end"] = max(e["end"], round(self.end, 2))
                return

    def update(self, t, pts, cut=False):
        self.current = None
        self.partial_now = False
        seq = self.track
        if cut or (seq and (not 0 < t-seq[-1][0] <= 1.4
                            or t - self.last_anchor > .72 or t <= self.last_anchor)):
            self.reset()
        p = pts[:,:2]
        conf = pts[:,2]
        if not np.isfinite(pts).all():
            self.pending = None
            return
        if conf[:5].mean() < .51 or min(conf[:5]) < .22:
            if self._partial(t, pts):
                self.last_anchor = t
                self.partial += 1
                self.partial_now = True
            self.pending = None
            return
        shoulder, hip = centers(p)
        size = length(shoulder-hip)
        if (size < 35 or not .17*size < length(p[0]-shoulder) < 1.05*size
                or length(p[0]-hip) < 1.05*size
                or length(p[1]-p[2]) > 1.6*size or length(p[3]-p[4]) > 1.05*size):
            self.pending = None
            return
        self.body += 1
        # The caregiver's face approaches the patient's while leaning in. Only allow
        # a smaller separation on two established, spatially consistent head tracks.
        locked = False
        if len(seq) >= 4 and t-seq[-1][0] <= .55:
            # A single bad peak should not evict both roles. Compare the joint
            # assignment with two previous real observations as well.
            locked = any(max(length(p[i]-seq[j][1][i]) for i in (0,7)) < .35*size
                         for j in (-1, -2, -3) if t-seq[j][0] <= .72)
        separation = .20 if locked else .45
        if (conf[7] < .38 or not separation*size < length(p[7]-p[0]) < 3.8*size
                or length(p[7]-shoulder) < .38*size):
            if self._partial(t, pts):
                self.last_anchor = t
                self.partial += 1
                self.partial_now = True
            self.pending = None
            return
        if seq:
            last, old, *_ = seq[-1]
            a, b = centers(old)
            # Reject a one-frame role swap instead of using it as a fresh anchor.
            if (length(p[7]-old[0]) + length(p[0]-old[7]) < .42*size
                    and length(p[0]-old[0]) > .55*size):
                self.pending = None
                return
            if (not .6 < length(a-b)/size < 1.65 or length(b-hip) > .45*size
                    or length(a-shoulder) > .65*size or length(p[7]-old[7]) > 1.05*size):
                self.reset()
            elif t-last > .28:
                self.bridged += 1
                self.resumed += int(t - last > .72)
        self.paired += 1
        # Suppress isolated detections when showing an overlay in another setting.
        self.current = pts if len(seq) >= 3 else None
        targets = np.vstack([p[1:5], (shoulder+hip)*.5])
        near = any(conf[i] >= .27 and np.linalg.norm(targets-p[i],axis=1).min() < .78*size
                   and length(p[i]-p[7]) < 2.4*size for i in (8,9))
        self.contact += int(near)
        self.last_anchor = t
        self.last_hands = tuple(conf[8:10] >= .35)
        seq.append((t,p.copy(),near,min(conf[5:7]) >= .4))
        while seq and t-seq[0][0]>18:
            seq.popleft()
        self._extend(t, seq)
        if len(seq) < 8 or t-self.last_event < 3:
            return
        rows = list(seq)
        if sum(r[2] for r in rows[-15:]) < 3 or t-rows[-3][0]>.55:
            self.pending = None
            return
        end = np.median([r[1] for r in rows[-3:]],0)
        # Test a range of durations. Compare groups of real measurements, never interpolations.
        for span in (1.5,2.5,4.5,7.):
            window = [r for r in rows if r[0]>=t-span-.08]
            if len(window)<8 or t-window[0][0] < .75*span:
                continue
            start = np.median([r[1] for r in window[:3]],0)
            if window[2][0] - window[0][0] > .55 or (self.last_event > 0 and window[0][0] < self.last_event):
                continue
            if len(window) < span * 3:
                continue
            knees = all(r[3] for r in window[:3] + rows[-3:])
            match = self._change(start, end, knees)
            if not match:
                continue
            kind, detail = match
            if not observed_motion(window, kind):
                continue
            direction = posture(end)[0] - posture(start)[0]
            direction /= max(length(direction), 1e-6)
            if (kind == "roll" and self.direction is not None and t-self.last_event < 12
                    and np.dot(direction, self.direction) > -.25):
                continue
            if (self.pending and self.pending[0]==kind and t-self.pending[1]<=.36
                    and (kind == "lift" or np.dot(direction, self.pending[3]) > .5)):
                self.last_event = t
                recent = [r for r in rows if r[0] > self.end + 1.]
                begin = onset(recent if kind == "roll" else rows,kind,self.pending[2])
                self.last_motion = self.end = t
                self.active = kind, end, direction
                self.direction = direction if kind == "roll" else None
                self.pending = None
                # Keep a few measured points to stabilize the overlay across the trigger.
                while len(seq) > 4:
                    seq.popleft()
                return kind, begin, detail + "，护理员手部靠近。请核对实际扶持与起止体位"
            self.pending = (kind,t,window[0][0],direction)
            return
        self.pending = None

    def _change(self, a, b, knees=False):
        s0,h0 = centers(a)
        s1,h1 = centers(b)
        u,v = s0-h0,s1-h1
        size = length(u)
        if (not .6 < length(v)/size < 1.6 or length(h1-h0) > .65*size
                or abs(u[0]) < .48*size):
            return
        rise = (u[1]-v[1])/size
        head = ((a[0]-h0)[1]-(b[0]-h1)[1])/size
        # A caregiver behind the patient can occlude the far shoulder. In this case
        # require rotation of the head-to-pelvis axis, not just a raised chin.
        axis0, axis1 = a[0]-h0, b[0]-h1
        head_arc = (min(length(axis0),length(axis1)) > .8*size and head > .38 and rise > .16 and abs(axis0[0])-abs(axis1[0]) > .28*size
                    and -axis1[1]/length(axis1) > .72
                    and -axis1[1]/length(axis1) + axis0[1]/length(axis0) > .21)
        if ("lift" in self.kinds and ((rise > .38 and head > .48) or head_arc)
                and -v[1] > .63*length(v) and -u[1] < .60*size
                and abs(v[0]) < abs(u[0])-.12*size):
            return "lift", f"床旁模型 · 肩、头相对髋分别上移 {rise:.2f}、{head:.2f} 倍躯干长"
        if "roll" not in self.kinds or abs(v[0]) < .50*length(v) or abs(rise) > .36:
            return
        du = (b[1]-b[2])-(a[1]-a[2])
        dv = (b[3]-b[4])-(a[3]-a[4])
        ds, dh = length(du)/size, length(dv)/size
        if ds>.34 and dh>.14 and np.dot(du,dv) > .48*length(du)*length(dv):
            return "roll", f"床旁模型 · 两肩、两髋的相对位置协同变化 {ds:.2f}、{dh:.2f} 倍躯干长"
        if abs(rise) < .18 and abs(v[0]/length(v) - u[0]/size) < .12:
            detail = coupled_turn(a, b, knees)
            if detail:
                return "roll", detail


def draw_bed(frame, pts):
    if pts is None:
        return
    import cv2
    xy = np.rint(pts[:,:2]).astype(int)
    for i,j in [(0,1),(0,2),(1,2),(1,3),(2,4),(3,4),(3,5),(4,6)]:
        if min(pts[i,2],pts[j,2])>.35:
            cv2.line(frame,tuple(xy[i]),tuple(xy[j]),(30,196,255),3,cv2.LINE_AA)
    for i,pt in enumerate(xy):
        if pts[i,2]>.35:
            cv2.circle(frame,tuple(pt),5,(50,222,255) if i<7 else (255,200,60),-1)

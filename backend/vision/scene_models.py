"""Local ONNX models, COCO remapping and per-stream ByteTrack state."""
from functools import lru_cache
import logging
import os

import numpy as np

from .bed_tracker import WEIGHTS

log = logging.getLogger(__name__)
# Names in COCO, not a claim of a specific clinical product.
OBJECTS = {39:"瓶",41:"杯",42:"叉",43:"刀",44:"勺",45:"碗"}
FILES = {"zoom":("yolo11s",[1,3,448,448],[1,84,4116]),
         "region":("meal_region",[1,3,224,224],[1,7]),
         "pose":("yolo11n-pose", [1,3,448,448], [1,56,4116]),
         "objects":("yolo11n",[1,3,640,640],[1,84,8400]),
         "bed":("stgcn_bed",[1,4,48,4],[1,3,48]),
         "meal":("stgcn_meal",[1,4,48,4],[1,2,48])}


@lru_cache(maxsize=len(FILES))
def load(kind):
    import onnxruntime as ort
    name, shape, output = FILES[kind]
    file = WEIGHTS.with_name(name+".onnx")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    net = ort.InferenceSession(str(file), opts, providers=["CPUExecutionProvider"])
    if net.get_inputs()[0].shape != shape or net.get_outputs()[0].shape != output:
        raise ValueError("unexpected model shape")
    if kind in ("meal","bed") and [o.name for o in net.get_outputs()] != ["graph","coarse","segment"]:
        raise ValueError("unexpected temporal outputs")
    return net


def enabled():
    return os.getenv("CARE_RESEARCH_MODEL")=="1" and os.getenv("CARE_FUSION","1")=="1"


@lru_cache(maxsize=1)
def capabilities():
    ready = []
    for kind in FILES:
        try:
            load(kind)
            ready.append(kind)
        except Exception:
            log.warning("%s 辅助模型不可用",kind,exc_info=True)
    if "pose" in ready:
        try:
            import supervision as sv
            if hasattr(sv, "ByteTrack"):
                ready.append("bytetrack")
        except Exception:
            log.warning("ByteTrack 未安装，保留检测")
    from .hand_engine import _HAND_MODEL_PATH, _HAS_MP
    if _HAS_MP and os.path.isfile(_HAND_MODEL_PATH):
        ready.append("hands")
    return tuple(ready)


def detect(kind, frame):
    import cv2
    net = load(kind)
    side = FILES[kind][1][2]
    h,w = frame.shape[:2]
    scale = side/max(w,h)
    nw,nh = max(1, round(scale*w)),max(1, round(scale*h))
    x,y = (side-nw)//2,(side-nh)//2
    buf = np.full((side,side,3),114,np.uint8)
    buf[y:y+nh,x:x+nw] = cv2.resize(frame,(nw,nh))
    data = cv2.dnn.blobFromImage(buf,scalefactor=1/255,swapRB=True)
    pred = net.run(None,{net.get_inputs()[0].name:data})[0][0].T
    if kind=="pose":
        cls, scores = np.zeros(len(pred),dtype=int),pred[:,4]
        keep = scores>.10
    else:
        cls = pred[:,4:].argmax(1)
        scores = pred[np.arange(len(pred)),4+cls]
        keep = (scores>.28) & np.isin(cls,list(OBJECTS))
    pred, scores, cls = pred[keep],scores[keep],cls[keep]
    boxes = pred[:,:4].copy()
    boxes[:,:2] -= boxes[:,2:]*.5
    boxes[:,:2] -= [x,y]
    boxes /= scale
    selected = cv2.dnn.NMSBoxes(boxes.tolist(),scores.tolist(),.1,.50)
    result = []
    for i in np.asarray(selected,dtype=int).reshape(-1)[:12]:
        a,b,bw,bh = boxes[i]
        box = np.clip([a,b,a+bw,b+bh],0,[w,h,w,h])
        if min(box[2:]-box[:2]) < 4 or not np.isfinite(box).all():
            continue
        kp = None
        if kind=="pose":
            kp = pred[i,5:].reshape(17,3).copy()
            kp[:,:2] = (kp[:,:2]-[x,y])/scale
        result.append((box,float(scores[i]),int(cls[i]),kp))
    return result


class People:
    def __init__(self, use_tracker):
        self.tracker = None
        if use_tracker:
            import supervision as sv
            self.tracker = sv.ByteTrack(track_activation_threshold=.32,frame_rate=3,
                                        lost_track_buffer=20,minimum_consecutive_frames=2)
        self.scene = 0

    def reset(self):
        if self.tracker is not None:
            self.tracker.reset()
        self.scene += 1

    def update(self, rows):
        if self.tracker is None:
            return [(None,box,kp) for box,p,_,kp in rows if p>.4]
        import supervision as sv
        detections = sv.Detections(xyxy=np.array([r[0] for r in rows],np.float32).reshape(-1,4),
                                   confidence=np.array([r[1] for r in rows],np.float32),
                                   class_id=np.zeros(len(rows),int),
                                   data={"index":np.arange(len(rows))})
        tracked = self.tracker.update_with_detections(detections)
        return [(f"{self.scene}-{int(t)}", rows[i][0],rows[i][3])
                for i,t in zip(tracked.data.get("index",[]),tracked.tracker_id if len(tracked) else [])]


def associate(person, tracks, shape):
    """Only bind when shoulders agree in both engines and no competitor is close."""
    if person is None:
        return None
    h,w=shape[:2]
    target=np.array([person[11][:2],person[12][:2]]).mean(0)*[w,h]
    candidates=[]
    for tag, box, kp in tracks:
        if tag is None or min(kp[5:7,2]) < .35:
            continue
        dist = np.linalg.norm(kp[5:7,:2].mean(0)-target)/max(1,np.linalg.norm(box[2:]-box[:2]))
        if dist < .16:
            candidates.append((dist,tag))
    candidates.sort()
    if not candidates or (len(candidates)>1 and candidates[1][0]-candidates[0][0] < .04):
        return None
    return candidates[0][1]

"""Research-only replay. Raw video goes to the website engine, CSV/pose labels only to evaluation."""
import argparse
import json
import os
from pathlib import Path
import time

import cv2
import numpy as np

from scripts.bed_data import OUT, pairs, keys

ORIGINAL = {"10-1-3_1_rgb","10-1-5_1_rgb","10-1-8_1_rgb","13-1-4_3_rgb","13-1-6_3_rgb"}
ADDITIONAL = {"10-1-4_1_rgb","16-1-7_3_rgb","20-0-8_3_rgb"}
VALIDATION = {"11-1-4_1_rgb","15-1-6_3_rgb"}


def collect(file, mode):
    from backend.vision.bed_tracker import session, points
    engine = session()
    assert engine is not None
    cap = cv2.VideoCapture(str(file))
    assert cap.isOpened()
    fps = cap.get(cv2.CAP_PROP_FPS)
    pred, ids = [], []
    i, due = 0, 0.
    try:
        while cap.grab():
            t = i/fps
            if t+.0001>=due:
                due+=1/6
                ok, img = cap.retrieve()
                assert ok
                pred.append(points(engine,img))
                ids.append(i)
            i+=1
    finally:
        cap.release()
    np.savez(OUT/mode/(file.stem+'.npz'),xy=pred,ix=ids,times=np.array(ids)/fps)
    return np.array(pred)


def replay(file, mode):
    from unittest.mock import patch
    from backend.vision import bed_tracker
    original = bed_tracker.BedTracker.update
    measurements, times = [], []

    def capture(self, t, result, cut=False):
        measurements.append(result)
        times.append(t)
        return original(self, t, result, cut)

    with patch.object(bed_tracker.BedTracker, "update", capture):
        result = run_review(file)
    if result.get('bed_tracking') is None or len(measurements)!=result['samples']:
        raise RuntimeError("bed detector did not process every sample")
    np.savez(OUT/mode/(file.stem+'.npz'),xy=measurements,times=times)
    return result


def run_review(file):
    from backend.vision.review_stream import review_stream
    steps=[dict(order=i+1,name=s,evidence=s) for i,s in enumerate(("lift","roll"))]
    for part in review_stream(str(file),steps,{},"dark"):
        if 'error' in part:
            raise RuntimeError(part['error'])
    assert part.get('done')
    events = [e for e in part.pop('events') if e.get('orders')]
    return dict(id=file.stem,hits=events,**part)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("set",choices=("val","old","extra"))
    parser.add_argument("--points",action="store_true")
    parser.add_argument("--final",action="store_true")
    parser.add_argument("--fusion",action="store_true")
    args=parser.parse_args()
    mode = ("final_" if args.final else "bed_")+args.set
    if args.fusion:
        mode="fusion_"+args.set
    (OUT/mode).mkdir(exist_ok=True)
    cv2.setNumThreads(2)
    selected = dict(val=VALIDATION,old=ORIGINAL,extra=ADDITIONAL)[args.set]
    for f,_,_ in pairs():
        if f.stem not in selected:
            continue
        t=time.monotonic()
        if args.points:
            pred=collect(f,mode)
            print(f.stem,len(pred),np.median(pred[:,:,2],axis=0).round(2),flush=True)
        else:
            row=replay(f,mode)
            (OUT/mode/(f.stem+'.json')).write_text(json.dumps(row,ensure_ascii=False,indent=2),encoding='utf8')
            print(f.stem,row.get('bed_tracking'),[(e['kind'],e['start'],e['end']) for e in row['hits']],flush=True)
        print('seconds',round(time.monotonic()-t,2),flush=True)


if __name__=="__main__":
    os.environ["CARE_RESEARCH_MODEL"]="1"
    main()

"""Score saved video outputs against reference intervals and independent point files."""
import csv
import json
import re
import sys
from pathlib import Path

import cv2
import numpy as np

from scripts.bed_data import OUT, pairs, keys
from scripts.evaluate_studio import match
from scripts.replay_bed import ORIGINAL, ADDITIONAL


def reference(f, *, include_prefixed=False):
    path, = f.parent.glob(f.stem+"*.csv")
    b = path.read_bytes()
    rows = csv.reader(b.decode('utf-16' if b[:2] in (b'\xff\xfe',b'\xfe\xff') else 'utf-8-sig',
                                errors='replace').splitlines())
    for row in rows:
        tag = " ".join(row[7:])
        # Some task labels prepend e.g. "JacketOffBed_". Keep the legacy
        # count available for comparing earlier published results.
        if include_prefixed:
            tag = re.sub(r"_(?=roll_on_|situp_inbed)", " ", tag, flags=re.I)
        if re.search(r"\bsitup_inbed\b", tag, re.I):
            yield "lift",float(row[1]),float(row[3])
        if re.search(r"\broll_on_(?:side(?:_[lr])?|back)\b", tag, re.I):
            yield "roll",float(row[1]),float(row[3])


def pose_counts(f, k, data):
    raw = json.loads(k.read_text())
    cg = Path(str(k).replace("Manikin","Caregiver"))
    human = json.loads(cg.read_text()) if cg.is_file() else {}
    cap = cv2.VideoCapture(str(f))
    fps = cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    counts = np.zeros(6,dtype=int)
    for t, points in zip(data["times"],data["xy"]):
        index = round(t*fps)
        key = f"{index:05}.jpg"
        row = raw.get(key, {})
        if not all(row.get(n) for n in keys[:5]):
            continue
        target = np.array([row[n] for n in keys[:5]])
        scale = np.linalg.norm(target[1:3].mean(0)-target[3:5].mean(0))
        if scale < 35:
            continue
        hits = np.linalg.norm(target-points[:5,:2],axis=1) <= .2*scale
        counts[:4] += [hits.sum(),5,int(hits.all()),1]
        nose = human.get(key,{}).get("Nose")
        if nose:
            counts[4:] += [int(np.linalg.norm(points[7,:2]-nose)<=.2*scale),1]
    return counts.tolist()


def score(group):
    base = OUT/("final_"+group)
    output = {}
    names = ORIGINAL if group=="old" else ADDITIONAL
    for f,k,_ in pairs():
        if f.stem not in names:
            continue
        result = json.loads((base/(f.stem+".json")).read_text("utf8"))
        truth = sorted(reference(f))
        events = [(e['kind'],e['start'],e['end']) for e in result["hits"]]
        with np.load(base/(f.stem+".npz")) as data:
            counts = pose_counts(f,k,data)
        summary = {}
        for kind in ("lift","roll"):
            ref = [r for r in truth if r[0]==kind]
            pred = [r for r in events if r[0]==kind]
            # Match trigger timestamps one-to-one, counting duplicates as false alarms.
            free = list(ref)
            for _,a,b in pred:
                for item in free:
                    if item[1]<=b<=item[2]:
                        free.remove(item)
                        break
            summary[kind] = [len(ref),len(pred),len(ref)-len(free),match(ref,pred,.5)]
        output[f.stem]=dict(truth=truth,events=events,points=counts,summary=summary,
                            samples=result["samples"],generic=result["pairs"],bed=result["bed_tracking"])
        print(f.stem,summary,events,counts)
    assert output.keys()==names
    for key in ("lift","roll"):
        print(key,np.sum([x['summary'][key] for x in output.values()],axis=0))
    print('points',np.sum([x['points'] for x in output.values()],axis=0))
    print('coverage',np.sum([[x['samples'],x['generic'],x['bed']['paired']] for x in output.values()],axis=0))
    (OUT/("summary_"+group+".json")).write_text(json.dumps(output,indent=2))

if __name__=="__main__":
    for group in sys.argv[1:] or ("old","extra"):
        score(group)

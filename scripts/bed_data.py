"""Prepare downsampled training pairs. Keep subjects separate from evaluation videos."""
from pathlib import Path
import numpy as np, cv2, re, json
root=Path("data/care_research/orc")
def pairs():
 for f in sorted(root.rglob('*.mp4')):
    m=re.fullmatch(r'(\d+)-\d+-(\d+)_(\d)_rgb',f.stem)
    if not m:continue
    who,task,cam=m.groups()
    k=root/'2D Annotations'/'Manikin'/('OT'+who)/('Task'+task)/('Cam'+cam)/'pred.json'
    yield f,k,int(who)
keys=['head','left shoulder','right shoulder','left pelvis','right pelvis','left knee','right knee']

OUT = root.parent
TEST = {10,13,16,20}
VAL = {11,15}
W,H = 256,192

def pack():
    rows = []
    tags = []
    def append(frame, row, caregiver, who):
        coords = np.float32([row.get(name) or [-1,-1] for name in keys] +
                            [caregiver.get(n) or [-1,-1] for n in ('Nose','Left hand','Right hand')])
        if (coords[:5,0] < 0).any():
            return
        xy = coords/[frame.shape[1],frame.shape[0]]
        if np.linalg.norm(xy[1:3].mean(0)-xy[3:5].mean(0)) < .075:
            return
        rows.append(cv2.resize(frame,(W,H),interpolation=cv2.INTER_AREA))
        tags.append((who,xy))
    for f,k,who in pairs():
        if who in TEST or not k.is_file():
            continue
        raw=json.loads(k.read_text())
        cgfile=Path(str(k).replace("Manikin","Caregiver"))
        cg=json.loads(cgfile.read_text()) if cgfile.exists() else {}
        cap=cv2.VideoCapture(str(f))
        n=0
        while cap.grab():
            if n%10 == 0:
                ok,fr=cap.retrieve()
                key=f'{n:05}.jpg'
                if ok: append(fr,raw.get(key,{}),cg.get(key,{}),who)
            n+=1
        cap.release()
    for folder in sorted((root/'RGB').glob("OT*/Task*/Cam1/RGB")):
        who=int(folder.parts[-4][2:])
        if who in TEST|VAL:continue
        k=root/'2D Annotations'/'Manikin'/Path(*folder.parts[-4:-1])/'pred.json'
        raw=json.loads(k.read_text())
        for f in sorted(folder.glob("*.jpg")):
            fr=cv2.imread(str(f))
            if fr is not None:
                append(fr,raw.get(f.name.replace('_anonymized',''),{}),{},who)
    ids,pts=zip(*tags)
    print(len(rows),np.unique(ids,return_counts=True),flush=True)
    np.savez(OUT/'bed_train.npz',frames=np.stack(rows),coords=np.float32(pts),ids=ids)
if __name__=='__main__':
    pack()

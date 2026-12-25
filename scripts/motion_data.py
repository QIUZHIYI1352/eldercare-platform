"""Prepare person-disjoint skeleton clips. No private evaluation footage is used."""
import csv
import json
import re
import zipfile

import pandas as pd
import numpy as np

from scripts.train_care import ROOT, OUT, labels, bvh
from backend.vision.motion_input import channels

def bed():
    for f in sorted(ROOT.rglob("*rgb*.csv")):
        match=re.fullmatch(r"(\d+)-\d+-([1345678])_(\d)_rgb.*",f.stem)
        if not match:
            continue
        who,task,cam=match.groups()
        path=ROOT/"2D Annotations"/"Manikin"/("OT"+who)/("Task"+task)/("Cam"+cam)/"pred.json"
        labs=list(labels(f))
        if not path.is_file() or not labs:
            continue
        raw=json.loads(path.read_text())
        if max(z for a,z,r in labs)>len(raw)/15+1:
            continue
        keys=("left shoulder","right shoulder","left pelvis","right pelvis")
        ix=np.rint(np.arange(0,len(raw)-1,2.5)).astype(int)
        x=np.array([[raw.get(f"{i:05}.jpg",{}).get(k) or [np.nan]*2 for k in keys] for i in ix])
        t=ix/15
        y=np.zeros(len(x),dtype=int)
        ok=(t>=min(v[0] for v in labs)) & (t<max(v[1] for v in labs))
        for a,z,tag in labs:
            hit=(t>=a)&(t<z)
            if re.search(r"stuck|partialroll",tag,re.I):
                ok[hit]=False
            elif re.search(r"\broll_on_(?:side(?:_[lr])?|back)\b",tag,re.I):
                y[hit]=1
            elif re.search(r"\bsitup_inbed\b",tag,re.I):
                y[hit]=2
        split=2 if int(who) in (10,13,16,20) else int(int(who) in (11,15))
        ok &= np.linalg.norm(x[:,:2].mean(1)-x[:,2:].mean(1),axis=1)>25
        yield x,y,ok,split,'OT'+who

    for f in sorted((OUT/"hhi").glob("*_*.bvh")):
        who=f.stem.split('_')[0]
        split=2 if who in ("KT-MA","SL-LPR") else int(who=="GR-JW")
        p=bvh(f)
        h=p[:,:2,1].mean(1)-p[:,2:,1].mean(1)
        delta=h[12:]-h[:-12]
        if not len(delta) or delta.max()<.13:
            continue
        pos=delta>max(.10,.55*delta.max())
        for a in np.deg2rad([0,45,90,135]):
            x=np.stack([p[...,0]*np.cos(a)+p[...,2]*np.sin(a),-p[...,1]],2)[6:-6]
            ok=np.linalg.norm(x[:,:2].mean(1)-x[:,2:].mean(1),axis=1)>.19
            yield x,pos.astype(int)*2,ok & (pos|(delta<.03)),split,who


def meal():
    ed=OUT/"ed"
    with (ed/"meta.csv").open() as f:
        ids={r["Video"]:int(r["Pid"]) for r in csv.DictReader(f)}
    with zipfile.ZipFile(ed/"True2D3D.zip") as z:
        for name in sorted(z.namelist()):
            if not name.startswith('True3D/') or not name.endswith('.csv'):
                continue
            pid=ids.get(name.split('/')[-1][:-4])
            if pid is None:
                continue
            df=pd.read_csv(z.open(name),low_memory=False).iloc[::5]
            if 'Action' not in df:
                continue
            def project(k):
                xy=df[[k+'_'+j for j in 'xyz']].to_numpy(float)
                return xy[:,:2]*[1,-1]/np.where(xy[:,2:]>.1,xy[:,2:],np.nan)
            head,ls,rs,l,r=map(project,("head","Left-shoulder","Right-Shoulder","Left-Wrist","Right-Wrist"))
            left=np.nanmedian(np.linalg.norm(l-head,axis=1))<np.nanmedian(np.linalg.norm(r-head,axis=1))
            action=df.Action.astype(str).str.lower().str.strip().values
            y=np.isin(action,["move hand towards mouth","eat it"]).astype(int)
            ok=~np.isin(action,['nan','no action','pose predictions','']) & (np.linalg.norm(ls-rs,axis=1)>.025)
            split=2 if pid in (2,7,12,17,22,26) else int(pid in (0,5,10,15,20,25))
            yield np.stack([head,l if left else r,ls,rs],1),y,ok,split,'E'+str(pid)


def build(name, clips):
    tracks=[]
    for x,y,ok,split,who in clips:
        indices=np.flatnonzero(ok & np.isfinite(x).all((1,2)))
        for seg in np.split(indices,np.flatnonzero(np.diff(indices)!=1)+1):
            if len(seg)<10:
                continue
            X=channels(x[seg],name)
            for a in range(0,len(seg),48 if split else 24):
                part=seg[a:a+48]
                if len(part)<10:
                    continue
                tracks.append((np.pad(X[:,a:a+48],((0,0),(0,48-len(part)),(0,0)),mode='edge'),
                               np.pad(y[part],(0,48-len(part)),constant_values=-100),split,who))
    X,y,s,g=map(np.array,zip(*tracks))
    for k in range(3):
        assert not set(g[s==k]).intersection(g[s!=k])
        print(name,k,(s==k).sum(),np.unique(y[s==k],return_counts=True),flush=True)
    np.savez(OUT/("motion_"+name+".npz"),x=X,y=y,s=s,g=g)

if __name__=="__main__":
    build("bed",bed())
    build("meal",meal())

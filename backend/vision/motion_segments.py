"""Segment contiguous 6 Hz tracks. Auxiliary output cannot create a completed step."""
from collections import defaultdict
import numpy as np

from .motion_input import channels
from .scene_models import load


def segments(domain, rows):
    # Never use an observation from a different person, camera shot or occlusion gap.
    net = load(domain)
    names = ("background","roll","lift") if domain=="bed" else ("background","mouth")
    outputs = []
    groups = defaultdict(list)
    for t,track,x in rows:
        groups[track].append((t,x))
    for key,seq in groups.items():
        ts=np.array([t for t,x in seq])
        coords=np.stack([x for t,x in seq])
        gaps = (np.diff(ts)>.36) | (np.diff(ts)<=0)
        for part in np.split(np.arange(len(ts)),np.flatnonzero(gaps)+1):
            if len(part)<10:
                continue
            features=channels(coords[part],domain)
            if not np.isfinite(features).all():
                continue
            votes=np.zeros((2,len(names),len(part)))
            count=np.zeros(len(part))
            for start in range(0,len(part)-9,24):
                clip=features[:,start:start+48]
                n=clip.shape[1]
                batch=np.pad(clip,((0,0),(0,48-n),(0,0)),mode="edge")
                graph,_,refine=net.run(None,{"skeleton":batch[None]})
                p=np.stack([graph[0,:,:n],refine[0,:,:n]])
                p=np.exp(p-p.max(axis=1,keepdims=True))
                votes[:,:,start:start+n]+=p/p.sum(axis=1,keepdims=True)
                count[start:start+n]+=1
                if start+n==len(part):
                    break
            votes/=np.maximum(count,1)
            for k,kind in enumerate(names[1:],1):
                # MS-TCN missed ORC sit-ups in evaluation. Report GCN only for lift.
                use_graph = kind=="lift"
                score=votes[0 if use_graph else 1,k]
                indices=np.flatnonzero(score>=.60)
                for run in np.split(indices,np.flatnonzero(np.diff(indices)>1)+1):
                    if len(run)<3:
                        continue
                    outputs.append(dict(kind=kind,start=round(float(ts[part[run[0]]]),2),
                                        end=round(float(ts[part[run[-1]]]),2),
                                        graph=round(float(votes[0,k,run].mean()),3),
                                        tcn=None if use_graph else round(float(score[run].mean()),3),
                                        track=key))
    return outputs

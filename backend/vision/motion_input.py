"""Shared ST-GCN input. One contiguous track per array, in input pixel coordinates."""
import numpy as np


def channels(x, domain):
    x = np.asarray(x,dtype=np.float32)
    if domain == "bed":
        # shoulders, hips
        origin = x[:,2:].mean(1)
        scale = np.linalg.norm(x[:,:2].mean(1)-origin,axis=1)
    else:
        # head, active wrist, shoulders
        origin = x[:,0]
        scale = np.linalg.norm(x[:,2]-x[:,3],axis=1)
    xy = (x-origin[:,None])/np.maximum(scale[:,None,None],1e-5)
    speed = np.diff(xy,axis=0,prepend=xy[:1])
    return np.concatenate((xy, speed*3),axis=2).clip(-5,5).transpose(2,0,1).copy()

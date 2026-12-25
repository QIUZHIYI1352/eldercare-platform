"""A secondary, non-scoring triage model for a fixed bedside camera with missing poses."""
from collections import deque

import cv2
import numpy as np


def gray(frame):
    return cv2.cvtColor(cv2.resize(frame, (96,72), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)


def motion(previous, current):
    flow = cv2.calcOpticalFlowFarneback(previous, current, None, .5, 2, 11, 2, 5, 1.1, 0)
    # Remove global camera shift. Keep horizontal, vertical and unsigned regional motion.
    flow -= np.median(flow[::4,::4], axis=(0,1))
    x, y = flow[...,0], flow[...,1]
    groups = np.stack([x, y, np.abs(x), np.abs(y), (x*x+y*y > .64)], axis=-1)
    return groups.reshape(3,24,4,24,5).mean((1,3)).reshape(-1)


def features(windows):
    return np.concatenate([windows.mean(1), windows.std(1), windows.max(1),
                           windows[:, -6:].mean(1)-windows[:, :6].mean(1)],axis=1)

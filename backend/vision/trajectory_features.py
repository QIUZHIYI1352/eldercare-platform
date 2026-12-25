"""训练、回放及相机共用的二维时序特征。每行一个窗口，前两维为批次、时间。"""
import numpy as np


def norm(x):
    return np.linalg.norm(x, axis=-1)


def summarize(channels):
    x = np.stack(channels, axis=-1)
    early = x[:, :2].mean(1)
    late = x[:, -2:].mean(1)
    return np.concatenate([early, late, late-early, x.min(1), x.max(1),
                           np.abs(np.diff(x, axis=1)).sum(1), x.std(1)], axis=1)


def torso(data):
    # 输入顺序为左右肩、左右髋。肩髋中点相对坐标消去平移，按躯干长度归一。
    ls, rs, lh, rh = np.moveaxis(np.asarray(data, dtype=float), 2, 0)
    shoulder, hip = (ls+rs)/2, (lh+rh)/2
    trunk = shoulder-hip
    length = np.maximum(norm(trunk), 1e-6)
    size = np.median(length, axis=1, keepdims=True)
    angle = np.arctan2(-trunk[..., 1], np.abs(trunk[..., 0]))
    lift = summarize([angle, -trunk[..., 1]/size, np.abs(trunk[..., 0])/size,
                      length/size, (hip[:, :1, 1]-hip[..., 1])/size,
                      (shoulder[:, :1, 1]-shoulder[..., 1])/size])
    axis = trunk/length[..., None]
    channels = [angle, length/size]
    for cross in (ls-rs, lh-rh):
        channels.extend([norm(cross)/size, np.abs((cross*axis).sum(-1))/size,
                         np.abs(cross[..., 0]*axis[..., 1]-cross[..., 1]*axis[..., 0])/size,
                         np.abs(cross[..., 1])/size])
    for xy in (ls, rs, lh, rh, shoulder, hip):
        channels.append(norm(xy-xy[:, :1])/size)
    return lift, summarize(channels)


def reach(data):
    # 只比较手腕相对目标头部的运动，避免利用房间、角色、左右手等背景信息。
    head, hand, ls, rs = np.moveaxis(np.asarray(data, dtype=float), 2, 0)
    scale = np.maximum(norm(ls-rs).mean(1, keepdims=True), 1e-6)
    diff = (hand-head)/scale[..., None]
    gap = norm(diff)
    return summarize([gap, np.abs(diff[..., 0]), diff[..., 1],
                      norm(diff-diff[:, :1])])

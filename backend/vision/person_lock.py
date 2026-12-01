"""双人画面里锁定「护理员」：按躯干颜色选深色衣服的人。

背景：识别引擎默认单人检测（num_poses=1）会把画面里的另一个人——通常是
坐床/坐轮椅的被照护者——抓成目标。护理员普遍穿深色工作服，因此用
num_poses=2 同时检测多人，再按「肩髋四点的躯干矩形平均亮度」选最深的那个。

本模块是「锁人」的单一实现。此前 caregiver_compare.py 里也有一份同逻辑的
pick_caregiver（返回 pts2d），这里单独抽出并保留**索引**版本，供「示范视频
提取」这类还要同时拿到 pts3d（世界关键点）的调用方使用，避免两份实现分叉。
"""
SL, SR, HL, HR = 11, 12, 23, 24
DARK_THRESHOLD = 80  # 躯干平均亮度低于此值视为深色护理员


def torso_brightness(frame, pts2d):
    """圈定肩髋四点的躯干矩形，取平均亮度（越深越低）。

    归一化关键点 (x, y, visibility) 按画布宽高换算成像素后再切片。
    返回 None 表示矩形退化（关键点挤在一起），无法判断颜色。
    """
    if frame is None or len(pts2d) < 25:
        return None
    h, w = frame.shape[:2]
    xs = [pts2d[SL][0], pts2d[SR][0], pts2d[HL][0], pts2d[HR][0]]
    ys = [pts2d[SL][1], pts2d[SR][1], pts2d[HL][1], pts2d[HR][1]]
    x0, x1 = max(0, int(min(xs) * w)), min(w, int(max(xs) * w))
    y0, y1 = max(0, int(min(ys) * h)), min(h, int(max(ys) * h))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    return float(frame[y0:y1, x0:x1].reshape(-1, 3).mean())


def pick_caregiver_index(frame, poses):
    """返回躯干颜色最深的那个人的**索引**；没有深色人则返回 None。

    poses: PoseEngine.detect_all() 的返回值 [(pts2d, pts3d), ...]。
    调用方拿到索引后自行取 poses[i]（含 pts3d），比只返回 pts2d 更通用。
    """
    best, best_b = None, 1e9
    for i, (pts2d, _pts3d) in enumerate(poses):
        b = torso_brightness(frame, pts2d)
        if b is not None and b < best_b:
            best_b, best = b, i
    return best if (best is not None and best_b < DARK_THRESHOLD) else None


def pick_pair(frame, poses):
    """锁定「护理员 + 老人」两个人，返回 (caregiver_idx, elderly_idx)。

    服务于扶起 / 协助转移这类**双人交互**动作的状态机判定。选人策略与
    `follow_session._lock_person` 保持一致：

    - 护理员：深色衣服优先（`pick_caregiver_index`）；画面里没有深色人时
      回退到第一个人（与单人数检测 `detect()` 取最高置信度者一致）；
    - 老人：非护理员里躯干亮度最高（最浅色）的那个人——老人普遍穿浅色
      病号服 / 浅色居家服；只有一个人时 elderly_idx = None（无老人）。

    返回 caregiver_idx=None 表示一个人都没检出。调用方拿到索引后自行取
    poses[i]，老人侧再算交互特征（见 interaction_features）。
    """
    if not poses:
        return None, None
    cidx = pick_caregiver_index(frame, poses)
    if cidx is None:
        cidx = 0  # 无深色人：回退第一个人（与单人 detect 取最高置信度一致）
    others = [i for i in range(len(poses)) if i != cidx]
    if not others:
        return cidx, None
    eidx = max(others, key=lambda i: torso_brightness(frame, poses[i][0]) or 1e9)
    return cidx, eidx

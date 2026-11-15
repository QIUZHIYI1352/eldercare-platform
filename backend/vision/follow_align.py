"""在线跟练对齐：示范视频播放时间作锚点 + 锚点附近窗口最近邻。

学员照着示范视频做，摄像头实时姿态要与示范视频的整段姿态序列做对比，
回答两件事：①学员实际跟到示范视频的哪个时间点（进度）；②当前姿态与
示范视频对应时刻的姿态像不像（相似度）。

为什么用「示范视频播放时间作锚点」，而不是纯姿态贪心：

跟练的语义就是「视频播到第几秒，学员就该做到第几秒」。纯贪心进度指针在
慢动作/重复动作里会两头失准——自我对齐实测：无惩罚时约 5 倍速跑过头，
加步长惩罚后又卡在静止片段不再前进。根因是同一段视频里相邻帧姿态几乎
相同，纯姿态距离无法唯一确定「现在该在哪一帧」。

用锚点后，进度由示范视频的播放节奏驱动（时间信息），姿态距离只负责在
锚点附近做**细调**（± back/forward 帧），于是：
- 学员跟上了：锚点附近的最近邻距离小 → sim 高；
- 学员做慢/做快了：他的姿态落在锚点窗口之外 → 最近邻距离大 → sim 低，
  直接暴露「没跟上」。

相似度用「模板自身 Z-score 归一化后的欧氏距离」映射，dist_scale 决定
「多远算零分」。该值是起点，不是实测值，上实机后应按真实素材标定。
"""
import numpy as np

from backend.vision.template_matcher import FEATURE_ORDER_3D, HAND_KEYS_3D

# 锚点前后的搜索窗口（帧数）。模板按 15fps 采样时，30 帧 ≈ 前后各 2 秒。
BACK = 30
FORWARD = 30
# 相似度标尺：Z-score 归一化欧氏距离 = dist_scale 时记 0 分。
DIST_SCALE = 8.0


class FollowAligner:
    def __init__(self, vectors, ts, back=BACK, forward=FORWARD,
                 dist_scale=DIST_SCALE):
        self.vec = np.asarray(vectors, dtype=np.float32)
        if self.vec.ndim != 2 or len(self.vec) == 0:
            raise ValueError("模板序列必须是 (T, D) 的二维数组且非空")
        self.T = len(self.vec)
        self.back = max(0, int(back))
        self.forward = max(0, int(forward))
        self.dist_scale = float(dist_scale)
        # 每帧时间戳（秒，与示范视频播放时间同轴）
        self.ts = np.asarray(ts if ts else list(range(self.T)), dtype=np.float64)
        if len(self.ts) != self.T:
            self.ts = np.arange(self.T, dtype=np.float64)
        # 模板按自身统计做 Z-score 归一化；实时帧用同一套统计量变换。
        self._mean = self.vec.mean(axis=0)
        std = self.vec.std(axis=0)
        std = np.where(std < 1e-6, 1.0, std)
        self._std = std
        self._norm = (self.vec - self._mean) / self._std
        # v3 手部维度：实时帧里 0.0 = 未检出哨兵，更新时用模板均值替代
        # （Z-score 后恰为 0，对距离零贡献——缺手不会伪装成「做得不像」）。
        self.hand_idx = [FEATURE_ORDER_3D.index(k) for k in HAND_KEYS_3D
                         if k in FEATURE_ORDER_3D and FEATURE_ORDER_3D.index(k) < self.vec.shape[1]]
        self.p = 0            # 学员进度（模板帧索引）
        self.score_acc = 0.0  # 累计相似度（供平均）
        self.n_scored = 0
        self.dist = None
        self.sim = 0.0

    def reset(self):
        self.p = 0
        self.score_acc = 0.0
        self.n_scored = 0
        self.dist = None
        self.sim = 0.0

    def _progress_sec(self):
        return float(self.ts[min(self.p, self.T - 1)])

    def update(self, feat_vec, demo_sec):
        """输入一帧特征向量 + 示范视频当前播放秒数，返回 (progress_sec, sim, dist)。"""
        vn_input = np.asarray(feat_vec, dtype=np.float32)
        if vn_input.shape != self._mean.shape:
            raise ValueError(
                f"特征维度不符：模板 {self._mean.shape[0]} 维，"
                f"输入 {vn_input.shape[0]} 维。模板与实时必须用同一特征空间。")
        # 手部维度未检出（0.0 哨兵）→ 用模板均值替代，对距离零贡献
        v = vn_input.copy()
        for i in self.hand_idx:
            if v[i] == 0.0:
                v[i] = self._mean[i]
        vn = (v - self._mean) / self._std
        # 锚点：示范视频当前播到第几帧模板
        p_anchor = int(np.searchsorted(self.ts, demo_sec, side="right"))
        p_anchor = max(0, min(self.T - 1, p_anchor))
        lo = max(0, p_anchor - self.back)
        hi = min(self.T, p_anchor + self.forward)
        seg = self._norm[lo:hi]
        dists = np.linalg.norm(seg - vn, axis=1)
        j = int(np.argmin(dists))
        self.p = lo + j
        self.dist = float(dists[j])
        self.sim = max(0.0, 1.0 - self.dist / self.dist_scale)
        self.score_acc += self.sim
        self.n_scored += 1
        return self._progress_sec(), self.sim, self.dist

    @property
    def progress(self):
        """0~1 的进度比例（学员实际跟到模板的哪个位置）。"""
        return (self.p + 1) / self.T if self.T else 0.0

    @property
    def avg_score(self):
        """累计平均得分（0~100）。"""
        return round(100.0 * self.score_acc / self.n_scored, 1) \
            if self.n_scored else 0.0

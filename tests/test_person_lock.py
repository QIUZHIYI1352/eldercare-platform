"""person_lock.pick_pair 的单元测试：锁「护理员（深色）+ 老人（最浅色）」的选择逻辑。

用 id(pts2d) 把躯干亮度 mock 到具体的人上，避免依赖 cv2 的像素切片。
"""
from backend.vision import person_lock


def _poses(n):
    """n 个占位姿态 [(pts2d, pts3d)]；pts2d 长度 ≥25 以满足 torso_brightness 的形参。"""
    return [([(0.5, 0.5, 1.0)] * 33, []) for _ in range(n)]


def _brightness_by_id(values_by_id):
    """返回一个 torso_brightness 替身：按 pts2d 的 id 查亮度，默认浅色 200。"""
    def _b(_frame, pts2d):
        return values_by_id.get(id(pts2d), 200.0)
    return _b


def test_dark_caregiver_light_elder(monkeypatch):
    """深色衣服的人是护理员，最浅色的另一个人是老人。"""
    poses = _poses(3)
    ids = [id(p[0]) for p in poses]
    monkeypatch.setattr(
        person_lock, "torso_brightness",
        _brightness_by_id({ids[0]: 200.0, ids[1]: 50.0, ids[2]: 150.0}))
    cidx, eidx = person_lock.pick_pair(None, poses)
    assert cidx == 1        # 深色护理员
    assert eidx == 0        # 最浅色老人（200 > 150）


def test_no_dark_falls_back_to_first(monkeypatch):
    """画面里没有深色人：护理员回退到第一个人，老人取剩余最浅色。"""
    poses = _poses(2)
    ids = [id(p[0]) for p in poses]
    monkeypatch.setattr(
        person_lock, "torso_brightness",
        _brightness_by_id({ids[0]: 180.0, ids[1]: 150.0}))
    cidx, eidx = person_lock.pick_pair(None, poses)
    assert cidx == 0
    assert eidx == 1


def test_single_person_no_elder(monkeypatch):
    """只有一个人时没有老人：状态机靠交互特征的安全哨兵卡在「接触」之前。"""
    poses = _poses(1)
    monkeypatch.setattr(person_lock, "torso_brightness", lambda f, p: 50.0)
    cidx, eidx = person_lock.pick_pair(None, poses)
    assert cidx == 0
    assert eidx is None


def test_empty_returns_none():
    assert person_lock.pick_pair(None, []) == (None, None)

"""interaction_features 的单元测试：用可复现合成姿态钉住「交互特征」的语义。

重点：老人缺失时的安全哨兵——绝不能把「没老人」误判成「已接触 / 已坐起」。
"""
from backend.vision.interaction_features import compute_pair_features
from tests.pose_builder import build_pose


def test_missing_elder_returns_safe_sentinels():
    caregiver = build_pose(trunk_deg=0, hip=(0.5, 0.55))
    out = compute_pair_features(caregiver, None)
    assert out["elder_present"] == 0.0
    assert out["elder_trunk_lean"] == 90.0
    assert out["hand_to_torso"] >= 5.0
    # 缺失时绝不能天然满足「已坐起 / 已接触」这类目标条件
    assert not (out["elder_trunk_lean"] <= 45)
    assert not (out["hand_to_torso"] <= 0.6)


def test_elder_trunk_lean_distinguishes_lying_from_upright():
    caregiver = build_pose(trunk_deg=0, hip=(0.5, 0.55))
    lying = build_pose(trunk_deg=90, hip=(0.5, 0.55))
    upright = build_pose(trunk_deg=0, hip=(0.5, 0.55))
    assert compute_pair_features(caregiver, lying)["elder_trunk_lean"] > 80
    assert compute_pair_features(caregiver, upright)["elder_trunk_lean"] < 10


def test_upright_elder_has_higher_hip_height():
    caregiver = build_pose(trunk_deg=0, hip=(0.5, 0.55))
    lying = build_pose(trunk_deg=90, hip=(0.5, 0.55))
    upright = build_pose(trunk_deg=0, hip=(0.5, 0.55))
    assert (compute_pair_features(caregiver, upright)["elder_hip_height"]
            > compute_pair_features(caregiver, lying)["elder_hip_height"])


def test_hand_to_torso_grows_with_distance():
    elder = build_pose(trunk_deg=0, hip=(0.5, 0.55))
    near = build_pose(trunk_deg=0, hip=(0.5, 0.55))
    far = build_pose(trunk_deg=0, hip=(1.2, 0.55))
    assert (compute_pair_features(near, elder)["hand_to_torso"]
            < compute_pair_features(far, elder)["hand_to_torso"])

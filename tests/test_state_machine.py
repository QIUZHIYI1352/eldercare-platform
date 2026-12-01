"""state_machine 的单元测试：钉住「扶起」状态机的推进 / 误报消除 / 容差语义。"""
from backend.vision.state_machine import StateMachineRecognizer, validate_state_spec

# 与 seed 里「扶起」同形的状态机规格（测试机制，不依赖库数据）
LIFT_STATES = [
    {"name": "弯腰靠近", "conditions": [
        {"joint": "trunk_vs_leg_angle", "op": "<=", "value": 110},
        {"joint": "hand_to_torso", "op": "<=", "value": 1.2}], "min_hold": 0.2},
    {"name": "双手接触", "conditions": [
        {"joint": "hand_to_torso", "op": "<=", "value": 0.6},
        {"joint": "elder_present", "op": "==", "value": 1}], "min_hold": 0.2},
    {"name": "发力坐起", "conditions": [
        {"joint": "elder_trunk_lean", "op": "<=", "value": 45},
        {"joint": "elder_present", "op": "==", "value": 1}], "min_hold": 0.2},
    {"name": "坐起保持", "conditions": [
        {"joint": "elder_trunk_lean", "op": "<=", "value": 45},
        {"joint": "hand_to_torso", "op": "<=", "value": 0.8}], "min_hold": 0.2},
]


def _spec(aid="act_lift"):
    return [{"id": aid, "name": "扶起", "states": LIFT_STATES}]


def _run(rec, frames, spec, t0=0.0, dt=0.1):
    """frames: [(features, n_frames), ...]，按固定步进推进，返回全部 emit。"""
    done, t = [], t0
    for feats, n in frames:
        for _ in range(n):
            done += rec.update(feats, spec, now_ts=t)
            t += dt
    return done


def test_full_lift_sequence_completes():
    rec = StateMachineRecognizer()
    approach = {"trunk_vs_leg_angle": 90, "hand_to_torso": 1.0,
                "elder_present": 1.0, "elder_trunk_lean": 90.0}
    contact = {"trunk_vs_leg_angle": 100, "hand_to_torso": 0.4,
               "elder_present": 1.0, "elder_trunk_lean": 80.0}
    lift = {"trunk_vs_leg_angle": 120, "hand_to_torso": 0.4,
            "elder_present": 1.0, "elder_trunk_lean": 30.0}
    hold = {"trunk_vs_leg_angle": 130, "hand_to_torso": 0.6,
            "elder_present": 1.0, "elder_trunk_lean": 30.0}
    done = _run(rec, [(approach, 3), (contact, 3), (lift, 3), (hold, 3)], _spec())
    assert "act_lift" in done


def test_single_person_bend_never_completes():
    """单人弯腰（手"看起来"靠近，但老人不在）绝不能报「扶起」。

    这是「扶起误判」的核心回归：elder_present=0 卡住「双手接触」，
    elder_trunk_lean 停在哨兵 90 卡住「发力坐起」。
    """
    rec = StateMachineRecognizer()
    feats = {"trunk_vs_leg_angle": 90, "hand_to_torso": 0.4,
             "elder_present": 0.0, "elder_trunk_lean": 90.0}
    done = _run(rec, [(feats, 20)], _spec())
    assert done == []
    # 永远到不了「发力坐起」（状态 2，要求老人躯干接近直立）
    assert rec.state_of("act_lift")["idx"] <= 1


def test_gap_tolerance_preserves_progress():
    approach = {"trunk_vs_leg_angle": 90, "hand_to_torso": 1.0}
    off = {"trunk_vs_leg_angle": 150, "hand_to_torso": 3.0}
    rec = StateMachineRecognizer(gap_tol=0.4, reset_after=10.0)
    rec.update(approach, _spec(), now_ts=0.0)
    rec.update(approach, _spec(), now_ts=0.1)
    rec.update(off, _spec(), now_ts=0.2)         # 中断 0.05s（< gap_tol）
    rec.update(approach, _spec(), now_ts=0.25)   # 容差内恢复，累计 0.25s >= 0.2
    assert rec.state_of("act_lift")["idx"] == 1


def test_gap_beyond_tolerance_resets_hold():
    approach = {"trunk_vs_leg_angle": 90, "hand_to_torso": 1.0}
    off = {"trunk_vs_leg_angle": 150, "hand_to_torso": 3.0}
    rec = StateMachineRecognizer(gap_tol=0.0, reset_after=10.0)
    rec.update(approach, _spec(), now_ts=0.0)
    rec.update(approach, _spec(), now_ts=0.1)
    rec.update(off, _spec(), now_ts=0.2)
    rec.update(approach, _spec(), now_ts=0.25)   # 超过 gap_tol → 重新计时
    assert rec.state_of("act_lift")["idx"] == 0


def test_prolonged_absence_resets_machine():
    rec = StateMachineRecognizer(reset_after=0.5)
    approach = {"trunk_vs_leg_angle": 90, "hand_to_torso": 1.0}
    off = {"trunk_vs_leg_angle": 160, "hand_to_torso": 5.0}
    _run(rec, [(approach, 3)], _spec())          # 3 帧恰好推进到状态 1
    assert rec.state_of("act_lift")["idx"] == 1
    rec.update(off, _spec(), now_ts=0.5)         # 短暂中断（< reset_after）
    assert rec.state_of("act_lift")["idx"] == 1
    rec.update(off, _spec(), now_ts=1.2)         # 超 reset_after → 回退状态 0
    assert rec.state_of("act_lift")["idx"] == 0


def test_validate_warns_elder_side_without_presence():
    states = [{"name": "发力", "conditions": [
        {"joint": "elder_trunk_lean", "op": "<=", "value": 45}], "min_hold": 0.2}]
    warnings = validate_state_spec(
        states, valid_joints={"elder_trunk_lean", "elder_present"},
        elder_side_keys=("elder_trunk_lean",))
    assert any("elder_present" in w for w in warnings)


def test_validate_ok_when_presence_gated():
    states = [{"name": "发力", "conditions": [
        {"joint": "elder_trunk_lean", "op": "<=", "value": 45},
        {"joint": "elder_present", "op": "==", "value": 1}], "min_hold": 0.2}]
    warnings = validate_state_spec(
        states, valid_joints={"elder_trunk_lean", "elder_present"},
        elder_side_keys=("elder_trunk_lean",))
    assert warnings == []


def test_validate_warns_unknown_joint():
    states = [{"name": "接触", "conditions": [
        {"joint": "not_a_joint", "op": "<=", "value": 1}], "min_hold": 0.2}]
    warnings = validate_state_spec(states, valid_joints={"hand_to_torso"})
    assert any("not_a_joint" in w for w in warnings)


# -------------------------------------------- 运行时接通：MonitorSession 消费状态机

def test_monitor_session_consumes_state_actions():
    """状态机动作必须真正进入运行时的 `state_actions`，而不是被丢进规则状态机。

    回归背景：state_machine 动作落库后，`matcher_registry` 已把它解析进
    MatchPlan.state_actions，但 MonitorSession 此前只取 (rule_actions, seq_matchers)，
    状态机动作成了死数据——永不执行也永不报错。这条测试钉住「运行时真的消费它」。
    """
    from backend.vision import monitor_session as ms

    actions = [
        {"id": "r1", "name": "规则", "template_type": "rule", "conditions": []},
        {"id": "sm1", "name": "扶起", "template_type": "state_machine",
         "template_data": {"states": LIFT_STATES}},
    ]
    sess = ms.MonitorSession("0", {"id": "p", "name": "流程", "steps": []},
                             actions, "", "", False)
    # 状态机动作被解析进 state_actions，且有识别器实例
    assert [a["id"] for a in sess.state_actions] == ["sm1"]
    assert sess._sm is not None
    # 状态机动作不能混进规则型状态（否则会被 evaluate_conditions 用空条件判 False）
    assert "sm1" not in sess._rule_state
    assert [a["id"] for a in sess.rule_actions] == ["r1"]

"""S5：匹配器决策的「对拍」与等价性测试。

## 为什么先写这个文件

S5 要把两处独立实现（`monitor_session._build_matchers` 与 `monitor.py:build_matchers`）
合并成 `matcher_registry.build`。**有对拍才有资格删旧代码**——否则「合并完了」
这件事只凭一句断言，而这两份实现已经分叉出四处差异：

| 项 | 平台 | 命令行 |
|---|---|---|
| engine_mode | 参数 | 硬编码 DEFAULT_RUNNING_MODE |
| IMAGE 模板重录建议 | 有 | 无 |
| 规则关节告警 | 独立函数 | 内联 |
| 修复建议措辞 | 重启 | --space |

所以本文件分两层：

1. **等价性**：对「哪些动作进 rule / 哪些进 seq / 哪些被跳过」这个**结论**，
   断言新旧实现逐条一致（这是不能变的，变了就是行为回归）。
2. **已消掉的分叉**：对上面四处差异，断言合并后取了哪个行为、为什么，
   以及被统一掉的措辞不会把用户指错方向。
"""
import logging

import pytest

from backend.vision import matcher_registry
from backend.vision.monitor_session import _build_matchers as platform_build
from backend.vision.template_matcher import FEATURE_VERSION, feature_dim


# --------------------------------------------------------------- 素材构造

def _vectors(space="2d", n=3):
    """生成 n 帧、维度与 space 相符的模板向量。

    维度必须用 feature_dim(space) 取，不能随手写个小数字：
    维度不符时 TemplateMatcher 会抛 ValueError（"特征空间版本不符"），
    于是模板被归到 skipped 而不是进 seq_matchers —— 测试就会
    以「模板没进去」失败，看起来像合并出错了，实际是自己的素材造错了。
    """
    d = feature_dim(space)
    return [[0.01 * i] * d for i in range(n)]


def _tpl(space="2d", vectors=None, **extra):
    td = {
        "space": space,
        "version": FEATURE_VERSION.get(space),
        "vectors": (vectors if vectors is not None else _vectors(space)),
        "frame_aspect": 1.7778,
    }
    td.update(extra)
    return td


def _seq(aid, name, **kw):
    return {"id": aid, "name": name, "template_type": "sequence",
            "template_data": _tpl(**kw)}


def _rule(aid, name, conditions=None):
    return {"id": aid, "name": name, "template_type": "rule",
            "conditions": conditions if conditions is not None else []}


def _action_ids(seq_matchers):
    return sorted(seq_matchers)


# --------------------------------------------------------------- 1. 等价性

def test_结论等价_典型混合输入():
    """平台与命令行对同一批动作必须给出同样的 rule / seq / 跳过。

    这是合并的底线：行为不变。合并前两份实现走的是同一条分支树，
    所以这里的等价性是**既有的**，不能因为是「重构」就放松。
    """
    actions = [
        _rule("r1", "规则A"),
        _seq("s2", "正常序列"),
        _seq("s3", "三d序列", space="3d"),                       # 空间不符 → 跳过
        {"id": "s4", "name": "只录了一半", "template_type": "sequence",
         "template_data": _tpl(vectors=_vectors("2d", 1))},      # 向量不足 → 静默忽略
        {"id": "s5", "name": "空模板", "template_type": "sequence",
         "template_data": {}},                                   # 无 space → 跳过
        {"id": "s6", "name": "没模板数据", "template_type": "sequence"},  # → 跳过
    ]
    p_rule, p_seq = platform_build(actions, "2d")
    m_rule, m_seq = _shell(actions, "2d")

    assert [a["id"] for a in p_rule] == [a["id"] for a in m_rule]
    assert _action_ids(p_seq) == _action_ids(m_seq)


def _shell(actions, space):
    """调用 monitor.py 的薄壳（它现在是 matcher_registry 的包装）。"""
    import monitor
    return monitor.build_matchers(actions, space)


def test_结论等价_向量不足时不报跳过():
    """「录到一半」的模板既不报错也不算跳过——报出来只会让用户以为自己配错了。

    这条行为两份实现都一致（都是 `continue`），合并后必须保留：
    它是「静默跳过」里**刻意**的一种，与「静默失效」不同。
    """
    actions = [{"id": "s1", "name": "半截", "template_type": "sequence",
                "template_data": _tpl(vectors=_vectors("2d", 1))}]
    plan = matcher_registry.build(actions, "2d", check_joints=False)

    assert plan.skipped == []
    assert plan.seq_matchers == {}


def test_结论等价_阈值与排除维度都传到匹配器上():
    """excluded_dims 必须在构建时就生效。

    否则那些维度会成为判别维度，观测门控反过来要求脚必须在画面里，
    正好把用户要的灵活性取消掉（模板里声明 excluded_dims 的全部意义）。

    注意用**真实存在**的维度名：`validate_exclude` 对不认识的维度名是
    **报错拒绝**而不是静默忽略（这是个好设计，避免模板里写错字后
    排除悄悄失效），所以写错名字时这里看到的是模板被跳过，
    而不是「排除了一个不存在的维度」。
    """
    from backend.vision.template_matcher import feature_order
    knee_dims = [k for k in feature_order("2d") if "knee" in k]

    actions = [_seq("s1", "排除膝", threshold=5.0, excluded_dims=knee_dims)]
    plan = matcher_registry.build(actions, "2d", check_joints=False)

    assert plan.skipped == [], f"模板不该被跳过：{plan.skipped}"
    tm = plan.seq_matchers["s1"]
    assert tm.threshold == pytest.approx(5.0)
    assert set(tm.exclude) == set(knee_dims)


def test_结论等价_platform_壳仍返回二元组():
    """既有解包写法 `rule, seq = _build_matchers(...)` 必须继续可用。"""
    actions = [_rule("r1", "规则A"), _seq("s1", "序列")]
    rule, seq = platform_build(actions, "2d")

    assert isinstance(rule, list) and isinstance(seq, dict)
    assert [a["id"] for a in rule] == ["r1"]
    assert _action_ids(seq) == ["s1"]


def test_MatchPlan_可解包():
    plan = matcher_registry.build([_rule("r1", "A")], "2d", check_joints=False)
    rule, seq = plan
    assert [a["id"] for a in rule] == ["r1"]
    assert seq == {}


# --------------------------------------------------------------- 2. 已消掉的分叉

def test_分叉一_engine_mode_不再是硬编码():
    """命令行侧原先硬编码 DEFAULT_RUNNING_MODE，平台侧是参数。

    后果：平台用 IMAGE 模式跑时也能按实际模式判断，命令行不能。
    合并后两侧都走参数，默认值仍是 DEFAULT_RUNNING_MODE（行为向后兼容）。

    **注意 `template_compatible` 的 IMAGE 判据是单向的**：
    只在「模板录自 IMAGE 且当前以 VIDEO 运行」时拒绝（见其实现里的
    `tpl_mode == "image" and running.startswith("v")`）。反方向不拒绝——
    当前以 IMAGE 跑并不代表模板不能用，只是精度会降，没必要拦。
    所以这里要造的是「模板 image + 运行 video」，而不是反过来。
    """
    actions = [_seq("s1", "image 模板", engine_mode="image")]
    plan = matcher_registry.build(actions, "2d", engine_mode="video",
                                  check_joints=False)

    assert plan.skipped, "engine_mode=video 时应拒绝 IMAGE 模式录的模板"
    assert "IMAGE" in plan.skipped[0][1]


def test_分叉二_命令行也拿到了_IMAGE_模板的重录建议():
    """命令行侧原先没有这条建议，用户只知道「跳过」不知道「怎么修」。"""
    actions = [_seq("s1", "image 模板", engine_mode="image")]
    text = "\n".join(
        matcher_registry.build(actions, "2d", engine_mode="video",
                               check_joints=False).warnings())

    assert "IMAGE" in text and "重录" in text
    assert "VIDEO" in text


def test_分叉三_关节告警收进_MatchPlan():
    """规则关节告警原先在平台是独立函数、在命令行是内联，两处各写一遍。

    现在都由 MatchPlan 产出，且不再重复实现——platform 的
    `_warn_unknown_joints` 已改为消费 MatchPlan。
    """
    actions = [_rule("r1", "错关节",
                     conditions=[{"joint": "not_a_joint", "op": ">", "value": 1}])]
    plan = matcher_registry.build(actions, "2d")

    assert plan.unknown_joint_rules == [("错关节", ["not_a_joint"])]
    assert any("not_a_joint" in line for line in plan.warnings())


def test_分叉四_修复建议同时覆盖两条运行路径():
    """原先平台说「重启」、命令行说「--space」，各只对自己那半场景是对的。

    合并后不能取其中一份——否则会把另一条路径的用户指错方向。
    断言两种说法都在，且都指向 3d（模板实际是 3d 录的）。
    """
    actions = [_seq("s1", "三d模板", space="3d")]
    text = "\n".join(matcher_registry.build(actions, "2d",
                                            check_joints=False).warnings())

    assert "3d" in text
    assert "FEATURE_SPACE" in text
    assert "--space" in text, "命令行用户也需要一条能直接照做的命令"
    assert "不用重录" in text, "不说明「不用重录」，用户会去白重录一遍"


def test_分叉四_版本不符时说的是必须重录():
    """版本不符与空间不符的补救方式相反，文案不能混。

    空间不符 → 切空间即可，不用重录；版本不符 → 特征定义已变，必须重录。
    把两者说成一样，用户要么白重录、要么一直匹配不上。

    ## 这条测的是一个**真实存在的旧缺陷**

    合并前两份实现里的判据都是 `any("版本" in w ...)`，而
    `template_compatible` 对版本不符返回的文案是 **"模板为 v3，当前需 v2"**
    ——不含「版本」二字。于是这条建议**在两条路径下从来没打出来过**。
    所以这条测试在修好之前必定失败，这正是它存在的意义。
    """
    actions = [_seq("s1", "旧版本", version=FEATURE_VERSION["2d"] + 1)]
    plan = matcher_registry.build(actions, "2d", check_joints=False)
    text = "\n".join(plan.warnings())

    assert plan.skipped and "v" in plan.skipped[0][1]
    assert "必须重录" in text, (
        "版本不符必须提示重录；且它与空间不符的补救方式相反，不能漏")
    assert "不用重录" not in text, (
        "版本不符时若同时出现「不用重录」，用户会被指向错误的做法")


def test_未声明版本的旧模板也提示重录():
    """`template_compatible` 对无 version 字段的旧模板返回「未声明特征版本（旧数据）」。

    这条同样含「版本」二字，所以旧判据**碰巧**能命中；但不能因此就依赖
    那个巧合，判据要按实际文案的两种形状来写。
    """
    actions = [{"id": "s1", "name": "老数据", "template_type": "sequence",
                "template_data": {"space": "2d", "vectors": _vectors("2d")}}]
    plan = matcher_registry.build(actions, "2d", check_joints=False)
    text = "\n".join(plan.warnings())

    assert plan.skipped and "未声明特征版本" in plan.skipped[0][1]
    assert "必须重录" in text


def test_空间判据与版本判据互不误伤():
    """两条判据都以「模板为 」开头，必须各认各的。

    `_is_space_mismatch` 要求以「空间」**结尾**、`_is_version_mismatch`
    要求含「模板为 v」，所以：

    - 空间不符时只能出「不用重录」，不能出「必须重录」（否则用户白重录一遍）；
    - 版本不符时只能出「必须重录」（反向见上一条）。

    这是合并时新引入的一处判据顺序依赖，值得钉住。
    """
    space_only = [_seq("s1", "三d模板", space="3d")]
    text = "\n".join(matcher_registry.build(space_only, "2d",
                                            check_joints=False).warnings())
    assert "不用重录" in text and "必须重录" not in text

    both = [_seq("s1", "三d模板", space="3d"),
            _seq("s2", "旧版本", version=FEATURE_VERSION["2d"] + 1)]
    text2 = "\n".join(matcher_registry.build(both, "2d",
                                             check_joints=False).warnings())
    assert "不用重录" in text2 and "必须重录" in text2


# --------------------------------------------------------------- 3. 顺带修掉的口径分歧

def test_resolve_space_统一小写():
    """config.FEATURE_SPACE 可能被写成 "3D"。

    平台侧原先不做 .lower()，于是模板（一律小写）会因 "3d" != "3D"
    被**全部跳过**——从外面看只是「识别不出任何动作」，不报任何错。
    命令行侧一直有 .lower()，同一个笔误在两条路径下表现不同。
    """
    assert matcher_registry.resolve_space("3D") == "3d"
    assert matcher_registry.resolve_space("  2D ") == "2d"
    assert matcher_registry.resolve_space(None) in ("2d", "3d")


def test_resolve_space_大写配置不会把模板全跳过(monkeypatch):
    """端到端：FEATURE_SPACE=2D 时 2d 模板仍应可用。"""
    import config
    monkeypatch.setattr(config, "FEATURE_SPACE", "2D")
    space = matcher_registry.resolve_space()
    plan = matcher_registry.build([_seq("s1", "二维模板")], space,
                                  check_joints=False)

    assert plan.seq_matchers, "大写配置把模板全跳过了 —— 这正是要修的口径分歧"


def test_resolve_space_未配置时默认_2d(monkeypatch):
    import config
    monkeypatch.delattr(config, "FEATURE_SPACE", raising=False)
    assert matcher_registry.resolve_space() == "2d"


# --------------------------------------------------------------- 4. 本模块不打印

def test_build_本身不打印(capsys):
    """诊断交给调用方：服务端走日志，Web 接口当响应字段返回。

    合并前两份实现都直接 print，于是 Web 端用户永远看不到「模板被跳过」。
    把「说什么」和「怎么说」分开，是这次合并顺带解决的结构问题。
    """
    actions = [_seq("s1", "三d模板", space="3d")]
    matcher_registry.build(actions, "2d", check_joints=False)

    assert capsys.readouterr().out == ""


def test_log_可以指定级别与_logger(caplog):
    actions = [_seq("s1", "三d模板", space="3d")]
    plan = matcher_registry.build(actions, "2d", check_joints=False)

    with caplog.at_level(logging.INFO, logger="backend.vision.matcher_registry"):
        plan.log(level=logging.INFO)

    assert plan.warnings()
    assert len(caplog.records) == len(plan.warnings())
    assert all(r.levelno == logging.INFO for r in caplog.records)


# --------------------------------------------------------------- 5. 状态机动作

def _state_machine(aid, name, states=None):
    return {"id": aid, "name": name, "template_type": "state_machine",
            "template_data": {"states": states if states is not None else []}}


def test_状态机动作进_state_actions():
    """state_machine 类型不进 rule/seq，也不被静默当作空规则，而是进 state_actions。"""
    lift = [{"name": "接触", "conditions": [
        {"joint": "hand_to_torso", "op": "<=", "value": 0.6},
        {"joint": "elder_present", "op": "==", "value": 1}], "min_hold": 0.2}]
    actions = [_rule("r1", "规则"), _state_machine("sm1", "扶起", lift)]
    plan = matcher_registry.build(actions, "2d", check_joints=False)
    assert [a["id"] for a in plan.rule_actions] == ["r1"]
    assert plan.seq_matchers == {}
    assert [a["id"] for a in plan.state_actions] == ["sm1"]
    assert plan.skipped == []


def test_状态机缺_states_被跳过并说明原因():
    actions = [_state_machine("sm1", "扶起", None)]
    plan = matcher_registry.build(actions, "2d", check_joints=False)
    assert plan.state_actions == []
    assert plan.skipped and "states" in plan.skipped[0][1]


def test_状态机引用老人侧特征缺_presence_会告警():
    lift = [{"name": "发力", "conditions": [
        {"joint": "elder_trunk_lean", "op": "<=", "value": 45}], "min_hold": 0.2}]
    actions = [_state_machine("sm1", "扶起", lift)]
    plan = matcher_registry.build(actions, "2d", check_joints=False)
    assert any("elder_present" in w for w in plan.warnings())

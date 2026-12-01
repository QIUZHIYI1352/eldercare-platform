"""匹配器注册表：把「动作列表 → 规则型 + 序列型匹配器」的决策收成一份。

## 为什么必须只有一份

这段逻辑此前在**两处各写了一遍**：`monitor_session._build_matchers`（平台）
与 `monitor.py:build_matchers`（命令行）。两份曾经一致，但已经分叉出四处：

| 项 | 平台 | 命令行 |
|---|---|---|
| engine_mode | 参数（可取当前引擎的实际模式） | 硬编码 `DEFAULT_RUNNING_MODE` |
| IMAGE 模板的重录建议 | 有 | 无 |
| 规则关节告警 | 单独函数 | 内联 |
| 修复建议措辞 | 「重启」 | 「--space」 |

这类分叉的症状是这个项目最忌讳的那种：**「命令行能识别、平台里识别不出」**，
两边都跑得通、都不报错，只是结论不同，极难反查。合并成一份之后，
分叉在物理上不可能再发生。

## 顺带把措辞也统一了

两份实现里「同一个动作在两条路径下都合理、但措辞不同」的地方（尤其第 4 条），
合并时改用**同时覆盖两种运行方式**的说法，而不是取其中一份。
这样既不用维护两套文案，也不会把另一条路径的用户指错方向。

## 本模块不打印

诊断信息通过 `MatchPlan.warnings()` 交给调用方，由调用方决定怎么呈现：
服务端与 CLI 走 logging，Web 接口把它当**响应字段**返回给用户
（模板被跳过是用户必须知道的事，不能只沉在日志里）。
把「说什么」和「怎么说」分开，正是为了解决这次合并暴露出的问题。
"""
import logging

from backend.vision import interaction_features
from backend.vision.action_recognizer import unknown_joints
from backend.vision.pose_engine import PoseEngine, DEFAULT_RUNNING_MODE
from backend.vision.state_machine import validate_state_spec
from backend.vision.template_matcher import TemplateMatcher, template_compatible

logger = logging.getLogger(__name__)

# 修复建议里出现的措辞：两条运行路径都要能对得上号。
# 统一后不再区分「平台说重启 / 命令行说加参数」——两份文案各自只对一半的场景是对的。
_ADVICE_FIX_SPACE = ("这些模板是用 {other} 空间录的，**不用重录**："
                     "把 FEATURE_SPACE 切成 {other} 再跑即可"
                     "（容器/服务端重启生效；命令行也可用 --space {other}）。")
_ADVICE_RE_RECORD_VERSION = "    版本不符说明特征定义已变，这类必须重录。"
_ADVICE_RE_RECORD_IMAGE = ("    建议改用 VIDEO 模式重录：IMAGE 模板可能含失稳向量，"
                          "会永久拉偏 DTW。")


def _is_space_mismatch(why):
    """「模板为 2d 空间」这类——空间不符，切空间即可，不用重录。"""
    return why.startswith("模板为 ") and why.endswith("空间")


def _is_version_mismatch(why):
    """「模板为 v3，当前需 v2」这类——特征定义已变，必须重录。

    ## 判据为什么不是 `"版本" in why`

    旧的两份实现都写成 `any("版本" in w for ...)`，而 `template_compatible`
    对版本不符返回的文案是 **"模板为 v3，当前需 v2"**——里面**没有「版本」二字**。
    于是这条建议在两条路径下**从来没有打出来过**：用户只看到「跳过」，
    从来不知道这类必须重录，而它与空间不符的补救方式恰好相反
    （空间不符不该重录、版本不符只能重录）。

    现在按**实际文案的稳定形状**判定：`"模板为 v"` 或 `"未声明特征版本"`。
    两者都是 template_compatible 里写死的字面量。
    注意必须排在空间判据之后用——`"模板为 2d 空间"` 也以 `"模板为 "` 开头。
    """
    return ("模板为 v" in why) or ("未声明特征版本" in why)


def _is_image_mode(why):
    """「模板录自 IMAGE 模式（含失稳帧），请用 VIDEO 模式重录」。"""
    return "IMAGE" in why


class MatchPlan:
    """一次构建的产物。

    `skipped` 刻意保留下来：调用方需要它来告诉用户「哪些模板没被用上、为什么」。
    只返回 rule/seq 的话，跳过这件事就只剩日志里一行字，
    Web 端用户永远看不到——那正是本模块合并前两份实现的共同缺陷。
    """

    def __init__(self, rule_actions, seq_matchers, skipped, space,
                 engine_mode, valid_joints=None, state_actions=None):
        self.rule_actions = rule_actions
        self.seq_matchers = seq_matchers
        self.skipped = skipped
        self.space = space
        self.engine_mode = engine_mode
        self.valid_joints = valid_joints
        # 状态机动作（template_type="state_machine"）：{id, name, states}。
        # 用关键字/末位参数传入，保持前 6 个位置参数的既有调用不变。
        self.state_actions = state_actions or []

    def __iter__(self):
        """让 `rule, seq = plan` 这种既有解包写法继续可用。"""
        return iter((self.rule_actions, self.seq_matchers))

    @property
    def unknown_joint_rules(self):
        """引用了不存在关节名的规则型动作 → [(名称, [缺失关节...])]。

        这类动作的条件恒为 False：既不报错也不命中，是纯粹的静默失效。
        因此在构建阶段就取出来，由调用方高声说出来。
        """
        if not self.valid_joints:
            return []
        bad = []
        for a in self.rule_actions:
            miss = unknown_joints(a.get("conditions"), self.valid_joints)
            if miss:
                bad.append((a.get("name") or a.get("id"), miss))
        return bad

    def warnings(self):
        """返回应展示给用户的提示行（纯文本，不含级别）。

        刻意不在这里挑级别：同一个集合在服务端该按 warning 记录、
        在 Web 响应里该是普通提示。级别属于「怎么说」，由调用方决定。
        """
        out = []
        if self.skipped:
            # 最常见的两种情况给出**具体动作**，而不是笼统一句「需重新录制」——
            # 用户刚按 3d 录完模板、平台却仍以 2d 默认启动时，其实不需要重录。
            out.append(f"  [模板跳过] 以下序列模板在当前环境下不可用"
                       f"（特征空间 FEATURE_SPACE={self.space}，"
                       f"推理模式 {self.engine_mode}）：")
            for name, why in self.skipped:
                out.append(f"    - {name}（{why}）")
            if any(_is_space_mismatch(w) for _n, w in self.skipped):
                other = "2d" if self.space == "3d" else "3d"
                out.append("    " + _ADVICE_FIX_SPACE.format(other=other))
            if any(_is_version_mismatch(w) for _n, w in self.skipped):
                out.append(_ADVICE_RE_RECORD_VERSION)
            if any(_is_image_mode(w) for _n, w in self.skipped):
                out.append(_ADVICE_RE_RECORD_IMAGE)
        bad = self.unknown_joint_rules
        if bad:
            out.append("  [规则告警] 以下动作引用了不存在的关节名，"
                       "条件将恒不成立（不会被识别）：")
            for name, miss in bad:
                out.append(f"    - {name}：{', '.join(miss)}")
            out.append(f"    可用关节名：{', '.join(sorted(self.valid_joints))}")
        for a in self.state_actions:
            warns = validate_state_spec(
                a.get("states") or [], self.valid_joints,
                interaction_features.ELDER_SIDE_KEYS)
            if warns:
                out.append(f"  [状态机告警] 「{a.get('name') or a.get('id')}」：")
                out.extend(f"    - {w}" for w in warns)
        return out

    def log(self, logger_=None, level=logging.WARNING):
        """把提示打到日志（服务端与 CLI 的默认呈现方式）。"""
        lg = logger_ or logger
        for line in self.warnings():
            lg.log(level, "%s", line)
        return self


def resolve_space(space=None):
    """把特征空间参数规范化成小写，未指定时取 config.FEATURE_SPACE。

    **必须只有这一份实现**：模板里的 space 一律是小写（录制侧会
    `.strip().lower()`），而 config.FEATURE_SPACE 默认是 `"2d"`。
    平台侧原先直接 `getattr(config, "FEATURE_SPACE", "2d")` 不做规范化——
    如果有人把环境变量写成 `FEATURE_SPACE=3D`，模板就会因为
    `"3d" != "3D"` 被**全部跳过**，从外面看只是「识别不出任何动作」。
    CLI 侧一直有 `.lower()`，所以同一个笔误在两条路径下表现不同，
    这正是要靠合并消掉的那类分叉。

    本函数用**延迟导入** config：monitor.py 等入口会把它加进 sys.path，
    模块导入期就去取 config 会踩到路径还没就绪的时序问题。
    """
    if space is None:
        import config
        space = getattr(config, "FEATURE_SPACE", None)
    return (space or "2d").strip().lower()


def _valid_joint_names():
    """可用关节名集合。

    规则型动作的 conditions 现在**混合了 2D 与 3D 关节名**：角度类动作
    （下蹲/弯腰/站立）用 3D 机位无关名（l_knee_angle、trunk_vs_leg_angle…），
    手部/距离类动作仍用 2D 名（hand_height_left、hands_distance…）。
    因此这里要把两个空间的特征键**并集**起来，否则 3D 名会被误报成
    「不存在的关节名」（静默失效告警误伤）。
    用一个"标准人形"取两遍特征（2D 与 3D），键的并集即全部可用关节名。
    失败时返回 None（调用方据此跳过这项检查）——不能因为算不出参考特征
    就让整个匹配器构建失败，那是把可选的诊断变成了硬依赖。
    """
    try:
        names = set(PoseEngine.compute_features([(0.5, 0.5, 1.0)] * 33).keys())
        names |= set(PoseEngine.compute_features_3d(
            [(0.0, 0.0, 0.0)] * 33).keys())
        # 双人交互特征（手到老人躯干距离、老人躯干角等）也纳入可用关节名，
        # 否则状态机/规则引用它们会被误报成「不存在的关节名」。
        names |= set(interaction_features.FEATURE_NAMES)
        return names
    except Exception:
        logger.debug("取可用关节名失败，跳过规则关节名检查", exc_info=True)
        return None


def _parse_states(action):
    """把状态机动作的 template_data.states 规范成 [{name, conditions, min_hold}]。

    对非 dict 的状态或缺失字段做保守丢弃/回填（min_hold 缺省 0），
    由 `validate_state_spec` 在构建期把「写错就静默失效」的问题喊出来。
    """
    td = action.get("template_data") or {}
    if not isinstance(td, dict):
        return []
    raw = td.get("states") or []
    out = []
    for s in raw:
        if not isinstance(s, dict):
            continue
        out.append({
            "name": s.get("name") or "状态",
            "conditions": s.get("conditions") or [],
            "min_hold": float(s.get("min_hold") or 0.0),
        })
    return out


def build(actions, space, engine_mode=DEFAULT_RUNNING_MODE, check_joints=True):
    """构建匹配器，返回 MatchPlan。

    space: 当前特征空间（"2d" / "3d"）。调用方负责规范化
           （见 `resolve_space`）——本函数不做，避免两处各写一遍口径。
    engine_mode: 当前运行时的推理模式。默认取运行模式默认值；
           平台可传当前引擎的**实际**模式（VIDEO 初始化失败会退回 IMAGE），
           这样才能正确拒绝「用 IMAGE 录的模板」。
    check_joints: 是否顺带做「规则引用了不存在的关节名」检查。

    特征空间或**特征版本**不符的模板会被**跳过**而不是拿去硬匹配——同一空间内
    特征语义变更后，旧模板存的向量含义已经变了；宁可不报警，也不能用它凑出一个
    匹配结果（那等于误报）。
    注意：必须同时比对 space 与 version，只比 space 挡不住语义变更。
    """
    rule, seq, skipped, state = [], {}, [], []
    for a in actions:
        if a.get("template_type") == "sequence":
            td = a.get("template_data") or {}
            vectors = td.get("vectors") or []
            # 少于 2 个向量构不成序列：既不报错也不算跳过——
            # 这是"录到一半"的模板，报出来只会让用户以为自己配错了。
            if len(vectors) < 2:
                continue
            ok, why = template_compatible(td, space, engine_mode)
            if not ok:
                skipped.append((a.get("name") or a.get("id"), why))
                continue
            try:
                th = float(td.get("threshold") or 0) or None
                # excluded_dims：模板声明"这个动作不使用哪些维度"（例如脚不在画面里时
                # 排除踝相关量）。必须在这里就生效，否则那些维度会成为判别维度，
                # 观测门控就会反过来要求脚必须在画面里 —— 正好把用户要的灵活性取消掉。
                seq[a["id"]] = TemplateMatcher(
                    vectors, threshold=th, space=space,
                    exclude=td.get("excluded_dims") or ())
            except ValueError as e:
                skipped.append((a.get("name") or a.get("id"), str(e)))
        elif a.get("template_type") == "state_machine":
            states = _parse_states(a)
            if not states:
                skipped.append((a.get("name") or a.get("id"),
                                "状态机缺少 states 定义"))
                continue
            state.append({"id": a["id"], "name": a.get("name") or a["id"],
                          "states": states})
        else:
            rule.append(a)
    return MatchPlan(rule, seq, skipped, space, engine_mode,
                     _valid_joint_names() if check_joints else None,
                     state_actions=state)

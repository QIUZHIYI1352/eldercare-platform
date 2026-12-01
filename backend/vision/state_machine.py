"""状态机动作识别器：把「过程性动作」拆成有序状态序列，逐状态推进后判定完成。

与 `rule`（瞬时阈值）和 `sequence`（DTW 模板）并列的第三种动作模板，
target：扶起 / 协助转移 / 翻身 这类「由若干阶段组成」的动作。

## 与另外两种的关系

- rule：单帧阈值 + 持续时长，表达不了「先靠近、再接触、再发力」的过程；
- sequence：DTW 距离，能表达过程但需要整段模板，且对「相似但非该动作」的
  负样本区分依赖阈值标定；
- state_machine：把专家判定标准里的「操作要领」直接落成有序状态，每个状态
  带进入条件 + 最小持续，最后一个状态达成才判完成。

## 为什么能从结构上消除「扶起」误报

中间状态可以引用「老人侧」特征（如 `elder_trunk_lean`）。于是「扶起」只有在
老人真的被抬起来（躯干接近直立）之后才会走到最后一个状态 —— 单人弯腰永远
到不了「坐起」状态，误报在结构上被排除，而不是靠调阈值硬压。

## 中断容差与回退

- 状态内的短暂中断（`GAP_TOL` 内）保留计时，中断帧不算达成（治漏报，
  与 ActionRecognizer 同一思想）；
- 中断超过 `reset_after` 才回退到状态 0（防「半途放弃后又凑数」的误报）；
- 达成最后一个状态后 emit 一次 action id，随即重置（可再次识别），
  两次 emit 之间受 `cooldown` 约束（与 TemplateMatcher 的冷却一致）。
"""

import time

import config

from backend.vision.action_recognizer import evaluate_conditions

GAP_TOL = float(getattr(config, "HOLD_GAP_TOL", 0.4))
RESET_AFTER = float(getattr(config, "STATE_RESET_AFTER", 2.0))
COOLDOWN = float(getattr(config, "STATE_COOLDOWN", 2.0))


def validate_state_spec(states, valid_joints=None, elder_side_keys=()):
    """校验一条状态机规格，返回警告字符串列表（空列表 = 没问题）。

    与 `matcher_registry` 的 unknown_joints 同目的：把「写错就静默失效」的
    规格问题在构建期喊出来，而不是运行时既不错也不中。检查三件事：

    1. 每个状态有非空 `conditions` 和数值 `min_hold`；
    2. 条件里引用的关节名在 `valid_joints` 里（不存在则条件恒 False）；
    3. 引用了「老人侧」特征却没用 `elder_present == 1` 把关 —— 这会让单人
       弯腰在缺失哨兵上误判（见 interaction_features 模块文档）。
    """
    from backend.vision.action_recognizer import unknown_joints

    warnings = []
    valid = valid_joints or set()
    for i, st in enumerate(states):
        name = st.get("name") or f"状态{i + 1}"
        conds = st.get("conditions") or []
        if not conds:
            warnings.append(f"{name}：未声明 conditions，该状态恒不满足")
        unknown = unknown_joints(conds, valid)
        if unknown:
            warnings.append(f"{name}：引用不存在的关节名 {', '.join(unknown)}")
        for key in elder_side_keys:
            if any(c.get("joint") == key for c in conds):
                has_presence = any(
                    c.get("joint") == "elder_present"
                    and (c.get("op") in ("==", ">="))
                    and float(c.get("value", 0)) >= 1.0
                    for c in conds)
                if not has_presence:
                    warnings.append(
                        f"{name}：引用了老人侧特征「{key}」却未用 "
                        f"elder_present==1 把关（单人画面会误判）")
    return warnings


class StateMachineRecognizer:
    """对连续帧特征做有序状态机推进，返回达成的 action id 列表。"""

    def __init__(self, gap_tol=None, reset_after=None, cooldown=None):
        self.gap_tol = GAP_TOL if gap_tol is None else float(gap_tol)
        self.reset_after = RESET_AFTER if reset_after is None else float(reset_after)
        self.cooldown = COOLDOWN if cooldown is None else float(cooldown)
        # action_id -> {idx, hold_start, gap_start, last_emit}
        self._state = {}

    def reset(self):
        self._state = {}

    def state_of(self, aid):
        """当前状态索引与名称（供可观测性：日志/前端）。无记录返回 None。"""
        st = self._state.get(aid)
        if not st:
            return None
        return {"idx": st["idx"], "name": st.get("name")}

    def update(self, features, state_actions, now_ts=None):
        """输入一帧特征与全部状态机动作，返回本帧「达成」的 action id 列表。

        state_actions: [{id, name, states}]，states 为有序
        [{name, conditions, min_hold}]（conditions 与 rule 型同形）。
        """
        now = now_ts if now_ts is not None else time.time()
        done = []
        for act in state_actions:
            aid = act["id"]
            states = act.get("states") or []
            if not states:
                continue
            st = self._state.setdefault(aid, {
                "idx": 0, "hold_start": None, "gap_start": None,
                "last_emit": float("-inf"),
            })
            cur = states[st["idx"]]
            satisfied = evaluate_conditions(features, cur.get("conditions") or [])
            if satisfied:
                interrupted = (st["gap_start"] is not None
                               and (now - st["gap_start"]) > self.gap_tol)
                if interrupted or st["hold_start"] is None:
                    st["hold_start"] = now
                st["gap_start"] = None
                # min_hold 判定加 1e-6 容差：`now - hold_start` 由两个时间戳相减，
                # 浮点累加会带来 ~1e-16 漂移，恰在边界上会差一帧到不了（实测
                # dt=0.1、min_hold=0.2 时 1.1-0.9=0.19999999999999996 < 0.2）。
                if (now - st["hold_start"]) >= float(cur.get("min_hold") or 0.0) - 1e-6:
                    st["idx"] += 1
                    st["hold_start"] = None
                    if st["idx"] >= len(states):
                        if (now - st["last_emit"]) >= self.cooldown:
                            done.append(aid)
                            st["last_emit"] = now
                        st["idx"] = 0
            else:
                if st["gap_start"] is None:
                    st["gap_start"] = now
                if (now - st["gap_start"]) > self.reset_after:
                    st["idx"] = 0
                    st["hold_start"] = None
                    st["gap_start"] = None
            st["name"] = states[min(st["idx"], len(states) - 1)].get("name")
        return done

"""三师教学模板与可回放的实训状态。所有时间均由服务端提供。"""
from typing import Literal, Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Code = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")]


class Step(BaseModel):
    code: Code
    title: Text
    tag: Text
    seconds: int = Field(ge=5, le=3600)
    requires: list[Code] = Field(default_factory=list, max_length=20)
    nodes: list[Text] = Field(min_length=1, max_length=8)
    signal: Literal["manual", "wash", "lift", "hands", "mouth", "roll"] = "manual"


class Lesson(BaseModel):
    track: Literal["长期护理员", "养老护理员", "养老服务师"]
    title: Text
    goal: Text
    tolerance: int = Field(default=10, ge=0, le=300)
    steps: list[Step] = Field(min_length=2, max_length=20)

    @model_validator(mode="after")
    def ordered(self):
        seen = set()
        for s in self.steps:
            if s.code in seen or not set(s.requires) <= seen:
                raise ValueError("编号应唯一，前置步骤必须排在当前步骤之前")
            if len(set(s.nodes)) != len(s.nodes) or len(set(s.requires)) != len(s.requires):
                raise ValueError("关键节点或前置步骤重复")
            seen.add(s.code)
        return self


def lesson(key, track, title, goal, rows):
    steps = []
    for n, (name, tag, seconds, nodes, *signal) in enumerate(rows, 1):
        steps.append(Step(code=f"S{n}", title=name, tag=tag, seconds=seconds,
                          requires=[f"S{n-1}"] if n > 1 else [], nodes=nodes.split("、"),
                          signal=signal[0] if signal else "manual"))
    return dict(id=key, class_id="", **Lesson(track=track, title=title, goal=goal, steps=steps).model_dump())


CARE, AID, PLAN = "长期护理员", "养老护理员", "养老服务师"
CATALOG = [
    lesson("meal", CARE, "协助进食", "分辨真实扶起与短暂俯身，核对互动证据", [
        ("准备与洗手", "准备", 60, "核对模拟任务、展示手卫生过程", "wash"),
        ("协助坐起", "双人配合", 90, "展示支撑位置、模拟对象体位改变、结束姿态稳定", "lift"),
        ("餐具交接", "物品", 60, "展示餐具、确认交接", "hands"),
        ("模拟协助进食", "互动", 120, "展示协助过程、观察模拟反馈", "mouth"),
        ("整理与报告", "记录", 60, "整理用物、口述观察结果")]),
    lesson("turn", CARE, "翻身护理", "在模型上展示配合过程和前后体位差异", [
        ("场景核对", "准备", 60, "核对任务卡、确认实训模型"),
        ("沟通与分工", "沟通", 45, "说明意图、确认协作分工"),
        ("模拟翻身", "体位", 90, "展示起始姿势、展示协作过程、核对结束姿势", "roll"),
        ("观察记录", "记录", 45, "描述前后变化、记录反馈")]),
    lesson("tube", CARE, "鼻饲管喂养模拟", "仅用模型和校内教案演练流程核对", [
        ("准备与洗手", "准备", 60, "确认仅使用模型、展示手卫生过程", "wash"),
        ("核对情境卡", "核对", 60, "复述模拟任务、请教师确认前提条件"),
        ("模型演示", "操作", 150, "按校内教案演示、说明暂停情境"),
        ("交接复盘", "交接", 60, "汇报观察项、整理教学用物")]),
    lesson("rehab", AID, "康复辅助", "按案例目标说明协作和反馈", [
        ("阅读任务卡", "评估", 60, "复述活动目标、明确模拟限制"),
        ("分工与准备", "准备", 60, "说明角色、检查教学器材"),
        ("辅助活动演示", "协作", 120, "展示协作过程、询问模拟感受"),
        ("回顾目标", "反馈", 60, "对比任务目标、记录反馈")]),
    lesson("pressure", AID, "血压监测模拟", "使用模拟读数完成观察与记录", [
        ("确认任务", "准备", 45, "确认模拟对象、说明任务"),
        ("设备准备", "设备", 60, "检查教学设备、确认演示模式"),
        ("模拟测量", "观察", 90, "按教案展示过程、读取示例数值"),
        ("记录与汇报", "记录", 60, "标注时间和单位、复述模拟读数")]),
    lesson("emergency", AID, "应急响应演练", "通过情境卡完成分工、报告与交接", [
        ("辨识事件", "观察", 30, "描述模拟情境、指出风险项"),
        ("模拟呼叫", "沟通", 30, "使用模拟通道、说明地点和事件"),
        ("团队配合", "分工", 60, "复述演练分工、按教案演示响应"),
        ("交接复盘", "交接", 60, "汇报事件时间线、提出改进点")]),
    lesson("plan", PLAN, "个案服务方案设计", "为虚构案例填写从需求到复评的完整方案", [
        ("需求评估", "评估", 180, "生活能力、心理及社会支持、环境与风险"),
        ("设定目标", "目标", 120, "优先需求、可观察的目标"),
        ("安排服务", "计划", 180, "服务内容、责任分工、执行频次"),
        ("跟踪评估", "复评", 120, "评价指标、复评时间、调整依据")]),
    lesson("quality", PLAN, "服务质量评估", "核对评估维度、证据与整改责任", [
        ("界定范围", "范围", 90, "服务场景、评估对象"),
        ("设计指标", "指标", 150, "过程指标、结果指标、满意度指标"),
        ("查验证据", "核验", 120, "材料来源、差异说明"),
        ("形成改进计划", "改进", 120, "改进措施、负责岗位、复查节点")]),
]


def pending(run):
    return [s for s in run["lesson"]["steps"] if s["code"] not in run["answers"]]


def log(run, now, kind, note, **extra):
    run["history"].append(dict(at=now, kind=kind, note=note, **extra))


def alert(run, now, code, kind, note):
    key = kind + "/" + code
    if key not in run["alerts"]:
        run["alerts"][key] = dict(at=now, code=code, kind=kind, note=note)
        log(run, now, kind, note, code=code)


def tick(run, now):
    todo = pending(run)
    if run["status"] == "active" and todo:
        step = todo[0]
        limit = step["seconds"] + run["lesson"]["tolerance"]
        if now - run["since"] > limit:
            alert(run, run["since"] + limit + 1, step["code"], "超时", step["title"] + " 超出参考时长")


def submit_step(run, now, code, values):
    todo = pending(run)
    step = next((s for s in todo if s["code"] == code), None)
    if not step:
        raise ValueError("步骤不存在或已提交")
    missing = [s for s in todo if s["code"] in step["requires"]]
    if missing:
        for s in missing:
            alert(run, now, s["code"], "漏项", "尚未提交 " + s["title"])
        alert(run, now, code, "顺序", "须先完成 " + "、".join(s["title"] for s in missing))
        return
    clean = [v.strip() for v in values]
    plan = run["lesson"]["track"] == PLAN
    if len(clean) != len(step["nodes"]) or any(not v if plan else v != "已核对" for v in clean):
        alert(run, now, code, "缺项", step["title"] + " 关键节点未填全")
        return
    run["answers"][code] = clean
    log(run, now, "自查", step["title"], code=code, values=clean)
    run["alerts"] = {k: a for k, a in run["alerts"].items() if a["code"] != code}
    if step == todo[0]:
        run["since"] = now
    if not pending(run):
        run["status"] = "submitted" if run["class_id"] else "practice"
        log(run, now, "提交", "等待教师核验" if run["class_id"] else "自主练习结束，无教师评分")


def feedback(run, now, decision, code, note):
    if decision == "pass":
        if run["status"] != "submitted":
            raise ValueError("仅可通过完整提交的记录")
        if any("evidence" in h and "judgment" not in h for h in run["history"]):
            raise ValueError("请先逐条复核视觉候选，无法确认的线索可排除并注明原因")
        run["status"] = "approved"
        log(run, now, "教师通过", note)
    elif decision == "redo":
        if run["status"] != "submitted" or code not in run["answers"]:
            raise ValueError("请选择已提交的步骤")
        affected = {code}
        for s in run["lesson"]["steps"]:
            if affected.intersection(s["requires"]):
                affected.add(s["code"])
        for key in affected:
            run["answers"].pop(key)
        run.update(status="active", since=now)
        alert(run, now, code, "退回", note)
    else:
        log(run, now, "教师指导", note, code=code)

def check_candidate(run, now, codes, mode, seen):
    """只比较同一段视频中可观察的依赖。遮挡或开拍过晚时提示核对，不判漏做。"""
    if len(codes) != 1 or codes[0] in run["answers"]:
        return
    mapping = {s["code"]: s for s in run["lesson"]["steps"]}
    previous = {c for i in seen.values() for c in run["history"][i]["codes"]
                if len(run["history"][i]["codes"]) == 1}
    required = [c for c in mapping[codes[0]]["requires"]
                if mapping[c]["signal"] != "manual" and c not in run["answers"] and c not in previous]
    if required:
        alert(run, now, codes[0], "顺序待核", ("视频" if mode == "file" else "相机") +
              "中未先观察到 " + "、".join(required) + "，请核对遮挡或片段起点")


def judge(run, now, index, code, action, note):
    if not 0 <= index < len(run["history"]):
        raise ValueError("候选不存在")
    item = run["history"][index]
    if "evidence" not in item or code not in item["codes"]:
        raise ValueError("请核对候选与步骤对应关系")
    label = "符合" if action == "accept" else "排除"
    item["judgment"] = {"result": label, "code": code, "note": note}
    log(run, now, "教师" + label, note, code=code, event=index)

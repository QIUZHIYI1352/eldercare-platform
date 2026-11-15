"""护理员动作比对：锁定深色护理员 + 读数据库标准动作库判定 + 步骤分类 + 落库。

针对「协助老年人进食护理操作」这类双人视频：识别引擎默认是单人检测，
会把坐床上的被照护者抓成目标；本脚本用 num_poses=2 同时检测两人，
再按躯干颜色锁定深色衣服的护理员。

动作判定**读数据库标准动作库**（backend.schemas / actions 表），不本地硬编码
阈值——标准库改了，脚本自动跟上，避免「脚本一套、库里一套」的分裂。

用法：
    python caregiver_compare.py --video 视频路径 [--process 流程名] [--every N]
"""
import argparse
import sys
import time

import cv2

sys.path.insert(0, ".")
from backend import database as db
from backend.repositories import actions as actions_repo
from backend.repositories import monitoring_records as records_repo
from backend.repositories import processes as processes_repo
from backend.vision.pose_engine import PoseEngine
from backend.vision.action_recognizer import ActionRecognizer
from backend.vision.assessment import classify_steps
from backend.vision import feature_guard

SL, SR, HL, HR = 11, 12, 23, 24
DARK_THRESHOLD = 80  # 躯干亮度低于此值视为深色护理员


def torso_brightness(frame, pts):
    """圈定躯干矩形，取平均亮度（越深越低）。"""
    h, w = frame.shape[:2]
    xs = [pts[SL][0], pts[SR][0], pts[HL][0], pts[HR][0]]
    ys = [pts[SL][1], pts[SR][1], pts[HL][1], pts[HR][1]]
    x0, x1 = max(0, int(min(xs) * w)), min(w, int(max(xs) * w))
    y0, y1 = max(0, int(min(ys) * h)), min(h, int(max(ys) * h))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    return float(frame[y0:y1, x0:x1].reshape(-1, 3).mean())


def pick_caregiver(frame, poses):
    """从多姿态里选躯干颜色最深的（护理员）；没深色人则返回索引（None 表示无）。"""
    best, best_b = None, 1e9
    for i, (pts2d, _pts3d) in enumerate(poses):
        b = torso_brightness(frame, pts2d)
        if b is not None and b < best_b:
            best_b = b
            best = i
    return best if (best is not None and best_b < DARK_THRESHOLD) else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--process", default="协助老年人进食护理操作")
    ap.add_argument("--every", type=int, default=2, help="每 N 帧处理 1 帧")
    args = ap.parse_args()

    db.init_db()
    procs = processes_repo.list_all()
    proc = next((p for p in procs if args.process in p["name"]), None)
    if not proc:
        print(f"未找到流程: {args.process}")
        return
    steps = proc["steps"]
    step_actions = [s["action_id"] for s in steps]

    # 读数据库标准动作库的真实判定条件（不本地硬编码阈值）
    templates = []
    for aid in dict.fromkeys(step_actions):  # 去重保序
        act = actions_repo.get(aid)
        if act:
            templates.append({"id": act["id"], "name": act["name"],
                              "conditions": act["conditions"],
                              "duration": act.get("duration") or 0.5})
    if not templates:
        print("流程没有可判定的动作（steps 均未绑定 action），退出")
        return

    print(f"流程: {proc['name']} ({len(steps)} 步)")
    for s in steps:
        aname = next((a["name"] for a in templates
                      if a["id"] == s["action_id"]), "?")
        print(f"  {s['order']}. {s['name']} -> {aname}")

    engine = PoseEngine(fps=30, num_poses=2, min_detection=0.3, min_presence=0.3)
    recognizer = ActionRecognizer()
    cap = cv2.VideoCapture(args.video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    guard = feature_guard.FeatureGuard(fps=fps)

    active_prev = set()
    event_start = {}
    events = []
    n_frames = 0
    n_locked = 0
    n_gated = 0
    t0 = time.time()
    fidx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if fidx % args.every != 0:
            fidx += 1
            continue
        n_frames += 1
        t = fidx / fps
        poses = engine.detect_all(frame)
        idx = pick_caregiver(frame, poses)
        if idx is None:
            # 没锁定护理员（不在画面/被遮挡）：保持上一帧状态，避免动作碎片化
            now_active = active_prev
        else:
            n_locked += 1
            pts2d, pts3d = poses[idx]
            # 规则关节名混合 3D（角度类）与 2D（手部/距离类），合并两套特征
            f3d = PoseEngine.compute_features_3d(pts3d) if pts3d else {}
            f2d = PoseEngine.compute_features(pts2d)
            f = dict(f3d)
            f.update(f2d)
            gate_ok, _why, bad = guard.check(f2d, t)
            if gate_ok:
                now_active = set(recognizer.update(f, templates, now_ts=t))
            else:
                # 失稳帧（如 trunk 从 0 突跳 175°）跳过规则判定，宁可不报别误报
                n_gated += 1
                now_active = active_prev
        # 边沿检测聚合成事件
        for aid in now_active - active_prev:
            event_start[aid] = t
        for aid in active_prev - now_active:
            if aid in event_start:
                events.append({"action_id": aid,
                               "start_ts": event_start.pop(aid), "end_ts": t})
        active_prev = now_active
        fidx += 1
        if n_frames % 400 == 0:
            print(f"... 处理到 {t:.0f}s, 已锁定护理员 {n_locked}/{n_frames}",
                  flush=True)

    t_end = fidx / fps
    for aid in active_prev:
        if aid in event_start:
            events.append({"action_id": aid, "start_ts": event_start.pop(aid),
                           "end_ts": t_end})

    cap.release()
    engine.close()

    print(f"\n处理 {n_frames} 帧（每 {args.every} 帧取 1），锁定护理员 "
          f"{n_locked} 帧 ({100 * n_locked / max(n_frames, 1):.0f}%)，"
          f"失稳门控拦下 {n_gated} 帧，耗时 {time.time() - t0:.0f}s")

    # 同一动作间隔 < 1s 的事件合并（抖动去重）
    events.sort(key=lambda e: e["start_ts"])
    merged = []
    for e in events:
        if merged and merged[-1]["action_id"] == e["action_id"] \
           and e["start_ts"] - merged[-1]["end_ts"] < 1.0:
            merged[-1]["end_ts"] = e["end_ts"]
        else:
            merged.append(dict(e))
    events = merged

    name_map = {a["id"]: a["name"] for a in templates}
    print("\n=== 识别到的事件（按时间）===")
    for e in events:
        print(f"  {e['start_ts']:6.1f}s ~ {e['end_ts']:6.1f}s  "
              f"{name_map.get(e['action_id'], e['action_id'])}")

    # 步骤分类（贪心 + 占用标记，能区分「重复动作的缺次/乱序」）
    outcomes = classify_steps(step_actions,
                              [{"action_id": e["action_id"]} for e in events])
    print("\n=== 步骤比对结果 ===")
    completed, missed = [], []
    for s, o in zip(steps, outcomes):
        res = o["result"]
        tag = {"matched": "✓完成", "order_error": "✗顺序错", "missed": "✗遗漏"}[res]
        print(f"  {s['order']}. {s['name']}: {tag}")
        (completed if res == "matched" else missed).append(s["order"])
    score = round(len(completed) / len(steps) * 100, 1)
    print(f"\n完成 {len(completed)}/{len(steps)} 步，得分 {score}%")

    # 落库（monitoring_records，后台「监控记录」页可见）
    rid = db.gen_id("mon")
    records_repo.start(rid, device_id=args.video, process_id=proc["id"],
                       user_id="", started_at=int(time.time()) - int(t_end))
    records_repo.finish(rid, ended_at=int(time.time()),
                        detected_actions=[e["action_id"] for e in events],
                        missed_steps=missed, completed_steps=completed)
    print(f"\n监控记录已保存: {rid}")


if __name__ == "__main__":
    main()

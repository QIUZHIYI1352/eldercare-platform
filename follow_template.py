"""示范视频 -> 流程级姿态序列模板（「跟练参照」的标准）。

读一段示范视频，锁定深色衣服的护理员，逐帧提取**机位无关的 3D 姿态特征**，
存成 (T, D) 序列模板。学员跟练时，摄像头实时姿态与这条序列做连续对齐比对，
达到「照着示范视频做、系统实时告诉你做得像不像」的参照效果。

为什么用 3D 特征：示范视频与学员摄像头机位几乎不可能一致，而 2D 图像空间
特征对机位/宽高比/人在画面中的大小都敏感（换机位就系统性失配）。3D 由
pose_world_landmarks 算出，机位无关，正是本工程「多机位共用模板」的方案。

用法：
    python follow_template.py --video 示范视频.mp4 --name "协助老年人进食护理操作"
    python follow_template.py --video 1.mp4 --name "..." --every 1 --process 流程名
"""
import argparse
import os
import shutil
import sys
import time

import cv2

sys.path.insert(0, ".")
from backend import database as db
from backend.repositories import follow_templates as follow_repo
from backend.repositories import processes as processes_repo
from backend.vision.pose_engine import PoseEngine
from backend.vision.hand_engine import HandEngine
from backend.vision.person_lock import pick_caregiver_index
from backend.vision.template_matcher import (FEATURE_VERSION, SPACE_3D,
                                             features_to_vector, fill_hand_missing)
from backend.vision import feature_guard

SPACE = SPACE_3D  # 机位无关，示范视频与摄像头不同机位也能比对


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, help="示范视频路径")
    ap.add_argument("--name", default="协助老年人进食护理操作", help="模板名称")
    ap.add_argument("--process", default="", help="关联的流程名（默认等于 name）")
    ap.add_argument("--every", type=int, default=1, help="每 N 帧取 1 帧")
    args = ap.parse_args()

    db.init_db()

    # 关联流程（可选）
    process_id = ""
    proc = next((p for p in processes_repo.list_all()
                 if (args.process or args.name) in p["name"]), None)
    if proc:
        process_id = proc["id"]
        print(f"关联流程: {proc['name']}")

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        print(f"无法打开视频: {args.video}")
        return
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    engine = PoseEngine(fps=fps, num_poses=2, min_detection=0.3, min_presence=0.3)
    hand_engine = HandEngine()
    guard = feature_guard.FeatureGuard(fps=fps)

    vectors, ts = [], []
    n_frames = n_locked = n_world = n_gated = 0
    n_hand_l = n_hand_r = 0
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
        idx = pick_caregiver_index(frame, poses)
        if idx is None:
            fidx += 1
            continue
        n_locked += 1
        pts2d, pts3d = poses[idx]
        hands_list = hand_engine.detect_for_poses(
            frame, [poses[idx]], ts_ms=int(t * 1000))
        hands = hands_list[0] if hands_list else {"left": None, "right": None}
        if hands.get("left"):
            n_hand_l += 1
        if hands.get("right"):
            n_hand_r += 1
        if not pts3d:
            n_world += 1
            fidx += 1
            continue
        feats = PoseEngine.compute_features_3d(pts3d, hands=hands, pts2d=pts2d)
        gate_ok, _why, bad = guard.check(feats, t)
        if not gate_ok:
            n_gated += 1
            feats = guard.repair(feats, bad)
        vectors.append(features_to_vector(feats, SPACE).tolist())
        ts.append(round(t, 3))
        fidx += 1
        if n_frames % 400 == 0:
            print(f"... 处理到 {t:.0f}s, 已锁定护理员 {n_locked}/{n_frames}",
                  flush=True)

    cap.release()
    engine.close()
    hand_engine.close()
    duration = fidx / fps if fps else 0.0

    # 手部未检出的帧回填有效均值（0.0 是「未检出」哨兵，直接入库会拉偏模板统计）
    vectors, hand_missing = fill_hand_missing(vectors, SPACE)

    print(f"\n共处理 {n_frames} 帧，锁定护理员 {n_locked} 帧 "
          f"({100 * n_locked / max(n_frames, 1):.0f}%)，"
          f"3D 缺帧 {n_world}，失稳修复 {n_gated} 帧，"
          f"左手检出 {n_hand_l} 右手检出 {n_hand_r}，"
          f"耗时 {time.time() - t0:.0f}s")
    if hand_missing:
        print("手部特征缺失回填（按有效帧均值）:")
        for k, n in hand_missing.items():
            print(f"  {k}: {n} 帧")

    if len(vectors) < 10:
        print("!! 有效姿态帧不足（< 10），请确认视频里护理员全身入镜、"
              "衣服为深色，或换一段更完整的示范视频。")
        return
    if n_world > n_frames // 2:
        print("!! 超过一半帧拿不到 3D 世界关键点（pose_world_landmarks），"
              "模板质量不可靠，请检查 mediapipe 版本。")
        return

    # 落库 + 把示范视频复制到可被前端播放的目录
    ftid = db.gen_id("follow")
    media_dir = os.path.join("media", "follow")
    os.makedirs(media_dir, exist_ok=True)
    ext = os.path.splitext(args.video)[1] or ".mp4"
    served_rel = f"follow/{ftid}{ext}"
    served_abs = os.path.join("media", served_rel)
    shutil.copy2(args.video, served_abs)

    follow_repo.create(
        ftid, name=args.name, process_id=process_id,
        video_path=os.path.abspath(args.video),
        video_served="/media/" + served_rel.replace("\\", "/"),
        space=SPACE, version=FEATURE_VERSION.get(SPACE, 1),
        frames=len(vectors), vectors=vectors, ts=ts, duration=round(duration, 2),
        created_by="recorder", created_at=db.now(),
    )
    print(f"\n已保存跟练模板: {args.name}")
    print(f"  id         = {ftid}")
    print(f"  姿态帧数   = {len(vectors)}（{len(vectors[0])} 维, 空间 {SPACE}）")
    print(f"  视频时长   = {duration:.2f}s")
    print(f"  示范视频   = /media/{served_rel}")
    print(f"  关联流程   = {proc['name'] if proc else '(无)'}")


if __name__ == "__main__":
    main()

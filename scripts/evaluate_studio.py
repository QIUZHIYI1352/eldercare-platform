"""离线比对专家定稿与视觉候选。只读取匿名片段表，无网络或数据库依赖。"""
import argparse
import csv
from collections import defaultdict
import json
import math
from pathlib import Path


def read(path):
    items = defaultdict(list)
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(f)
        if not {"clip", "signal", "start", "end"} <= set(rows.fieldnames or ()):
            raise ValueError("需要 clip,signal,start,end 四列")
        for row in rows:
            clip, signal = row["clip"].strip(), row["signal"].strip()
            if not clip or signal not in {"wash", "lift", "hands", "mouth", "roll", "none"}:
                raise ValueError(f"第 {rows.line_num} 行片段或信号无效")
            if signal == "none":
                if row["start"] or row["end"]:
                    raise ValueError("none 行应保留空时间")
                items[clip].append(None)
                continue
            start, end = float(row["start"]), float(row["end"])
            if not (math.isfinite(end) and 0 <= start < end):
                raise ValueError(f"第 {rows.line_num} 行时间无效")
            items[clip].append((signal, start, end))
    for clip, group in list(items.items()):
        if None in group:
            if len(group) != 1:
                raise ValueError("none 必须是该片段唯一一行")
            items[clip] = []
    if not items:
        raise ValueError("没有标注，不能报告准确率")
    return items


def overlap(a, b):
    intersection = max(0, min(a[2], b[2]) - max(a[1], b[1]))
    return intersection / (max(a[2], b[2]) - min(a[1], b[1]))


def match(truth, events, threshold):
    # 构建满足 tIoU 阈值的二分图，以增广路求最大一对一匹配，避免重复报同一动作。
    by_truth = {}
    edges = []
    for event in events:
        options = [(overlap(event, ref), i) for i, ref in enumerate(truth)]
        edges.append([i for score, i in sorted(options, reverse=True) if score >= threshold])

    def assign(j, seen):
        for i in edges[j]:
            if i in seen:
                continue
            seen.add(i)
            if i not in by_truth or assign(by_truth[i], seen):
                by_truth[i] = j
                return True
        return False

    for j in range(len(events)):
        assign(j, set())
    return len(by_truth)


def ratios(tp, fp, fn):
    return dict(tp=tp, fp=fp, fn=fn,
                precision=tp / (tp+fp) if tp+fp else None,
                recall=tp / (tp+fn) if tp+fn else None,
                f1=2*tp / (2*tp+fp+fn) if 2*tp+fp+fn else None)


def evaluate(truth, events, threshold=.5):
    if not 0 < threshold <= 1:
        raise ValueError("阈值须大于零且不超过 1")
    if not truth or set(truth) != set(events):
        raise ValueError("两表片段编号必须一致，无事件片段用 none 明示")
    report = {}
    totals = [0, 0, 0]
    for signal in ("wash", "lift", "hands", "mouth", "roll"):
        tp = fp = fn = negatives = false_alarms = 0
        for clip in truth:
            refs = [e for e in truth[clip] if e[0] == signal]
            predicted = [e for e in events[clip] if e[0] == signal]
            hits = match(refs, predicted, threshold)
            tp += hits
            fp += len(predicted) - hits
            fn += len(refs) - hits
            if not refs:
                negatives += 1
                false_alarms += bool(predicted)
        report[signal] = dict(**ratios(tp, fp, fn), negative_clips=negatives,
                              false_alarm_clips=false_alarms,
                              negative_clip_fpr=false_alarms/negatives if negatives else None)
        totals = [a+b for a, b in zip(totals, (tp, fp, fn))]
    return dict(clips=len(truth), temporal_iou=threshold, signals=report, micro=ratios(*totals))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("truth")
    parser.add_argument("events")
    parser.add_argument("--threshold", type=float, default=.5)
    args = parser.parse_args()
    print(json.dumps(evaluate(read(args.truth), read(args.events), args.threshold), indent=2))

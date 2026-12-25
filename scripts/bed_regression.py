"""Replay anonymized ORC videos first; score offline against both label conventions."""
import argparse
import json
import os

import numpy as np

from scripts.bed_data import pairs, OUT
from scripts.evaluate_studio import match
from scripts.replay_bed import ORIGINAL, ADDITIONAL, run_review
from scripts.score_bed import reference

ROOT = OUT / "stage3"


def metrics(truth, hits, kind):
    ref = sorted(r for r in truth if r[0] == kind)
    pred = [e for e in hits if e["kind"] == kind]
    intervals = [(kind, e["start"], e["end"]) for e in pred]
    triggers = sorted(e.get("trigger", e["end"]) for e in pred)
    remaining = list(ref)
    for t in triggers:
        for r in remaining:
            if r[1] <= t <= r[2]:
                remaining.remove(r)
                break
    return [len(ref), len(pred), len(ref)-len(remaining), match(ref, intervals, .5)]


def stress(times, xy, tracker):
    """Remove 6 consecutive detections every 6 s. Do not change the other joints."""
    bed = tracker(["lift", "roll"])
    totals = {"shoulder": [0, 0], "caregiver": [0, 0]}
    hits = []
    for i, (t, row) in enumerate(zip(times, xy)):
        q, offset = divmod(i, 36)
        joint, name = (7, "caregiver") if q % 2 else (1, "shoulder")
        mask = 15 <= offset < 21
        if mask:
            row = row.copy()
            row[joint] = 0
        if offset == 15:
            tracked = bed.current is not None
        hit = bed.update(float(t), row)
        if mask:
            assert hit is None and bed.current is None
        if offset == 21:
            totals[name][0] += 1
            totals[name][1] += int(tracked and bed.current is not None)
        if hit:
            hits.append(dict(kind=hit[0], start=round(float(hit[1]), 2), end=round(float(t), 2)))
    return totals, hits


def benchmark(files, tracker):
    recovery = np.zeros((2, 2), int)
    scores = np.zeros((2, 3), int)
    for f, folder in files:
        with np.load(folder / (f.stem + ".npz")) as data:
            totals, hits = stress(data["times"], data["xy"], tracker)
        recovery += np.array(list(totals.values()))
        truth = list(reference(f, include_prefixed=True))
        scores += np.array([metrics(truth, hits, kind)[:3] for kind in ("lift", "roll")])
    return dict(shoulder=recovery[0].tolist(), caregiver=recovery[1].tolist(),
                lift=scores[0].tolist(), roll=scores[1].tolist())


def fileset():
    files = [(f, OUT / ("fusion_old" if f.stem in ORIGINAL else "fusion_extra"))
             for f, _, _ in pairs() if f.stem in ORIGINAL | ADDITIONAL]
    assert {f.stem for f, _ in files} == ORIGINAL | ADDITIONAL
    return files


def report(files):
    result = {}
    for f, folder in files:
        output = {}
        for version, root in [("before", folder), ("after", ROOT)]:
            data = json.loads((root / (f.stem + ".json")).read_text("utf8"))
            assert data["bed_tracking"] and data["fusion"] and not data["fusion"]["unavailable"]
            output[version] = dict(samples=data["samples"], stats=data["bed_tracking"],
                                   events=[{k: e[k] for k in ("kind","start","trigger","end") if k in e}
                                           for e in data["hits"]])
        assert output["before"]["samples"] == output["after"]["samples"]
        for key in ("legacy", "expanded"):
            truth = sorted(reference(f, include_prefixed=key == "expanded"))
            output[key] = truth
            for version in ("before","after"):
                row = output[version]
                row[key] = {kind: metrics(truth, row["events"], kind) for kind in ("lift", "roll")}
        result[f.stem] = output
    for key in ("legacy","expanded"):
        for version in ("before","after"):
            for kind in ("lift","roll"):
                print(key, version, kind, np.sum([d[version][key][kind] for d in result.values()],axis=0))
    (ROOT / "report.json").write_text(json.dumps(result, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true", help="Decode original videos through review_stream")
    parser.add_argument("--stress", action="store_true", help="Mask short runs of observed keypoints")
    args = parser.parse_args()
    ROOT.mkdir(exist_ok=True)
    files = fileset()
    if args.replay:
        os.environ.update(CARE_RESEARCH_MODEL="1", CARE_FUSION="1")
        for f, _ in files:
            row = run_review(f)
            (ROOT / (f.stem + ".json")).write_text(json.dumps(row,ensure_ascii=False,indent=2),encoding="utf8")
    if args.stress:
        from backend.vision.bed_tracker import BedTracker
        results = benchmark(files, BedTracker)
        print(results)
        (ROOT / "stress.json").write_text(json.dumps(results,indent=2),encoding="utf8")
    else:
        report(files)

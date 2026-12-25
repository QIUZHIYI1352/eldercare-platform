"""Compare saved runs, before and after enabling the auxiliary evidence stack."""
import json
from pathlib import Path

from scripts.replay_bed import ORIGINAL, ADDITIONAL
from scripts.bed_data import OUT


def compare(group, names):
    result=[]
    for name in sorted(names):
        raw=json.loads((OUT/("fusion_"+group)/(name+".json")).read_text(encoding="utf8"))
        ref=json.loads((OUT/("final_"+group)/(name+".json")).read_text(encoding="utf8"))
        def candidates(data):
            return [(ev["kind"],ev["start"],ev["end"]) for ev in data["hits"]]
        aux=raw["fusion"]
        spans={(clip["kind"],clip["start"],clip["end"],clip["track"])
               for ev in raw["hits"] for clip in ev.get("segments",[])}
        result.append(dict(id=name,count=len(raw["hits"]),unchanged=candidates(raw)==candidates(ref),
                           proposed=aux.get("raw_segments",aux["total_segments"]),associated=len(spans),
                           supported=sum(bool(e.get("segments")) for e in raw["hits"]),
                           tracked=aux["counts"].get("two_tracks",0),sampled=aux["counts"]["pose_runs"],
                           unavailable=aux["unavailable"]))
    return result


def summary():
    rows=compare("old",ORIGINAL)+compare("extra",ADDITIONAL)
    report=dict(public=rows,totals={key:sum(r[key] for r in rows)
                     for key in ("count","unchanged","supported","proposed","associated","tracked","sampled")})
    print(report["totals"])
    file=OUT/"fusion_filtered_meal.json"
    if file.exists():
        test=json.loads(file.read_text(encoding="utf8"))
        report["meal"]=test["fusion"]
        print("meal",report["meal"])
    (OUT/"fusion_report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf8")


if __name__=="__main__":
    summary()

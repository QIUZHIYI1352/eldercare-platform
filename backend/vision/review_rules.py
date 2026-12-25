"""Draft teaching checks. No score, credit or clinical judgment is generated."""
import json
from functools import lru_cache
from pathlib import Path

CHECKS={"trajectory":"连续体位变化","sequence":"时序模型支持","pair":"双人身份关联",
        "hand":"护理员手部定位","utensil":"手口附近有餐具","container":"手部附近有容器"}


@lru_cache(maxsize=1)
def policy():
    return json.loads(Path(__file__).with_name("review_rules.json").read_text("utf8"))


def assess(event, facts):
    doc=policy()
    rule=doc["rules"].get(event["kind"])
    if not rule:
        return
    checks={"持续时间":event["end"]-event["start"]+.01>=rule["minimum_seconds"]}
    for key in rule["checks"]:
        checks[CHECKS[key]]=bool(facts.get(key))
    missing=[k for k,ok in checks.items() if not ok]
    event["teaching_review"]=dict(version=doc["version"],status=doc["status"],checks=checks,
                                  manual=rule["manual"],requires_teacher=True)
    return ("缺少佐证 " + "、".join(missing) if missing else "线索一致，仍需核验")+"。"+rule["manual"]

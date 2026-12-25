"""动作对比记录仓储（motion_capture_records）。

注意与 `monitoring_records` 的区别：那是「监控会话」的流水（开始/结束回填），
这是「动作对比」的评分结果（每步得分、边界、顺序错误）。两张表名字相近但
用途完全不同，所以模块名刻意用 `motion_` 前缀而不是 `records`。

## 这张表有四个 JSON 列，默认值**两两不同**

- `steps`（流程步骤快照）→ `[]`
- `segments`（每步判定结果）→ `[]`
- `frames`（帧时间戳与特征，可能很大）→ `{}`
- 其余列是标量

`frames` 的缺省是 `{}` 而不是 `[]`，因为调用方按 `frames.get("ts")` 取值；
若 decode 成 `[]`，`.get` 会在运行期炸。这个差异必须在仓储里固定下来——
原先散在 5 个文件里各写一遍，是最容易复制错的一处。
"""

from backend import database as db

TABLE = "motion_capture_records"

COLUMNS = ("id", "user_id", "task_id", "process_id", "source", "source_type",
           "status", "started_at", "ended_at", "steps", "segments", "frames",
           "score", "created_at")

# 详情查询用的派生形状：记录 + 流程名。
_DETAIL_COLS = ("c.id", "c.user_id", "c.task_id", "c.process_id", "c.source",
                "c.source_type", "c.status", "c.started_at", "c.ended_at",
                "c.steps", "c.segments", "c.frames", "c.score", "c.created_at",
                "p.name AS process_name")

_DETAIL_FROM = (f"SELECT {{cols}} FROM {TABLE} c "
                "LEFT JOIN processes p ON c.process_id = p.id")

DEFAULT_LIST_LIMIT = 200


def _decode_list_column(row, col):
    """列表/详情中把 segments（或 steps）解码成数组。"""
    row[col] = db.json_load(row.get(col), [])
    return row


def get(rid):
    """按 id 取整行，四个 JSON 列已解码。不存在返回 None。"""
    row = db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?", (rid,))
    return _decode_full(row)


def get_detail(rid):
    """详情：记录 + 流程名，JSON 列已解码。

    与 `get` 的差别仅在于多一个 JOIN 出来的 `process_name`；分开两个函数
    是因为 `get` 被「写回前取原值」这类内部逻辑使用，不需要 JOIN。
    """
    row = db.query_one(
        _DETAIL_FROM.format(cols=", ".join(_DETAIL_COLS)) + " WHERE c.id = ?",
        (rid,))
    return _decode_full(row)


def _decode_full(row):
    if row is None:
        return None
    row["steps"] = db.json_load(row.get("steps"), [])
    row["segments"] = db.json_load(row.get("segments"), [])
    row["frames"] = db.json_load(row.get("frames"), {})
    return row


def list_recent(user_id=None, limit=DEFAULT_LIST_LIMIT, *, viewer=None):
    """最近若干条，带 user_name / process_name 与派生统计。

    `user_id=None` 表示教师侧看全部；否则只返回该用户的。
    `steps_total` / `order_errors` / `missed` 由 segments 推出——这三个
    是**展示用派生量**，在仓储算而不是前端算：前端拿到的 segments 已是数组，
    再数一遍不算错，但两处各数一遍迟早分叉。
    """
    where, params = ("", ())
    if viewer is not None:
        from backend.repositories.scope import visible
        where, params = visible(viewer, "c")
    elif user_id is not None:
        where, params = ("WHERE c.user_id = ?", (user_id,))
    rows = db.query(
        "SELECT c.id, c.user_id, u.name AS user_name, c.process_id, "
        "p.name AS process_name, c.score, c.status, c.started_at, c.ended_at, "
        f"c.segments FROM {TABLE} c "
        "LEFT JOIN users u ON c.user_id = u.id "
        "LEFT JOIN processes p ON c.process_id = p.id "
        f"{where} ORDER BY c.started_at DESC LIMIT ?",
        tuple(params) + (int(limit),),
    )
    for r in rows:
        segs = db.json_load(r.pop("segments"), [])
        r["steps_total"] = len(segs)
        r["order_errors"] = sum(1 for s in segs if s.get("result") == "order_error")
        r["missed"] = sum(1 for s in segs if s.get("result") == "missed")
    return rows


def update_result(rid, *, segments, score):
    """回填调整后的 segments 与重算的 score（教师手工校正边界时用）。"""
    db.execute(
        f"UPDATE {TABLE} SET segments=?, score=? WHERE id=?",
        (db.json_dump(segments), score, rid),
    )


def create(rid, *, user_id, task_id, process_id, source, source_type, status,
           started_at, ended_at, steps, segments, frames, score, created_at):
    """整行落盘（动作对比结束时一次性写完，没有两阶段写入）。"""
    db.execute(
        f"INSERT INTO {TABLE} (id, user_id, task_id, process_id, source, "
        f"source_type, status, started_at, ended_at, steps, segments, frames, "
        f"score, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, user_id, task_id, process_id, str(source), source_type, status,
         started_at, ended_at, db.json_dump(steps or []),
         db.json_dump(segments or []), db.json_dump(frames or {}), score,
         created_at),
    )
    return rid

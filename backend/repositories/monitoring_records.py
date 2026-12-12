"""监控记录仓储（monitoring_records）。

一次监控是「开一条 running 记录 → 结束时回填 → 落 finished」的两阶段写入，
所以这里的接口按这个生命周期组织，而不是给一个通用的 update。

## 为什么把 LIMIT 放在仓储里

`list_recent(limit=200)` 的上限是**接口契约的一部分**（列表页不做分页，
直接取最近 200 条），不是随手的优化。放在 SQL 里而不是取回后在 Python 里切，
是因为这张表会随时间无限增长——取回再切等于每次把整表拉到内存。
"""

from backend import database as db

TABLE = "monitoring_records"

COLUMNS = ("id", "device_id", "process_id", "user_id", "started_at",
           "ended_at", "detected_actions", "missed_steps", "completed_steps",
           "status")

JSON_COLUMNS = ("detected_actions", "missed_steps", "completed_steps")

DEFAULT_LIST_LIMIT = 200


def _decode(row):
    if row is None:
        return None
    for col in JSON_COLUMNS:
        row[col] = db.json_load(row.get(col), [])
    return row


def get(rid):
    row = db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?", (rid,))
    return _decode(row)


def list_recent(user_id=None, limit=DEFAULT_LIST_LIMIT):
    """最近若干条，按开始时间倒序；可选按创建者过滤。"""
    where, params = ("", ())
    if user_id is not None:
        where, params = ("WHERE user_id = ?", (user_id,))
    rows = db.query(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} {where} "
        f"ORDER BY started_at DESC LIMIT ?", tuple(params) + (int(limit),))
    return [_decode(r) for r in rows]


def start(rid, *, device_id, process_id, user_id, started_at):
    """开一条 running 记录。"""
    db.execute(
        f"INSERT INTO {TABLE} (id, device_id, process_id, user_id, started_at, "
        f"status) VALUES (?,?,?,?,?,?)",
        (rid, device_id or "", process_id or "", user_id, started_at, "running"),
    )
    return rid


def finish(rid, *, ended_at, detected_actions, missed_steps, completed_steps):
    """回填结束信息并置为 finished。"""
    db.execute(
        f"UPDATE {TABLE} SET ended_at=?, detected_actions=?, missed_steps=?, "
        f"completed_steps=?, status=? WHERE id=?",
        (ended_at, db.json_dump(detected_actions or []),
         db.json_dump(missed_steps or []),
         db.json_dump(completed_steps or []), "finished", rid),
    )

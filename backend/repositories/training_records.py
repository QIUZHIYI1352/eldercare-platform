"""训练记录仓储（training_records）。

与 `motion_capture_records` 的关系：一次动作对比落两行——cap 记录存完整过程
（steps/segments/frames），train 记录存「学员视角的任务成绩」（完成/遗漏步骤、
耗时、得分），后者是任务判定「学员是否已完成该任务」的依据。

`task_id` 可以为空：直接做动作对比（不挂任务）时只落 cap 记录。
"""

from backend import database as db

TABLE = "training_records"

COLUMNS = ("id", "user_id", "process_id", "task_id", "capture_record_id",
           "score", "completed_steps", "missed_steps", "duration", "created_at")

JSON_COLUMNS = ("completed_steps", "missed_steps")
# duration 是秒数（不是时间戳），decode 时不要当成 JSON 列。

DEFAULT_LIST_LIMIT = 200


def _decode(row):
    if row is None:
        return None
    for col in JSON_COLUMNS:
        row[col] = db.json_load(row.get(col), [])
    return row


def get(trid):
    row = db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?", (trid,))
    return _decode(row)


def create(trid, *, user_id, process_id, score, completed_steps, missed_steps,
           duration, created_at, task_id="", capture_record_id=""):
    """落一条训练记录。

    `task_id` / `capture_record_id` 默认空串：有两条写入路径——
    动作对比结束时（挂任务、带 cap 记录 id）与「培训完成」手动上报
    （不挂任务）。用**默认空串**而不是 None，是因为生产表里这两列是
    `TEXT`（非 NULL 约束未声明，但既有数据与查询都按空串处理）。
    """
    db.execute(
        f"INSERT INTO {TABLE} (id, user_id, process_id, task_id, "
        f"capture_record_id, score, completed_steps, missed_steps, duration, "
        f"created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (trid, user_id, process_id, task_id or "", capture_record_id or "",
         score if score is not None else 0.0,
         db.json_dump(completed_steps or []), db.json_dump(missed_steps or []),
         duration, created_at),
    )
    return trid


def list_recent(user_id=None, limit=DEFAULT_LIST_LIMIT, *, viewer=None):
    """最近若干条，带 process_name / user_name。JSON 列已解码。

    `user_id=None` 表示教师侧看全部；否则只返回该用户的。
    """
    where, params = ("", ())
    if viewer is not None:
        from backend.repositories.scope import visible
        where, params = visible(viewer, "t")
    elif user_id is not None:
        where, params = ("WHERE t.user_id = ?", (user_id,))
    rows = db.query(
        f"SELECT t.{', t.'.join(COLUMNS)}, p.name AS process_name, "
        f"u.name AS user_name FROM {TABLE} t "
        "LEFT JOIN processes p ON t.process_id = p.id "
        "LEFT JOIN users u ON t.user_id = u.id "
        f"{where} ORDER BY t.created_at DESC LIMIT ?",
        tuple(params) + (int(limit),),
    )
    return [_decode(r) for r in rows]


def stats_by_user(user_id):
    """学员档案的聚合：记录数、完成任务数、平均分、最近一次时间。

    这些是**看板/档案用的派生统计**，在 SQL 里聚合而不是取回全部记录再算——
    学员的记录数会随使用持续增长，取回再算等于每次把整表读进内存。
    """
    return db.query_one(
        f"SELECT COUNT(*) AS records_count, "
        f"COUNT(DISTINCT task_id) AS tasks_done, "
        f"ROUND(AVG(score), 1) AS avg_score, "
        f"MAX(created_at) AS last_at FROM {TABLE} WHERE user_id = ?",
        (user_id,),
    )

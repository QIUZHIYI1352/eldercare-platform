"""护理流程仓储。

`processes` 与 `actions` 是同一种形状：一条主记录 + 一个 JSON 列（`steps`）。
`steps` 是步骤列表，每项形如 `{"action_id": ...}`，是流程与动作的关联。

与 actions 的差别：`steps` 的缺省是**空列表**（流程没有步骤是合法的中间状态，
新建流程时先建壳再挂步骤），所以 decode 默认值给 `[]` 而不是 None。
"""

from backend import database as db

TABLE = "processes"

COLUMNS = ("id", "name", "category", "description", "steps", "created_by",
           "created_at")


def _decode(row):
    if row is None:
        return None
    row["steps"] = db.json_load(row.get("steps"), [])
    return row


def get(pid):
    """按 id 取单条，steps 已解码。不存在返回 None。"""
    row = db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?", (pid,))
    return _decode(row)


def exists(pid):
    """只判断存在性，不取整行。

    用于「创建任务前校验流程是否存在」这类场景：取整行会白白 decode
    steps（可能很大），而调用方只想要一个布尔值。
    """
    return db.query_one(f"SELECT id FROM {TABLE} WHERE id = ?", (pid,)) is not None


def list_all(newest_first=False):
    """全部流程，steps 已解码。"""
    order = "DESC" if newest_first else "ASC"
    rows = db.query(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} ORDER BY created_at {order}")
    return [_decode(r) for r in rows]


def list_brief():
    """只给 id / name / steps 的轻量列表。

    供「实时识别所需的静态配置」这类接口使用：调用方只要流程名与步骤。
    刻意不返回 description 等大文本字段。
    """
    rows = db.query(f"SELECT id, name, steps FROM {TABLE}")
    return [_decode(r) for r in rows]


def list_with_step_count(newest_first=False):
    """带 steps_count 的列表（列表接口用）。

    `steps_count` 是**展示用派生量**，在这里算而不是让前端数：
    前端拿到的 steps 已是数组，再数一遍不算错，但两处各数一遍
    迟早会在「空流程该显示 0 还是 -」这类边界上分叉。
    """
    rows = list_all(newest_first=newest_first)
    for r in rows:
        r["steps_count"] = len(r["steps"])
    return rows


def create(pid, *, name, category, description, steps, created_by, created_at):
    db.execute(
        f"INSERT INTO {TABLE} (id, name, category, description, steps, "
        f"created_by, created_at) VALUES (?,?,?,?,?,?,?)",
        (pid, name, category, description, db.json_dump(steps or []),
         created_by, created_at),
    )
    return pid


def update(pid, *, name, category, description, steps):
    db.execute(
        f"UPDATE {TABLE} SET name=?, category=?, description=?, steps=? WHERE id=?",
        (name, category, description, db.json_dump(steps or []), pid),
    )


def delete(pid):
    db.execute(f"DELETE FROM {TABLE} WHERE id = ?", (pid,))

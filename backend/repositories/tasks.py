"""任务仓储（tasks）。

`tasks` 是「教师发布的考核任务」，一条任务挂在某个班级（`class_id`）与
某个流程（`process_id`）上。它有两个从不同方向进入系统的读取方：

- 管理侧（教师）：按「我建的班级」过滤，带班级名与流程名，用于任务列表；
- 执行侧（学员）：按「我在的班级」过滤，带最新一次训练得分与任务状态，
  用于「我的任务」。

这两条查询形态差异很大（JOIN 不同、派生列不同），所以不强行合并成一个
`list_all`；但两者都指向同一张表，因此**放在同一个模块里**——分到两个模块
的话，「列表该返回哪些列」这种问题会在两处各答一遍。

## class_members 为什么在这里

「学员是否属于该任务的班级」是**任务准入规则**，不是班级的通用查询：
它只在「学员开始执行任务」这一条路径上被问，且问法固定为是/否。
放到 classes 仓储会让 classes 多出一个只为 tasks 服务的接口。
"""

from backend import database as db

TABLE = "tasks"

COLUMNS = ("id", "class_id", "process_id", "title", "description", "deadline",
           "status", "created_by", "created_at")

# 列表接口用的派生形状：任务行 + 班级名 + 流程名。
_JOINED = ("t.id", "t.class_id", "t.process_id", "t.title", "t.description",
           "t.deadline", "t.status", "t.created_at",
           "c.name AS class_name", "p.name AS process_name")

_JOINED_FROM = (f"SELECT {{cols}} FROM {TABLE} t "
                f"JOIN classes c ON t.class_id = c.id "
                f"JOIN processes p ON t.process_id = p.id")


def get(tid):
    """按 id 取单条任务。不存在返回 None。"""
    row = db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?", (tid,))
    return row


def is_available(tid):
    """任务存在且已发布——执行侧的唯一准入条件。

    刻意不返回整行：调用方只需要一个布尔值，而下面还要取流程与班级归属，
    整行取回来也用不上。
    """
    row = db.query_one(
        f"SELECT status FROM {TABLE} WHERE id = ?", (tid,))
    return bool(row) and row.get("status") == "published"


def list_for_teacher(owner_user_id=None):
    """教师侧任务列表。`owner_user_id=None` 表示管理员看全部。

    带 `class_name` / `process_name`，按创建时间倒序。
    """
    if owner_user_id is None:
        where, params = "", ()
    else:
        where, params = "WHERE c.owner_user_id = ?", (owner_user_id,)
    sql = _JOINED_FROM.format(cols=", ".join(_JOINED)) + \
        f" {where} ORDER BY t.created_at DESC"
    return db.query(sql, params)


def list_for_student(user_id, now_ts):
    """学员侧「我的任务」：已发布 且 在我加入的班级里。

    带 `steps`（流程步骤，用于展示步骤数）、`latest_score`（我最近一次
    该任务的得分，用于判定「已完成」），以及由 `now_ts` 推出的 `state`。

    `state` 在这里算而不是交给前端：三种状态的优先级（已完成 > 已逾期 >
    待完成）是业务规则，前端再实现一遍就多了一处会漂移的判据。
    """
    rows = db.query(
        "SELECT t.id, t.class_id, t.process_id, t.title, t.description, "
        "t.deadline, t.status, t.created_at, c.name AS class_name, "
        "p.name AS process_name, p.steps, "
        "(SELECT score FROM training_records tr WHERE tr.task_id = t.id "
        " AND tr.user_id = ? ORDER BY tr.created_at DESC LIMIT 1) AS latest_score "
        f"FROM {TABLE} t "
        "JOIN classes c ON t.class_id = c.id "
        "JOIN processes p ON t.process_id = p.id "
        "WHERE t.status = 'published' AND t.class_id IN "
        "(SELECT m.class_id FROM class_members m WHERE m.user_id = ?) "
        "ORDER BY t.deadline ASC",
        (user_id, user_id),
    )
    for r in rows:
        r["steps_count"] = len(db.json_load(r.pop("steps"), []))
        r["state"] = task_state(r["deadline"], r["latest_score"] is not None, now_ts)
    return rows


def task_state(deadline, done, now_ts):
    """已完成 > 已逾期 > 待完成。

    与 `backend.routers.tasks.task_state_for` 同名同义：那处是给测试与
    既有导入方留的兼容别名，判定本身只在这里一份。
    """
    if done:
        return "done"
    if deadline and int(deadline) < now_ts:
        return "overdue"
    return "pending"


def is_member(class_id, user_id):
    """该用户是否在该班级里。"""
    row = db.query_one(
        "SELECT 1 AS x FROM class_members WHERE class_id=? AND user_id=?",
        (class_id, user_id))
    return row is not None


def create(tid, *, class_id, process_id, title, description, deadline,
           created_by, created_at, status="published"):
    db.execute(
        f"INSERT INTO {TABLE} (id, class_id, process_id, title, description, "
        f"deadline, status, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (tid, class_id, process_id, title, description, deadline, status,
         created_by, created_at),
    )
    return tid


def update(tid, *, title, description, deadline, status):
    db.execute(
        f"UPDATE {TABLE} SET title=?, description=?, deadline=?, status=? "
        f"WHERE id=?",
        (title, description, deadline, status, tid),
    )


def delete(tid):
    db.execute(f"DELETE FROM {TABLE} WHERE id = ?", (tid,))

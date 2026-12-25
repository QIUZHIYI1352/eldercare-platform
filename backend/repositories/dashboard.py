"""教师看板聚合查询（dashboard）。

这个模块与其它仓储不同：它**不负责某一张表的读写**，而是为「实时预警看板 +
学员档案」这一组页面提供**跨表聚合**。放进单表仓储会造成两种坏结果：

- 把聚合塞进 `tasks` 或 `classes`：那个模块就得知道 `motion_capture_records`、
  `training_records`、`privacy_settings`——职责膨胀成「什么都知道」；
- 在路由层保留聚合 SQL：正是 A1 要还的债。

所以单列一个模块，明确它服务的是**页面视角**而不是**实体视角**。
查询口径（排序、派生列）跟着页面走，改动时只需看这一个文件。

## 与单表仓储的分工

- 需要「某条记录」→ 走 `motion_capture_records` / `training_records` 等；
- 需要「一批人/一批记录 + 派生统计」→ 走这里。
"""

from backend import database as db

DEFAULT_ALERT_LIMIT = 50
ALERT_SHOW_LIMIT = 30
STUDENT_RECORD_LIMIT = 100

# 学员列表允许的排序字段 → 实际 SQL 列。
# 白名单式（不是拼接到 SQL 里），避免 `sort` 参数变成注入面。
STUDENT_SORTS = {"name": "u.name", "avg_score": "avg_score",
                 "last_at": "last_at", "warnings": "warnings"}


def alerts(is_admin, owner_user_id, limit=DEFAULT_ALERT_LIMIT):
    """预警列表：挂任务的、分数低或有遗漏/顺序错误的记录。

    只取「挂了任务」的记录（`task_id <> ''`）：自由练习不产生预警。
    非管理员只能看到自己班级下学员的预警。
    """
    where = "WHERE c.task_id <> ''"
    params = ()
    if not is_admin:
        where += " AND cl.owner_user_id = ?"
        params = (owner_user_id,)
    return db.query(
        "SELECT c.id, c.user_id, c.score, c.segments, c.started_at, "
        "u.name AS user_name, t.title AS task_name, cl.name AS class_name "
        "FROM motion_capture_records c "
        "LEFT JOIN users u ON c.user_id = u.id "
        "LEFT JOIN tasks t ON c.task_id = t.id "
        "LEFT JOIN classes cl ON t.class_id = cl.id "
        f"{where} ORDER BY c.started_at DESC LIMIT ?",
        tuple(params) + (int(limit),),
    )


def students_in_class(class_id, query="", sort="name"):
    """班级学员档案：记录数、完成任务数、平均分、最近一次、预警数。

    五个派生量都是一次 SQL 里的子查询，而不是取回明细再算：这是列表页，
    学员数与记录数都会持续增长，取回再算等于每次把两张表读进内存。

    `sort` 走 `STUDENT_SORTS` 白名单；未知值回落到按姓名排序。
    """
    order_col = STUDENT_SORTS.get(sort, "u.name")
    direction = "ASC" if sort == "name" else "DESC"
    where = "WHERE m.class_id = ?"
    params = [class_id]
    q = (query or "").strip()
    if q:
        where += " AND (u.name LIKE ? OR u.username LIKE ?)"
        params += ["%" + q + "%", "%" + q + "%"]
    return db.query(
        "SELECT u.id, u.username, u.name, u.organization, "
        "(SELECT COUNT(*) FROM training_records tr WHERE tr.user_id = u.id) "
        "AS records_count, "
        "(SELECT COUNT(DISTINCT tr.task_id) FROM training_records tr "
        " WHERE tr.user_id = u.id AND tr.task_id <> '') AS tasks_done, "
        "(SELECT ROUND(AVG(tr.score), 1) FROM training_records tr "
        " WHERE tr.user_id = u.id) AS avg_score, "
        "(SELECT MAX(tr.created_at) FROM training_records tr "
        " WHERE tr.user_id = u.id) AS last_at, "
        "(SELECT COUNT(*) FROM motion_capture_records mc "
        " WHERE mc.user_id = u.id AND mc.task_id <> '' AND (mc.score < 60 "
        " OR mc.segments LIKE '%order_error%' "
        " OR mc.segments LIKE '%\"result\": \"missed\"%')) AS warnings "
        "FROM class_members m JOIN users u ON m.user_id = u.id "
        f"{where} ORDER BY {order_col} {direction}",
        tuple(params),
    )


def student_records(uid, limit=STUDENT_RECORD_LIMIT, *, teacher=None):
    """某学员的考核记录（挂任务的），带流程名与任务名，最新在前。"""
    return db.query(
        "SELECT c.id, c.score, c.started_at, c.segments, "
        "p.name AS process_name, t.title AS task_name "
        "FROM motion_capture_records c "
        "LEFT JOIN processes p ON c.process_id = p.id "
        "LEFT JOIN tasks t ON c.task_id = t.id "
        "LEFT JOIN classes g ON g.id=t.class_id "
        "WHERE c.user_id = ? AND c.task_id <> '' AND (? IS NULL OR (g.owner_user_id=? "
        "AND EXISTS (SELECT 1 FROM class_members m WHERE m.class_id=g.id AND m.user_id=c.user_id))) "
        "ORDER BY c.started_at DESC LIMIT ?",
        (uid, teacher, teacher, int(limit)),
    )


def task_owner_info(task_id):
    """任务的标题、班级名与班级归属人（看板按归属过滤实时会话时用）。"""
    return db.query_one(
        "SELECT t.title, c.name AS class_name, c.owner_user_id AS owner "
        "FROM tasks t JOIN classes c ON t.class_id = c.id WHERE t.id = ?",
        (task_id,),
    )

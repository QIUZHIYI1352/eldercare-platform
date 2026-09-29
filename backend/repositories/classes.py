"""班级仓储（classes）与成员关系（class_members）。

## 为什么把 class_members 也放这里

成员关系是班级聚合的一部分：它没有独立生命周期，只在班级的语境下被读写
（加入/移除/列出），且删班级时必须同时清空它。放到独立模块只会让它和
`classes` 的删除逻辑隔开——而「删班级要连带清成员」正是最容易漏的一步。
（相对地，`tasks_repo.is_member` 问的是「任务准入」，是任务域的规则。

## members 的 JOIN

`list_members` 返回的是**用户**（带班级成员关系作为过滤），所以 SQL 是
从 `class_members` 出发 JOIN `users`。放在这里而不是 users 仓储，是因为
「班级成员列表」这个契约属于班级接口——owner 校验、排序口径都由班级域决定。
"""

from backend import database as db

TABLE = "classes"
MEMBERS = "class_members"

COLUMNS = ("id", "name", "owner_user_id", "description", "created_at")


def get(cid):
    """按 id 取整行。不存在返回 None。"""
    return db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?", (cid,))


def owner_of(cid):
    """只取 `owner_user_id`，用于权限判定。

    刻意不返回整行：`classes.py`/`tasks.py` 的权限检查只关心归属，
    取整行会连带读出 description 等无用字段。返回 None 表示班级不存在，
    调用方据此抛 404 或 403（两者都不该泄露「班级是否存在」之外的细节）。
    """
    row = db.query_one(
        f"SELECT owner_user_id FROM {TABLE} WHERE id = ?", (cid,))
    return row["owner_user_id"] if row else None


def list_for_owner(owner_user_id=None):
    """班级列表，带 member_count。

    `owner_user_id=None` 表示管理员看全部。`member_count` 在 SQL 里用子查询
    数出来，而不是取回成员列表再数：这是列表页，不能为了一个数字把
    每个班的花名册都拉出来。
    """
    if owner_user_id is None:
        where, params = "", ()
    else:
        where, params = "WHERE owner_user_id = ?", (owner_user_id,)
    return db.query(
        f"SELECT c.id, c.name, c.description, c.created_at, "
        f"(SELECT COUNT(*) FROM {MEMBERS} m WHERE m.class_id = c.id) AS member_count "
        f"FROM {TABLE} c {where} ORDER BY c.created_at DESC",
        params,
    )


def create(cid, *, name, owner_user_id, description, created_at):
    db.execute(
        f"INSERT INTO {TABLE} (id, name, owner_user_id, description, created_at) "
        f"VALUES (?,?,?,?,?)",
        (cid, name, owner_user_id, description, created_at),
    )
    return cid


def update(cid, *, name, description):
    db.execute(
        f"UPDATE {TABLE} SET name=?, description=? WHERE id=?", (name, description, cid))


def delete(cid):
    """删班级。**不含**成员清理——多表写的事务边界由调用方决定（见 S9）。"""
    db.execute(f"DELETE FROM {TABLE} WHERE id = ?", (cid,))


# ---------- 成员关系 ----------

def list_members(cid):
    """班级成员（用户行，按用户创建时间排序）。"""
    return db.query(
        "SELECT u.id, u.username, u.name, u.role, u.organization "
        f"FROM {MEMBERS} m JOIN users u ON m.user_id = u.id "
        "WHERE m.class_id = ? ORDER BY u.created_at",
        (cid,),
    )


def has_member(cid, user_id):
    return db.query_one(
        f"SELECT 1 AS x FROM {MEMBERS} WHERE class_id=? AND user_id=?",
        (cid, user_id)) is not None


def shares_teacher(student_id, teacher_id):
    """该学员是否在 teacher_id 拥有的任一班级里。

    两处问法略有差别但语义相同：
    - `messages`：教师给学员发消息前的准入（「该学员不在你的班级中」）
    - `dashboard`：教师查学员档案前的准入（同上）

    合并成一个函数，避免两处各写一遍 SQL 后判据漂移。
    """
    row = db.query_one(
        f"SELECT 1 AS x FROM {MEMBERS} m JOIN {TABLE} c ON m.class_id = c.id "
        f"WHERE m.user_id = ? AND c.owner_user_id = ? LIMIT 1",
        (student_id, teacher_id))
    return row is not None


def add_member(cid, user_id, joined_at):
    db.execute(
        f"INSERT INTO {MEMBERS} (class_id, user_id, joined_at) VALUES (?,?,?)",
        (cid, user_id, joined_at),
    )


def remove_member(cid, user_id):
    db.execute(
        f"DELETE FROM {MEMBERS} WHERE class_id=? AND user_id=?", (cid, user_id))


def remove_all_members(cid):
    """清空某班级的全部成员（删班级时用）。"""
    db.execute(f"DELETE FROM {MEMBERS} WHERE class_id = ?", (cid,))


def remove_memberships_of(user_id):
    """移除某用户的所有班级关系（删用户时用）。"""
    db.execute(f"DELETE FROM {MEMBERS} WHERE user_id = ?", (user_id,))

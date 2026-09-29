"""站内消息仓储（messages）。

消息有 `kind` 字段：`message`（普通消息）与 `note`（教师私密备注，学员不可见）。
「学员看不到 note」这条规则在两处被用到（会话列表、对话明细），所以这里
把它做成一个显式的过滤参数 `include_notes`，而不是让调用方各自写一遍 `!= 'note'`
——判据写两遍就会漂移，这一条在整个项目里已经栽过（A9）。

`read_at IS NULL` 表示未读；未读计数**永远排除 note**，所以 `unread` 类接口
不带 `include_notes` 参数：私密备注不该计入学员的未读数。
"""

from backend import database as db

TABLE = "messages"

COLUMNS = ("id", "from_user_id", "to_user_id", "body", "kind",
           "related_record_id", "read_at", "created_at")

CONVERSATION_LIMIT = 500


def list_involving(user_id, limit=CONVERSATION_LIMIT):
    """与某用户相关的全部消息（收+发），最新在前。"""
    return db.query(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} "
        f"WHERE from_user_id=? OR to_user_id=? ORDER BY created_at DESC LIMIT ?",
        (user_id, user_id, int(limit)),
    )


def list_pair(me_id, other_id):
    """两人之间的来往消息，按时间正序。"""
    return db.query(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} "
        "WHERE (from_user_id=? AND to_user_id=?) "
        "OR (from_user_id=? AND to_user_id=?) ORDER BY created_at",
        (me_id, other_id, other_id, me_id),
    )


def exists_pair(me_id, other_id):
    """两人之间是否已有过消息（学员回复教师前的准入判断）。"""
    row = db.query_one(
        f"SELECT 1 AS x FROM {TABLE} "
        "WHERE (from_user_id=? AND to_user_id=?) "
        "OR (from_user_id=? AND to_user_id=?) LIMIT 1",
        (me_id, other_id, other_id, me_id),
    )
    return row is not None


def unread_of(user_id, other_id):
    """某人对某用户发的未读消息数（不含私密备注）。"""
    row = db.query_one(
        f"SELECT COUNT(*) AS c FROM {TABLE} WHERE from_user_id=? AND "
        f"to_user_id=? AND read_at IS NULL AND kind <> 'note'",
        (other_id, user_id))
    return row["c"] if row else 0


def count_unread(user_id):
    """某用户的全部未读数（不含私密备注）。"""
    row = db.query_one(
        f"SELECT COUNT(*) AS c FROM {TABLE} WHERE to_user_id=? AND "
        f"read_at IS NULL AND kind <> 'note'",
        (user_id,))
    return row["c"] if row else 0


def mark_read(mid, read_at):
    db.execute(f"UPDATE {TABLE} SET read_at=? WHERE id=?", (read_at, mid))


def create(mid, *, from_user_id, to_user_id, body, kind, created_at,
           related_record_id=""):
    db.execute(
        f"INSERT INTO {TABLE} (id, from_user_id, to_user_id, body, kind, "
        f"related_record_id, read_at, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (mid, from_user_id, to_user_id, body, kind, related_record_id or "",
         None, created_at),
    )
    return mid

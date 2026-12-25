"""班级记录的统一可见性。独立练习只向本人和管理员公开。"""
from backend import database as db
from backend.roles import ADMIN, TEACHER_ROLES


def can_read(user, owner, task_id=""):
    if user["role"] == ADMIN or user["id"] == owner:
        return True
    if not task_id or user["role"] not in TEACHER_ROLES:
        return False
    return bool(db.query_one(
        "SELECT 1 AS ok FROM tasks t JOIN classes g ON t.class_id=g.id "
        "JOIN class_members m ON m.class_id=g.id WHERE t.id=? AND g.owner_user_id=? AND m.user_id=?",
        (task_id, user["id"], owner)))


def visible(user, table_alias):
    if user["role"] == ADMIN:
        return "", ()
    if user["role"] not in TEACHER_ROLES:
        return f"WHERE {table_alias}.user_id=?", (user["id"],)
    return (
        f"WHERE ({table_alias}.user_id=? OR EXISTS (SELECT 1 FROM tasks tt "
        "JOIN classes gg ON tt.class_id=gg.id JOIN class_members mm ON mm.class_id=gg.id "
        f"WHERE tt.id={table_alias}.task_id AND gg.owner_user_id=? AND mm.user_id={table_alias}.user_id))",
        (user["id"], user["id"]))

"""用户仓储（users）与会话表（sessions）。

`users` 只存账号与归属信息，凭证校验（hash/比对）在 `backend.auth`，
本模块只管取数。列表接口刻意**不返回 password_hash**——列显式列举，
不用 `SELECT *`，这样「哪一列会出网」是可审计的。

`find_by_username` 会带上 password_hash：登录校验需要它。这个差异是
刻意的，所以命名上区分开（`get` 不带 hash，`find_by_username` 带）。
"""

from backend import database as db

TABLE = "users"
SESSIONS = "sessions"

# 对外（接口返回）可见的列。**不含 password_hash**。
PUBLIC_COLUMNS = ("id", "username", "name", "role", "organization", "phone",
                  "created_at")


def get(uid):
    """按 id 取用户，不含 password_hash。"""
    return db.query_one(
        f"SELECT {', '.join(PUBLIC_COLUMNS)} FROM {TABLE} WHERE id = ?", (uid,))


def find_by_username(username, with_password=False):
    """按账号取用户。

    `with_password=True` 时多返回 password_hash（登录校验用）；
    默认 False —— 「取用户」和「取用户+凭证」是两种意图，合并成一个
    总是带 hash 的接口，会让调用方无意中把 hash 带进响应体。
    """
    cols = "id, username, name, role, organization, phone, created_at"
    if with_password:
        cols += ", password_hash"
    return db.query_one(f"SELECT {cols} FROM {TABLE} WHERE username = ?", (username,))


def exists_username(username):
    return db.query_one(
        f"SELECT id FROM {TABLE} WHERE username = ?", (username,)) is not None


def list_all():
    """全部用户（管理侧）。不含 password_hash。按创建时间排序。"""
    return db.query(
        f"SELECT {', '.join(PUBLIC_COLUMNS)} FROM {TABLE} ORDER BY created_at")


def create(uid, *, username, password_hash, name, role, organization, phone,
           created_at):
    db.execute(
        f"INSERT INTO {TABLE} (id, username, password_hash, name, role, "
        f"organization, phone, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (uid, username, password_hash, name, role, organization, phone,
         created_at),
    )
    return uid


def delete(uid):
    """删用户。**不含**会话与班级关系的清理——多表写由调用方决定边界（见 S9）。"""
    db.execute(f"DELETE FROM {TABLE} WHERE id = ?", (uid,))


def update_password_hash(uid, password_hash):
    """更新口令哈希（登录时把旧格式静默升级为 PBKDF2）。"""
    db.execute(f"UPDATE {TABLE} SET password_hash=? WHERE id=?",
               (password_hash, uid))


def delete_sessions_of(user_id):
    """清空某用户的登录会话（删用户时用）。"""
    db.execute(f"DELETE FROM {SESSIONS} WHERE user_id = ?", (user_id,))

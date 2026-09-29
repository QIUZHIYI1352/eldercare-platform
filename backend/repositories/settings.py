"""隐私与安全设置仓储（privacy_settings）+ 审计日志（audit_logs）。

这两张都是 `key/value` 式的配置与流水表，规模小、形态简单，所以合在一个模块里：
它们同属「系统级配置与留痕」，也同时被 `privacy.py` 与 `dashboard.py` 读取
（看板的预警阈值就存在 `privacy_settings` 里，键名 `alert_*`）。

## 关于 UPSERT 的两种写法

MySQL 用 `ON DUPLICATE KEY UPDATE`，SQLite 用 `ON CONFLICT ... DO UPDATE`。
生产是 MySQL，测试垫片是 SQLite——两边语法不同。这里用「先查后写」规避：
表很小、且写入路径都是管理员操作，多一次查询无成本，换来的是**同一份代码
在两种后端下都能跑**。这比在仓储里做方言分支简单，也让测试不偏离生产。

## 已知局限：先查后写在并发下有竞态

两个请求同时判定「该键不存在」时，会都去走 INSERT 分支，其中一个失败
（主键冲突）。当前不修：`privacy_settings` 的写入只有管理员在设置页操作，
并发概率可忽略。

**刻意不现在修的理由**：这是**并发控制**问题，不是 A6（多表写原子性）的范围。
A6 管的是「一次请求内的多条写要么全成、要么全败」，而这里是「两次请求互相
穿插」。修法（`INSERT ... ON DUPLICATE KEY UPDATE` 或唯一键兜底）需要先
统一两种后端的方言，属于独立议题。若日后这个表变成高频写入，再单独处理。
"""

from backend import database as db

SETTINGS = "privacy_settings"
AUDIT_LOGS = "audit_logs"

AUDIT_COLUMNS = ("id", "user_id", "username", "action", "detail", "created_at")

DEFAULT_AUDIT_LIMIT = 200


def get_setting(key, default=None):
    row = db.query_one(
        f"SELECT value FROM {SETTINGS} WHERE `key` = ?", (key,))
    return row["value"] if row else default


def list_settings():
    """全部设置项，返回 [(key, value_raw)]。"""
    return db.query(f"SELECT `key`, value, updated_at FROM {SETTINGS}")


def has_setting(key):
    return db.query_one(
        f"SELECT `key` FROM {SETTINGS} WHERE `key` = ?", (key,)) is not None


def upsert_setting(key, value, updated_at):
    """写入一项设置（存在则更新）。`value` 传字符串。"""
    if has_setting(key):
        db.execute(
            f"UPDATE {SETTINGS} SET value=?, updated_at=? WHERE `key`=?",
            (value, updated_at, key))
    else:
        db.execute(
            f"INSERT INTO {SETTINGS} (`key`, value, updated_at) VALUES (?,?,?)",
            (key, value, updated_at))


def list_audit_logs(limit=DEFAULT_AUDIT_LIMIT):
    """最近若干条审计日志，最新在前。"""
    return db.query(
        f"SELECT {', '.join(AUDIT_COLUMNS)} FROM {AUDIT_LOGS} "
        f"ORDER BY created_at DESC LIMIT ?", (int(limit),))

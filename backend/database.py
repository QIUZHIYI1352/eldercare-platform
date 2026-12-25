"""MySQL 数据访问层（PyMySQL 实现，无 ORM，保持轻量风格）

兼容约定：路由与 CLI 的 SQL 继续使用 sqlite 风格 ? 占位符，
由 convert_placeholders 统一转换为 MySQL 的 %s。

## 事务（S9）

默认每条语句自成一个事务（连接即开即关、autocommit=True）。跨表操作需要
原子性时用 `with db.transaction():` 包起来，块内的 query/execute 会复用
**同一个连接**，退出时一次性提交、异常时回滚。

实现要点是「把当前事务的连接挂在调用线程上」：
- 普通查询照旧短连接（不引入连接池，行为与改动前逐字一致）；
- 事务块内改用那条长连接，于是同一事务的多条语句真的看得见彼此；
- 事务结束后连接立即关闭，不留状态给下一个请求。

刻意**不做嵌套事务**（块中再开块直接复用外层连接，不引入 savepoint）：
本项目的多表写都是扁平的 2~3 步，嵌套只会增加「回滚到哪一层」的歧义。
"""
import json
import threading
import time
import uuid

import pymysql

import config

# 当前线程正在进行的显式事务连接（None 表示没有事务，走短连接）。
_local = threading.local()


def convert_placeholders(sql):
    """? -> %s（现有 SQL 中不存在字符串字面量 ?，可安全整体替换）"""
    return sql.replace("?", "%s")


def _prepare_sql(sql, params):
    """带参数时转义字面 %，避免 PyMySQL 的 % 格式化把 LIKE 通配符当占位符。"""
    if params:
        return sql.replace("%", "%%").replace("?", "%s")
    return sql.replace("?", "%s")


def split_script(sql):
    """按分号拆分多语句 DDL，忽略空段。"""
    return [s.strip() for s in sql.split(";") if s.strip()]


def _ensure_database():
    """连接服务器（不带库），不存在则创建 eldercare 库。"""
    conn = pymysql.connect(
        host=config.MYSQL_HOST, port=config.MYSQL_PORT,
        user=config.MYSQL_USER, password=config.MYSQL_PASSWORD,
        charset="utf8mb4", autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE DATABASE IF NOT EXISTS `%s` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                % config.MYSQL_DB
            )
    finally:
        conn.close()


def get_conn():
    return pymysql.connect(
        host=config.MYSQL_HOST, port=config.MYSQL_PORT,
        user=config.MYSQL_USER, password=config.MYSQL_PASSWORD,
        database=config.MYSQL_DB, charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor, autocommit=True,
    )


def _active_conn():
    """当前线程的事务连接；没有事务时返回 None。"""
    return getattr(_local, "conn", None)


class transaction:
    """把块内的多条写库合成一个事务。

        with db.transaction():
            repo_a.delete(x)      # 与下一句在同一个连接、同一个事务
            repo_b.delete(x)

    块内任一句抛异常 → 整体回滚，不会留下「前两步成功、第三步失败」的
    中间状态（这正是 A6 要防的：删用户删了一半，会话还在 → 幽灵登录态）。

    **不支持嵌套**：内层 `with` 直接复用外层连接，内层退出不提交也不回滚
    （由最外层统一决定）。与其做 savepoint，不如让「一次请求一个事务」
    这个更强的约束成立。
    """

    def __init__(self):
        self._conn = None
        self._owns = False

    def __enter__(self):
        existing = _active_conn()
        if existing is not None:
            # 已在事务中：复用外层连接，本次不接管提交/回滚。
            self._conn, self._owns = existing, False
            return self
        conn = get_conn()
        # 事务期间关掉 autocommit，由本对象显式 commit/rollback。
        conn.autocommit(False)
        _local.conn = conn
        self._conn, self._owns = conn, True
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self._owns:
            return False  # 内层不接管，交给最外层
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            # 必须无条件清掉线程状态：否则一个失败的请求会把坏连接
            # 留给同一线程的下一个请求（表现为「事务外也读不到数据」）。
            _local.conn = None
            try:
                self._conn.close()
            except Exception:
                pass
        return False  # 异常照常向上抛


_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id VARCHAR(64) PRIMARY KEY,
    username VARCHAR(64) UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    organization TEXT,
    phone TEXT,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS sessions (
    token VARCHAR(64) PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS processes (
    id VARCHAR(64) PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT,
    description TEXT,
    steps TEXT,
    created_by TEXT,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS actions (
    id VARCHAR(64) PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT,
    description TEXT,
    conditions TEXT,
    duration REAL DEFAULT 1.0,
    sample_ref TEXT,
    template_type TEXT,
    template_data TEXT,
    created_by TEXT,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS devices (
    id VARCHAR(64) PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT,
    url TEXT,
    location TEXT,
    status TEXT,
    privacy_mask INTEGER DEFAULT 1,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS monitoring_records (
    id VARCHAR(64) PRIMARY KEY,
    device_id TEXT,
    process_id TEXT,
    user_id TEXT,
    started_at INTEGER,
    ended_at INTEGER,
    detected_actions TEXT,
    missed_steps TEXT,
    completed_steps TEXT,
    status TEXT
);

CREATE TABLE IF NOT EXISTS training_records (
    id VARCHAR(64) PRIMARY KEY,
    user_id TEXT,
    process_id TEXT,
    task_id TEXT,
    capture_record_id TEXT,
    score REAL DEFAULT 0,
    completed_steps TEXT,
    missed_steps TEXT,
    duration INTEGER DEFAULT 0,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS privacy_settings (
    `key` VARCHAR(64) PRIMARY KEY,
    value TEXT,
    updated_at INTEGER
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id VARCHAR(64) PRIMARY KEY,
    user_id TEXT,
    username TEXT,
    action TEXT,
    detail TEXT,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS motion_capture_records (
    id VARCHAR(64) PRIMARY KEY,
    user_id TEXT,
    task_id TEXT,
    process_id TEXT,
    source TEXT,
    source_type TEXT,
    status TEXT,
    started_at INTEGER,
    ended_at INTEGER,
    steps TEXT,
    segments TEXT,
    frames TEXT,
    score REAL,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS classes (
    id VARCHAR(64) PRIMARY KEY,
    name TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    description TEXT,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS messages (
    id VARCHAR(64) PRIMARY KEY,
    from_user_id TEXT NOT NULL,
    to_user_id TEXT NOT NULL,
    body TEXT,
    kind TEXT,
    related_record_id TEXT,
    read_at INTEGER,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS class_members (
    class_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    joined_at INTEGER,
    PRIMARY KEY (class_id, user_id)
);

CREATE TABLE IF NOT EXISTS tasks (
    id VARCHAR(64) PRIMARY KEY,
    class_id TEXT NOT NULL,
    process_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    deadline INTEGER,
    status TEXT,
    created_by TEXT,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS follow_templates (
    id VARCHAR(64) PRIMARY KEY,
    name TEXT NOT NULL,
    process_id TEXT,
    video_path TEXT,
    video_served TEXT,
    space TEXT,
    version INTEGER,
    frames INTEGER,
    vectors MEDIUMTEXT,
    ts MEDIUMTEXT,
    duration REAL,
    created_by TEXT,
    created_at INTEGER
);
"""


def init_db():
    """启动时调用：确保库与表存在（幂等）。"""
    _ensure_database()
    conn = get_conn()
    try:
        from backend.repositories.studio import DDL
        for stmt in split_script(_DDL + "\n" + DDL):
            with conn.cursor() as cur:
                cur.execute(stmt)
        _ensure_columns(conn, "training_records",
                        ["task_id", "capture_record_id"], "TEXT")
    finally:
        conn.close()


def _ensure_columns(conn, table, columns, ddl):
    """幂等补列：旧库升级用（MySQL information_schema 检查）。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
            (table,),
        )
        existing = {r["COLUMN_NAME"] for r in cur.fetchall()}
    for col in columns:
        if col not in existing:
            with conn.cursor() as cur:
                cur.execute(f"ALTER TABLE `{table}` ADD COLUMN {col} {ddl}")


def now() -> int:
    return int(time.time())


def gen_id(prefix="id") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def query(sql, params=()):
    conn = _active_conn()
    if conn is not None:
        # 事务内：复用同一条连接，才能看见本事务尚未提交的写入。
        with conn.cursor() as cur:
            cur.execute(_prepare_sql(sql, params), params or None)
            return list(cur.fetchall())
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(_prepare_sql(sql, params), params or None)
            return list(cur.fetchall())
    finally:
        conn.close()


def query_one(sql, params=()):
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql, params=()):
    conn = _active_conn()
    if conn is not None:
        # 事务内：不 commit——由 `with db.transaction()` 退出时统一提交。
        with conn.cursor() as cur:
            cur.execute(_prepare_sql(sql, params), params or None)
        return
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(_prepare_sql(sql, params), params or None)
            conn.commit()
    finally:
        conn.close()


def json_dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def json_load(s, default=None):
    if default is None:
        default = []
    if not s:
        return default
    try:
        return json.loads(s)
    except Exception:
        return default

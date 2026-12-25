"""测试夹具。

生产代码的数据层是 MySQL（backend/database.py 用 PyMySQL，并把 ? 转 %s）。
为了让接口能在没有 MySQL 的环境里端到端跑起来，这里不改生产代码，
而是在测试期用 sqlite3 实现同一组函数（query / query_one / execute / init_db /
gen_id / now / json_dump），并把少数 MySQL 专有语法翻译成 SQLite 写法。
"""
import json
import re
import sqlite3
import time
import uuid

import pytest

# 与 backend/database.py::_DDL 同构的 SQLite 建表语句
_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
    name TEXT NOT NULL, role TEXT NOT NULL, organization TEXT, phone TEXT, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS processes (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT, description TEXT,
    steps TEXT, created_by TEXT, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS actions (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT, description TEXT,
    conditions TEXT, duration REAL DEFAULT 1.0, sample_ref TEXT,
    template_type TEXT, template_data TEXT, created_by TEXT, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT, url TEXT, location TEXT,
    status TEXT, privacy_mask INTEGER DEFAULT 1, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS monitoring_records (
    id TEXT PRIMARY KEY, device_id TEXT, process_id TEXT, user_id TEXT,
    started_at INTEGER, ended_at INTEGER, detected_actions TEXT, missed_steps TEXT,
    completed_steps TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS training_records (
    id TEXT PRIMARY KEY, user_id TEXT, process_id TEXT, task_id TEXT,
    capture_record_id TEXT, score REAL DEFAULT 0, completed_steps TEXT,
    missed_steps TEXT, duration INTEGER DEFAULT 0, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS privacy_settings (
    "key" TEXT PRIMARY KEY, value TEXT, updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id TEXT PRIMARY KEY, user_id TEXT, username TEXT, action TEXT, detail TEXT,
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS motion_capture_records (
    id TEXT PRIMARY KEY, user_id TEXT, task_id TEXT, process_id TEXT, source TEXT,
    source_type TEXT, status TEXT, started_at INTEGER, ended_at INTEGER,
    steps TEXT, segments TEXT, frames TEXT, score REAL, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS classes (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, owner_user_id TEXT NOT NULL,
    description TEXT, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, from_user_id TEXT NOT NULL, to_user_id TEXT NOT NULL,
    body TEXT, kind TEXT, related_record_id TEXT, read_at INTEGER, created_at INTEGER
);
CREATE TABLE IF NOT EXISTS class_members (
    class_id TEXT NOT NULL, user_id TEXT NOT NULL, joined_at INTEGER,
    PRIMARY KEY (class_id, user_id)
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, class_id TEXT NOT NULL, process_id TEXT NOT NULL,
    title TEXT NOT NULL, description TEXT, deadline INTEGER, status TEXT,
    created_by TEXT, created_at INTEGER
);
"""


class SqliteShim:
    """实现 backend.database 的公开函数，落到内存 SQLite。

    事务语义与生产对齐：`execute` 默认立即提交；在 `with database.transaction():`
    块内则不提交，由最外层退出时统一 commit / rollback。

    **为什么垫片必须实现事务**（而不是简单地每次 commit）：
    `A6` 的验收就是「多表写中途失败能否回滚」。若垫片无视事务、逐句提交，
    那么即使生产代码忘了包事务、或把 rollback 写成了 commit，测试也一律通过
    —— 那等于这条约束在测试环境里根本没有可观测性。
    """

    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        from backend.repositories.studio import DDL
        self.conn.executescript(_DDL + "\n" + DDL)
        self._in_tx = False

    @staticmethod
    def translate(sql):
        # 反引号标识符（MySQL 风格）-> 双引号（SQLite 风格）
        s = sql.replace("`", '"')
        # INSERT ... ON DUPLICATE KEY UPDATE -> INSERT OR REPLACE
        if "ON DUPLICATE KEY UPDATE" in s.upper():
            s = re.sub(r"ON\s+DUPLICATE\s+KEY\s+UPDATE.*", "", s, flags=re.S | re.I)
            s = re.sub(r"^\s*INSERT\s+INTO", "INSERT OR REPLACE INTO", s, flags=re.I)
        return s.strip()

    def query(self, sql, params=()):
        cur = self.conn.execute(self.translate(sql), tuple(params or ()))
        return [dict(r) for r in cur.fetchall()]

    def query_one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql, params=()):
        self.conn.execute(self.translate(sql), tuple(params or ()))
        if not self._in_tx:
            self.conn.commit()

    def transaction(self):
        """返回与生产 `db.transaction` 同形（可做 with）的事务对象。"""
        return _ShimTransaction(self)


class _ShimTransaction:
    """SQLite 垫片的事务：最外层 commit/rollback，内层复用。"""

    def __init__(self, shim):
        self._shim = shim
        self._owns = False

    def __enter__(self):
        if self._shim._in_tx:
            return self  # 嵌套：交给最外层
        self._shim.conn.execute("BEGIN")
        self._shim._in_tx = True
        self._owns = True
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self._owns:
            return False
        try:
            if exc_type is None:
                self._shim.conn.commit()
            else:
                self._shim.conn.rollback()
        finally:
            self._shim._in_tx = False
        return False


@pytest.fixture()
def shim(monkeypatch, tmp_path):
    """把数据层换成 SQLite 垫片，返回垫片对象。"""
    # Tests use an explicit non-production bootstrap password; production startup
    # must provide its own ADMIN_INITIAL_PASSWORD.
    monkeypatch.setenv("ADMIN_INITIAL_PASSWORD", "test-admin-password-123")
    monkeypatch.setenv("SEED_DEMO_USERS", "true")
    from backend import database

    monkeypatch.setattr("backend.repositories.studio.KEY_FILE", tmp_path / "studio.key")
    s = SqliteShim()
    monkeypatch.setattr(database, "init_db", lambda: None)  # 表已由垫片建好
    monkeypatch.setattr(database, "query", s.query)
    monkeypatch.setattr(database, "query_one", s.query_one)
    monkeypatch.setattr(database, "execute", s.execute)
    monkeypatch.setattr(database, "transaction", s.transaction)
    monkeypatch.setattr(database, "now", lambda: int(time.time()))
    monkeypatch.setattr(
        database, "gen_id", lambda prefix="id": f"{prefix}_{uuid.uuid4().hex[:12]}")
    monkeypatch.setattr(database, "json_dump",
                        lambda o: json.dumps(o, ensure_ascii=False))
    return s


@pytest.fixture()
def client(shim):
    """带种子数据的 FastAPI 测试客户端。"""
    from fastapi.testclient import TestClient
    from backend import ratelimit
    import backend.main as main

    ratelimit.reset()  # 避免限流记录跨用例互相影响
    with TestClient(main.app) as c:  # with 语句会触发 lifespan -> 建表 + 种子数据
        yield c


@pytest.fixture()
def no_camera(monkeypatch):
    """阻止监控会话真的去打开摄像头。

    `MonitorSession` 起后台线程后会走到 `cv2.VideoCapture(0, CAP_DSHOW)`
    （见 backend/vision/video_source.py::open）。在没有摄像头的机器上，
    DSHOW 的原生代码会抛 access violation，faulthandler 打出
    「Windows fatal exception: access violation」并 dump 全部线程栈——
    用例虽然仍然全绿（崩的是后台线程），但整套输出看起来像测试炸了，
    让人无法判断真的有没有失败。

    这个夹具只让 `VideoSource.open` 返回 False：会话照常创建、鉴权照常可测，
    只是不碰硬件。需要真实画面的测试属于视觉层，不该放在接口层
    （本层本就不依赖 opencv）。
    """
    from backend.vision.video_source import VideoSource
    monkeypatch.setattr(VideoSource, "open", lambda self: False)
    return None


@pytest.fixture(autouse=True)
def _isolate_project_logging():
    """用例之间不留本项目的日志 handler。

    `client` 夹具会触发 FastAPI lifespan，而 lifespan 里调用了
    `logging_setup.setup()`（视觉层已从 print 改为 logging，服务端必须配好
    handler 才能看见模板跳过 / 失稳帧 / 观测门控这些关键诊断）。
    这个 handler 是模块级单例，若不清理会一路留到后续用例——
    在 `-s` 或失败输出里表现为一串和当前用例无关的日志。

    用 `caplog` 断言日志的用例不受影响：caplog 挂在 root 上，
    本项目 logger 保持 propagate=True，记录照常向上传播。
    """
    from backend import logging_setup
    logging_setup.reset()
    yield
    logging_setup.reset()


# ---------- 测试便捷函数 ----------

def login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def as_admin(client):
    return {"Authorization": "Bearer " + login(client, "admin", "test-admin-password-123")["token"]}


def as_student(client, username="nurse001"):
    return {"Authorization": "Bearer " + login(client, username, "123456")["token"]}


def as_teacher(client, username="teacher001"):
    return {"Authorization": "Bearer " + login(client, username, "123456")["token"]}

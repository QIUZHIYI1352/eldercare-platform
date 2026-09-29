"""事务行为（S9 / A6）。

这些用例走 `shim` 夹具（内存 SQLite），**不是**在测 SQLite 本身，而是测
「本项目的多表写真的被一个事务包住了」这件事在接口层可观测：

- 正常路径下两处写都生效；
- 中途失败时**整体回滚**，不留半个状态。

为什么值得单独写：A6 的 AST 判据只能证明「代码里写了 with db.transaction():」，
证明不了「事务真的起作用」。后者只有跑出来才算数——比如 rollback 写成 commit、
或者在事务里仍走短连接（每次新连接就看不见本事务未提交的写入），
判据全都看不出来，但这里会红。
"""
import pytest
from fastapi.testclient import TestClient

from tests.conftest import as_admin


def test_transaction_commits_on_success(shim):
    """块内正常结束 → 两处写都落盘。"""
    from backend import database as db
    db.execute("INSERT INTO users (id, username, password_hash, name, role,"
               " created_at) VALUES (?,?,?,?,?,?)",
               ("u1", "u1", "h", "n", "admin", 1))
    with db.transaction():
        db.execute("UPDATE users SET name=? WHERE id=?", ("改名", "u1"))
        db.execute("INSERT INTO sessions (token, user_id, created_at) "
                   "VALUES (?,?,?)", ("t1", "u1", 1))
    assert db.query_one("SELECT name FROM users WHERE id=?", ("u1",))["name"] == "改名"
    assert db.query_one("SELECT token FROM sessions WHERE token=?",
                        ("t1",)) is not None


def test_transaction_rolls_back_on_error(shim):
    """块内抛异常 → 两处写都不落盘。"""
    from backend import database as db
    db.execute("INSERT INTO users (id, username, password_hash, name, role,"
               " created_at) VALUES (?,?,?,?,?,?)",
               ("u1", "u1", "h", "原名", "admin", 1))
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute("UPDATE users SET name=? WHERE id=?", ("改名", "u1"))
            db.execute("INSERT INTO sessions (token, user_id, created_at) "
                       "VALUES (?,?,?)", ("t1", "u1", 1))
            raise RuntimeError("模拟中途失败")
    # 关键断言：第一句 UPDATE 也不能留下
    assert db.query_one("SELECT name FROM users WHERE id=?",
                        ("u1",))["name"] == "原名"
    assert db.query_one("SELECT token FROM sessions WHERE token=?",
                        ("t1",)) is None


def test_transaction_rollback_clears_thread_state(shim):
    """回滚之后，线程状态必须清干净。

    否则一次失败的请求会把「已回滚的连接」留给同一线程的下一个请求，
    表现为「事务外也读不到刚写的数据」——很难定位的串味 bug。
    """
    from backend import database as db
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute("INSERT INTO users (id, username, password_hash, name,"
                       " role, created_at) VALUES (?,?,?,?,?,?)",
                       ("u9", "u9", "h", "n", "admin", 1))
            raise RuntimeError("boom")
    # 事务外再写一次：必须是干净的新事务，能读到
    db.execute("INSERT INTO users (id, username, password_hash, name, role,"
               " created_at) VALUES (?,?,?,?,?,?)",
               ("u10", "u10", "h", "n", "admin", 1))
    assert db.query_one("SELECT id FROM users WHERE id=?",
                        ("u10",)) is not None


def test_transaction_nesting_reuses_outer(shim):
    """嵌套时内层不提交也不回滚，由最外层决定。"""
    from backend import database as db
    with db.transaction():
        db.execute("INSERT INTO users (id, username, password_hash, name,"
                   " role, created_at) VALUES (?,?,?,?,?,?)",
                   ("a", "a", "h", "n", "admin", 1))
        with db.transaction():  # 内层：复用，不接管提交
            db.execute("INSERT INTO users (id, username, password_hash, name,"
                       " role, created_at) VALUES (?,?,?,?,?,?)",
                       ("b", "b", "h", "n", "admin", 1))
    assert db.query_one("SELECT id FROM users WHERE id=?", ("a",)) is not None
    assert db.query_one("SELECT id FROM users WHERE id=?", ("b",)) is not None


def test_nested_inner_rollback_does_not_orphan_outer(shim):
    """内层异常会被外层看到，最终整体回滚（不引入 savepoint 的取舍）。"""
    from backend import database as db
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute("INSERT INTO users (id, username, password_hash, name,"
                       " role, created_at) VALUES (?,?,?,?,?,?)",
                       ("a", "a", "h", "n", "admin", 1))
            with db.transaction():
                db.execute("INSERT INTO users (id, username, password_hash,"
                           " name, role, created_at) VALUES (?,?,?,?,?,?)",
                           ("b", "b", "h", "n", "admin", 1))
                raise RuntimeError("内层失败")
    assert db.query_one("SELECT id FROM users WHERE id=?", ("a",)) is None
    assert db.query_one("SELECT id FROM users WHERE id=?", ("b",)) is None


def test_production_transaction_uses_one_connection_per_tx(monkeypatch):
    """生产路径（PyMySQL）的连接/提交时序。

    `shim` 夹具测的是 SQLite 垫片，跑不到 `backend.database` 里那段
    PyMySQL 逻辑。这里用一个假连接桩把它跑起来，验证四件事：

    - 正常结束只开 **1 条**连接、只 commit 一次（事务内复用的证据）；
    - 异常时走 rollback 而不是 commit；
    - 嵌套不重复开连接、不重复 commit；
    - **事务外仍是短连接**（open→commit→close），行为与改动前逐字一致。

    第 4 条尤其重要：事务是新增能力，不该改变普通查询的行为。
    """
    from backend import database as db

    calls = []

    class FakeConn:
        def autocommit(self, v):
            calls.append(("autocommit", v))

        def commit(self):
            calls.append(("commit",))

        def rollback(self):
            calls.append(("rollback",))

        def close(self):
            calls.append(("close",))

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a, **k):
            calls.append(("execute",))

        def fetchall(self):
            return []

    def fake_get_conn():
        calls.append(("open",))
        return FakeConn()

    monkeypatch.setattr(db, "get_conn", fake_get_conn)

    # 正常提交
    calls.clear()
    with db.transaction():
        db.execute("UPDATE t SET a=1")
        db.execute("UPDATE t SET b=2")
    assert calls == [("open",), ("autocommit", False), ("execute",),
                     ("execute",), ("commit",), ("close",)]

    # 异常回滚
    calls.clear()
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute("UPDATE t SET a=1")
            raise RuntimeError("boom")
    assert calls == [("open",), ("autocommit", False), ("execute",),
                     ("rollback",), ("close",)]
    assert db._active_conn() is None, "回滚后线程状态必须清空"

    # 嵌套：只有一次 open / 一次 commit
    calls.clear()
    with db.transaction():
        db.execute("UPDATE t SET a=1")
        with db.transaction():
            db.execute("UPDATE t SET b=2")
    assert calls.count(("open",)) == 1
    assert calls.count(("commit",)) == 1

    # 事务外：短连接，行为不变
    calls.clear()
    db.execute("UPDATE t SET a=1")
    assert calls == [("open",), ("execute",), ("commit",), ("close",)]


def test_delete_user_is_atomic_via_api(shim, monkeypatch):
    """删用户是 3 张表的写：中途失败必须整体回滚。

    这是 A6 判据指向的真实场景——若只删掉了 users 而 sessions 还在，
    旧 token 仍然能通过鉴权（幽灵登录态）。
    """
    from backend import database as db
    from backend import ratelimit
    from backend.repositories import users as users_repo
    import backend.main as main

    # 造一个待删用户 + 它的登录会话
    db.execute("INSERT INTO users (id, username, password_hash, name, role,"
               " created_at) VALUES (?,?,?,?,?,?)",
               ("u_target", "u_target", "h", "待删", "nursing_student", 1))
    db.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?,?,?)",
               ("tok_target", "u_target", 1))

    def boom(uid):
        raise RuntimeError("模拟清会话失败")

    monkeypatch.setattr(users_repo, "delete_sessions_of", boom)
    ratelimit.reset()
    # raise_server_exceptions=False：让异常走 FastAPI 的 500 处理器，
    # 而不是直接在测试里炸掉——我们要断言的是「状态码 + 数据状态」。
    with TestClient(main.app, raise_server_exceptions=False) as c:
        r = c.delete("/api/users/u_target", headers=as_admin(c))
    assert r.status_code == 500
    # 用户必须还在——第一步的删除被回滚了
    assert db.query_one("SELECT id FROM users WHERE id=?",
                        ("u_target",)) is not None


def test_delete_class_is_atomic_via_api(shim, monkeypatch):
    """删班级是 2 张表的写：成员清理失败时班级不能被删掉。"""
    from backend import database as db
    from backend import ratelimit
    from backend.repositories import classes as classes_repo
    import backend.main as main

    db.execute("INSERT INTO classes (id, name, owner_user_id, description,"
               " created_at) VALUES (?,?,?,?,?)",
               ("c_t1", "测试班", "teacher001", "", 1))
    db.execute("INSERT INTO class_members (class_id, user_id, joined_at) "
               "VALUES (?,?,?)", ("c_t1", "nurse001", 1))

    def boom(cid):
        raise RuntimeError("模拟清成员失败")

    monkeypatch.setattr(classes_repo, "remove_all_members", boom)
    ratelimit.reset()
    with TestClient(main.app, raise_server_exceptions=False) as c:
        r = c.delete("/api/classes/c_t1", headers=as_admin(c))
    assert r.status_code == 500
    # 班级与成员都还在（remove_all_members 本身是第一步，它失败了，
    # 但这里同时验证「失败后没有留下半个状态」）
    assert db.query_one("SELECT id FROM classes WHERE id=?",
                        ("c_t1",)) is not None
    assert db.query_one("SELECT class_id FROM class_members WHERE class_id=?",
                        ("c_t1",)) is not None


def test_delete_class_success_via_api(shim):
    """正常路径：删班级时成员关系一并清掉。"""
    from backend import database as db
    from backend import ratelimit
    import backend.main as main

    db.execute("INSERT INTO classes (id, name, owner_user_id, description,"
               " created_at) VALUES (?,?,?,?,?)",
               ("c_t2", "测试班2", "teacher001", "", 1))
    db.execute("INSERT INTO class_members (class_id, user_id, joined_at) "
               "VALUES (?,?,?)", ("c_t2", "nurse001", 1))
    ratelimit.reset()
    with TestClient(main.app) as c:
        r = c.delete("/api/classes/c_t2", headers=as_admin(c))
    assert r.status_code == 200
    assert db.query_one("SELECT id FROM classes WHERE id=?", ("c_t2",)) is None
    assert db.query_one("SELECT class_id FROM class_members WHERE class_id=?",
                        ("c_t2",)) is None


def test_delete_user_success_via_api(shim):
    """正常路径：删用户时会话与班级关系一并清掉。"""
    from backend import database as db
    from backend import ratelimit
    import backend.main as main

    db.execute("INSERT INTO users (id, username, password_hash, name, role,"
               " created_at) VALUES (?,?,?,?,?,?)",
               ("u_del", "u_del", "h", "待删", "nursing_student", 1))
    db.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?,?,?)",
               ("tok_del", "u_del", 1))
    db.execute("INSERT INTO classes (id, name, owner_user_id, description,"
               " created_at) VALUES (?,?,?,?,?)",
               ("c_del", "班", "teacher001", "", 1))
    db.execute("INSERT INTO class_members (class_id, user_id, joined_at) "
               "VALUES (?,?,?)", ("c_del", "u_del", 1))
    ratelimit.reset()
    with TestClient(main.app) as c:
        r = c.delete("/api/users/u_del", headers=as_admin(c))
    assert r.status_code == 200
    assert db.query_one("SELECT id FROM users WHERE id=?", ("u_del",)) is None
    assert db.query_one("SELECT token FROM sessions WHERE token=?",
                        ("tok_del",)) is None
    assert db.query_one("SELECT user_id FROM class_members WHERE user_id=?",
                        ("u_del",)) is None

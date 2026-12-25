"""班级实训。身份映射单独存放，操作正文以会话、班级、版本和化名作为附加认证数据。"""
import base64
import json
import os
from pathlib import Path
import threading
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from backend import database as db
from backend.roles import ADMIN, TEACHER_ROLES

DDL = """
CREATE TABLE IF NOT EXISTS studio_aliases (
    alias_id VARCHAR(40) PRIMARY KEY, user_id VARCHAR(64) NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS studio_lessons (
    id VARCHAR(40) PRIMARY KEY, class_id VARCHAR(64) NOT NULL,
    created_at BIGINT NOT NULL, spec MEDIUMTEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS studio_runs (
    id VARCHAR(40) PRIMARY KEY, alias_id VARCHAR(40) NOT NULL, class_id VARCHAR(64) NOT NULL,
    updated_at BIGINT NOT NULL, revision VARCHAR(40) NOT NULL, payload MEDIUMTEXT NOT NULL
);
"""
KEY_FILE = Path(__file__).resolve().parents[2] / "data" / "studio.key"
lock = threading.RLock()


def cipher():
    with lock:
        if not KEY_FILE.exists():
            if db.query_one("SELECT id FROM studio_runs LIMIT 1"):
                raise HTTPException(503, "实训密钥缺失，请从独立备份恢复")
            KEY_FILE.parent.mkdir(exist_ok=True)
            with os.fdopen(os.open(KEY_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(AESGCM.generate_key(bit_length=256))
        return AESGCM(KEY_FILE.read_bytes())


def group_list(user):
    if user["role"] == ADMIN:
        return db.query("SELECT id,name FROM classes ORDER BY name")
    if user["role"] in TEACHER_ROLES:
        return db.query("SELECT id,name FROM classes WHERE owner_user_id=? ORDER BY name", (user["id"],))
    return db.query("SELECT c.id,c.name FROM classes c JOIN class_members m ON c.id=m.class_id "
                    "WHERE m.user_id=? ORDER BY c.name", (user["id"],))


def publish(cid, lesson):
    lid = db.gen_id("lesson")
    db.execute("INSERT INTO studio_lessons (id,class_id,created_at,spec) VALUES (?,?,?,?)",
               (lid, cid, db.now(), db.json_dump(lesson)))
    return lid


def lessons(groups):
    if not groups:
        return []
    marks = ",".join("?" for _ in groups)
    rows = db.query(f"SELECT * FROM studio_lessons WHERE class_id IN ({marks}) "
                    "ORDER BY created_at DESC,id DESC", tuple(g["id"] for g in groups))
    return [dict(id=r["id"], class_id=r["class_id"], created_at=r["created_at"],
                 **json.loads(r["spec"])) for r in rows]


def lookup_alias(uid):
    row = db.query_one("SELECT alias_id FROM studio_aliases WHERE user_id=?", (uid,))
    return row["alias_id"] if row else None


def alias(uid):
    found = lookup_alias(uid)
    if found:
        return found
    aid = uuid.uuid4().hex
    db.execute("INSERT INTO studio_aliases (alias_id,user_id) VALUES (?,?)", (aid, uid))
    return aid


def aad(r):
    return db.json_dump([r[k] for k in ("id", "alias_id", "class_id", "revision")]).encode()


def save(run, new=False):
    old = run.get("revision")
    run["revision"] = uuid.uuid4().hex
    run["updated_at"] = db.now()
    nonce = os.urandom(12)
    raw = db.json_dump(run).encode()
    if len(raw) > 6_000_000:
        raise HTTPException(409, "本次记录已满，请重新开始练习")
    payload = base64.b64encode(nonce + cipher().encrypt(nonce, raw, aad(run))).decode()
    args = (run["revision"], run["updated_at"], payload, run["id"])
    if new:
        db.execute("INSERT INTO studio_runs (revision,updated_at,payload,id,alias_id,class_id) "
                   "VALUES (?,?,?,?,?,?)", (*args, run["alias_id"], run["class_id"]))
    else:
        with db.transaction():
            db.execute("UPDATE studio_runs SET revision=?,updated_at=?,payload=? WHERE id=? AND revision=?",
                       (*args, old))
            row = db.query_one("SELECT revision FROM studio_runs WHERE id=?", (run["id"],))
            if not row or row["revision"] != run["revision"]:
                raise HTTPException(409, "实训进度已改变，请刷新重试")


def read(user, rid=None, offset=0):
    condition = "a.user_id=?"
    params = [user["id"]]
    if user["role"] == ADMIN:
        condition, params = "1=1", []
    elif user["role"] in TEACHER_ROLES:
        condition = "(a.user_id=? OR (c.owner_user_id=? AND EXISTS (SELECT 1 FROM class_members m " \
                    "WHERE m.class_id=r.class_id AND m.user_id=a.user_id)))"
        params.append(user["id"])
    if rid:
        condition += " AND r.id=?"
        params.append(rid)
    rows = db.query("SELECT r.*,a.user_id FROM studio_runs r "
                    "JOIN studio_aliases a ON a.alias_id=r.alias_id LEFT JOIN classes c ON c.id=r.class_id "
                    f"WHERE {condition} ORDER BY r.updated_at DESC,r.id LIMIT 30 OFFSET ?", (*params, offset))
    if not rows:
        return []
    key = cipher()
    results = []
    for row in rows:
        raw = base64.b64decode(row["payload"])
        run = json.loads(key.decrypt(raw[:12], raw[12:], aad(row)))
        results.append((run, row["user_id"] == user["id"]))
    return results

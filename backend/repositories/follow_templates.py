"""示范视频「流程级姿态模板」仓储（跟练参照的标准）。

与 actions 表（单动作模板）不同，follow_templates 存的是**一整段示范视频**
逐帧提取的姿态序列 (T, D)：学员跟练时，摄像头实时姿态与这条序列做连续对齐
比对。vectors 可能上千帧 × 18 维，故列表接口不返回全文，只有 get() 给全文。
"""
from backend import database as db

TABLE = "follow_templates"

COLUMNS = ("id", "name", "process_id", "video_path", "video_served", "space",
           "version", "frames", "vectors", "ts", "duration", "created_by",
           "created_at")


def _decode(row):
    if row is None:
        return None
    row["vectors"] = db.json_load(row.get("vectors"), [])
    row["ts"] = db.json_load(row.get("ts"), [])
    return row


def get(ftid):
    row = db.query_one(f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?",
                       (ftid,))
    return _decode(row)


def list_all(summary=True):
    """列表：默认不给 vectors 全文（上千帧 × 18 维会撑爆响应体）。"""
    rows = db.query(f"SELECT {', '.join(COLUMNS)} FROM {TABLE} "
                    f"ORDER BY created_at DESC")
    rows = [_decode(r) for r in rows]
    if summary:
        for r in rows:
            r["vector_count"] = len(r.pop("vectors", []))
    return rows


def create(ftid, *, name, process_id, video_path, video_served, space, version,
           frames, vectors, ts, duration, created_by, created_at):
    db.execute(
        f"INSERT INTO {TABLE} (id, name, process_id, video_path, video_served, "
        f"space, version, frames, vectors, ts, duration, created_by, created_at) "
        f"VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ftid, name, process_id or "", video_path or "", video_served or "",
         space, int(version or 0), int(frames or 0), db.json_dump(vectors),
         db.json_dump(ts), float(duration or 0.0), created_by, created_at),
    )
    return ftid


def delete(ftid):
    db.execute(f"DELETE FROM {TABLE} WHERE id = ?", (ftid,))

"""动作模板仓储。

## 这个模块收掉了什么

`actions` 表被 **8 处**直接读过（3 个路由 + 4 个 CLI 脚本 + seed），
而且「读出来 → decode 两个 JSON 列」这段 4 行样板在 5 个文件里
逐字重复：

    rows = db.query("SELECT * FROM actions ORDER BY created_at")
    for a in rows:
        a["conditions"] = db.json_load(a.get("conditions"))
        a["template_data"] = db.json_load(a.get("template_data"), {})

最容易出问题的是第二行与第三行的**默认值不同**：`conditions` 缺省给 `[]`、
`template_data` 缺省给 `{}`。这是对的（前者是条件列表、后者是字典），
但复制这段代码时很容易把两个默认值写反或写成一样——
那样不会报错，只会在某个动作没有模板数据时让下游拿到 `[]`
再去做 `.get("vectors")`，静默失效。所以这里只留一份。

## 对外形状

返回的都是**领域形状**：JSON 列已解码，`template_data` 保证是 dict。
调用方不需要知道哪一列是 JSON，也不需要自己 `json_load`。

`list_all` 的 `summary=True` 用于列表接口：不返回 `template_data` 全文
（序列模板可能有上千帧 × 16 维），只给帧数与阈值。
"""

from backend import database as db

TABLE = "actions"

# 对外暴露的列。刻意不用 `*`：加一列会静默改变所有接口的响应体，
# 而显式列举能让「响应体变宽」成为一次可见的修改。
COLUMNS = ("id", "name", "category", "description", "conditions", "duration",
           "sample_ref", "template_type", "template_data", "created_by",
           "created_at")

DEFAULT_THRESHOLD = 8.0


def _decode(row):
    """把行里的 JSON 列解码成领域形状。

    两个列的默认值**不同且必须不同**，见模块文档。
    """
    if row is None:
        return None
    row["conditions"] = db.json_load(row.get("conditions"), [])
    row["template_data"] = db.json_load(row.get("template_data"), {})
    return row


def _summarize(row):
    """列表用摘要：把 template_data 换成帧数与阈值，并移除全文。

    `template_frames` 在序列模板为空时是 0；`template_threshold` 取模板里
    声明的值，没声明时用 DEFAULT_THRESHOLD（与录制侧写入的默认值一致）。
    """
    td = row.get("template_data")
    if isinstance(td, dict):
        row["template_frames"] = len(td.get("vectors") or [])
        row["template_threshold"] = td.get("threshold", DEFAULT_THRESHOLD)
    else:
        row["template_frames"] = 0
        row["template_threshold"] = DEFAULT_THRESHOLD
    row.pop("template_data", None)
    return row


def get(aid):
    """按 id 取单条，JSON 列已解码。不存在返回 None。"""
    row = db.query_one(f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?",
                       (aid,))
    return _decode(row)


def list_all(summary=False, newest_first=False):
    """列出全部动作。

    newest_first: 列表接口按创建时间倒序（最新的在最前）；
                  monitor / assessment 按正序（流程步骤的顺序稳定）。
                  这个差异是既有的，保留为参数而不是统一——
                  统一会让其中一侧的顺序可见地变化。
    summary: 是否把 template_data 换成摘要（列表接口用）。
    """
    order = "DESC" if newest_first else "ASC"
    rows = db.query(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} ORDER BY created_at {order}")
    rows = [_decode(r) for r in rows]
    if summary:
        rows = [_summarize(r) for r in rows]
    return rows


def get_many_by_ids(ids):
    """按 id 批量取，返回 {id: row}。

    用于把「先查一组 id、再逐条取详情」的 N+1 查询收成一次。
    空列表直接返回空字典，不发 SQL（`IN ()` 在部分引擎上是语法错误）。
    """
    ids = [i for i in (ids or []) if i]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = db.query(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id IN ({marks})",
        tuple(ids))
    return {r["id"]: _decode(r) for r in rows}


def count():
    """动作总数（种子数据判断「是否已初始化」用）。"""
    return int(db.query_one(f"SELECT COUNT(*) AS c FROM {TABLE}")["c"])


def create(aid, *, name, category, description, conditions, duration,
           sample_ref, template_type, template_data, created_by, created_at):
    """插入一条。参数全显式——原来那种 11 个位置参数的长元组，
    错位一个不会报错，只会把 sample_ref 写进 template_type。
    """
    db.execute(
        f"INSERT INTO {TABLE} (id, name, category, description, conditions, "
        f"duration, sample_ref, template_type, template_data, created_by, "
        f"created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (aid, name, category, description, db.json_dump(conditions),
         float(duration or 0.0), sample_ref or "", template_type,
         db.json_dump(template_data), created_by, created_at),
    )
    return aid


def update(aid, *, name, category, description, conditions, duration,
           sample_ref, template_type, template_data):
    """整体更新（保持原有语义：调用方先读出旧行，缺字段时回填旧值）。

    刻意不做「只更新传入字段」的 PATCH 语义：原实现就是整体 UPDATE，
    改成局部更新会改变「清空某字段」的行为（局部更新写不进空值）。
    语义变更应该单独一步、单独验证，不夹在搬迁里。
    """
    db.execute(
        f"UPDATE {TABLE} SET name=?, category=?, description=?, conditions=?, "
        f"duration=?, sample_ref=?, template_type=?, template_data=? "
        f"WHERE id=?",
        (name, category, description, db.json_dump(conditions),
         float(duration or 0.0), sample_ref or "", template_type,
         db.json_dump(template_data), aid),
    )


def delete(aid):
    """按 id 删除。"""
    db.execute(f"DELETE FROM {TABLE} WHERE id = ?", (aid,))

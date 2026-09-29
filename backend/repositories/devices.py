"""监控设备仓储（devices）。

`privacy_mask` 在生产表里是 INTEGER（0/1），但调用方与前端按布尔理解。
仓储层做**入参归一**（`1 if truthy else 0`），出参保持原样（0/1 由前端
按真值判断即可）——不在读写两侧都做转换，避免「写进去是 1、读出来是 True」
这种同名字段类型漂移。
"""

from backend import database as db

TABLE = "devices"

COLUMNS = ("id", "name", "type", "url", "location", "status", "privacy_mask",
           "created_at")


def _mask(value):
    """隐私遮挡开关归一化为 0/1。"""
    return 1 if value else 0


def get(did):
    return db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE id = ?", (did,))


def list_all():
    """全部设备，最新在前。"""
    return db.query(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} ORDER BY created_at DESC")


def create(did, *, name, type_, url, location, privacy_mask, created_at,
           status="offline"):
    db.execute(
        f"INSERT INTO {TABLE} (id, name, type, url, location, status, "
        f"privacy_mask, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (did, name, type_, url, location, status, _mask(privacy_mask),
         created_at),
    )
    return did


def find_by_url(url):
    """按接入地址取设备（手机摄像头按地址复用设备记录时用）。"""
    return db.query_one(
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE url = ?", (url,))


def ensure_device(did_factory, *, url, name, type_, location, created_at,
                  status="offline", privacy_mask=True):
    """按 url 复用设备；不存在则新建并返回 id。

    手机摄像头的地址是稳定的（固定端口 + 回环），所以重启服务不该每次都
    多出一条设备记录，否则设备列表很快就会被「手机摄像头」刷屏。
    这个「先查后建」的规则收进仓储，而不是让路由自己写两遍。
    """
    row = find_by_url(url)
    if row:
        return row["id"]
    return create(did_factory(), name=name, type_=type_, url=url,
                  location=location, privacy_mask=privacy_mask,
                  created_at=created_at, status=status)


def update(did, *, name, type_, url, location, privacy_mask):
    db.execute(
        f"UPDATE {TABLE} SET name=?, type=?, url=?, location=?, privacy_mask=? "
        f"WHERE id=?",
        (name, type_, url, location, _mask(privacy_mask), did),
    )


def delete(did):
    db.execute(f"DELETE FROM {TABLE} WHERE id = ?", (did,))

"""仓储层：把 SQL 从路由里收出来，按聚合根分模块。

## 为什么要有这一层

复审（docs/工程与面向对象复审报告.md）的结论是：路由层同时承担了
「HTTP 契约」与「数据访问」两件不相干的事，14 个路由文件里散着 100+ 处 SQL。
代价是具体的、不是风格问题：

- **同一个查询在多处复制**。`SELECT * FROM actions ORDER BY created_at`
  在 5 个文件里各写一遍；改一次取数口径要改 5 处，漏一处不报错。
- **换表结构要动路由**。路由本该只关心「收到什么、返回什么」，
  却得知道列名、JSON 列在哪、该不该 decode。
- **事务无处可放**。多表写要在路由里手写事务，而路由函数是同步直写的，
  加事务得改一大片（见 A6，S9 处理）。

## 约定

- 每个模块对应**一个聚合根**（actions / users / sessions ...），
  文件名即表名前缀。
- 返回**领域形状**的 dict/list，而不是裸行：JSON 列在这里就 decode 好，
  调用方不该知道哪一列是 JSON。
- 保留 `db.query` 的 `?` 占位符风格（`database.convert_placeholders` 负责转 %s），
  与既有代码一致，不引入第二种占位符。
- **不 import 路由，也不 import FastAPI**。仓储只认数据，
  错误用 `NotFoundError` 之类的领域异常表达，由路由翻译成 HTTP 状态码。
  这条边界由 tests/test_architecture.py 的 A1 与本文件的自我约束共同保证。

## 迁移方式（绞杀者）

不是一次性重写：先建仓储、把某个路由切过去、跑测试、删掉旧 SQL。
S6 开始时的顺序就按访问量从核心实体往外推。
"""


class RepositoryError(Exception):
    """仓储层错误的基类。路由负责把它翻译成 HTTP 状态码。"""


class NotFoundError(RepositoryError):
    """按主键取不到记录。

    刻意不返回 None 让调用方判空：判空很容易漏，
    漏了就是一个 AttributeError 变成 500，而不是一个干净的 404。
    """

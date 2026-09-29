"""架构约束：把「骨架该怎么长」写成可执行的检查，而不是文档。

## 为什么要有这个文件

复审的结论是：**骨架能不能保持完善，取决于约束是否可执行，不取决于文档写得多清楚。**
文档会过期、人会忘、新来的人不知道该守什么；而一条测试会一直拦在那里。

本项目已有先例可循——`test_static_consistency.py` 用 AST 做了一次 pyflakes-lite
扫描，全仓库 0 误报，还当场抓出了 `VideoSource` 未导入的真实缺陷。
本文件沿用它同一套手法（纯 AST，不引入第三方依赖）。

## 怎么读这个文件里的 xfail

带 `xfail` 的是**已登记的技术债**：约束是明确的，只是当前代码还没达标。
每完成一步重构就摘掉一个标记，**施工进度因此变成可观测的**。

刻意用 `strict=False`：修好之后变成 XPASS（不报错，但会显示出来），
提醒你回来把标记摘掉，而不是变成一个永远通过的假检查。

| 标记 | 约束 | 由哪一步还债 |
|---|---|---|
| —     | A1 路由层不得出现 SQL | 已完成（S6 引入仓储层，103 处 SQL 全部下沉） |
| —     | A2 视觉层不得 print | 已完成（S4 引入 logging） |
| —     | A3 角色集合只允许在 roles.py 定义 | 已完成（S2） |
| —     | A4 可授权特征集 == 特征向量维度集 | 已完成（S1） |
| xfail | A5 写接口不得用 `payload: dict` | S8 引入 Pydantic 模型 |
| xfail | A6 多表写必须在事务内 | S9 引入 transaction() |
| xfail | A7 MonitorSession 行数上限 | S10 拆解大类 |
| —     | A8 角色集合必须覆盖 config.ROLES | 已完成（S2） |
| —     | A9 匹配器决策只允许一处实现 | 已完成（S5 抽出 matcher_registry） |

## 一条重要的自我约束

**宁可少写几条，也不要写会误报的检查。** 项目已有教训：会误报的检查很快会被
一堆 ignore 加到形同虚设。所以本文件全部判据都是「按 AST 结构看字面量」，
不做语义推断；并且每条判据都有一条 `test_detectors_actually_detect` 元测试兜底，
防止判据被写坏之后整套约束静默空过。
"""
import ast
import os
import re
import textwrap

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_SKIP_DIRS = {".git", ".workbuddy", "__pycache__", "node_modules",
              ".mypy_cache", ".pytest_cache", ".venv", "venv", "env"}

_TREE_CACHE = {}


def _py_files(*subdirs):
    """列出给定目录下的 .py 相对路径（目录不存在则跳过）。

    支持多个目录：根目录下的 CLI 脚本（monitor.py / record_template.py 等）
    与 backend/ 下的模块在架构上地位相同，都得在扫描范围内。
    只扫 backend/ 的写法曾经让 A9 完全失效——合并前那份「第二实现」
    就住在根目录的 monitor.py 里，判据写了却看不见它。
    """
    out = []
    for subdir in subdirs:
        base = os.path.join(_ROOT, subdir)
        if not os.path.isdir(base):
            continue
        for root, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            for f in sorted(files):
                if f.endswith(".py"):
                    rel = os.path.relpath(os.path.join(root, f), _ROOT)
                    out.append(rel.replace(os.sep, "/"))
    return sorted(out)


def _root_scripts():
    """仓库根目录下的 .py 文件（不含 tests/ 与 backend/）。"""
    return sorted(f for f in os.listdir(_ROOT)
                  if f.endswith(".py") and os.path.isfile(
                      os.path.join(_ROOT, f)))


def _tree(rel):
    if rel not in _TREE_CACHE:
        with open(os.path.join(_ROOT, rel), encoding="utf-8") as f:
            _TREE_CACHE[rel] = ast.parse(f.read(), rel)
    return _TREE_CACHE[rel]


_ROUTERS = _py_files("backend/routers")
_VISION = _py_files("backend/vision")
_BACKEND = _py_files("backend")

# 根目录 CLI 脚本 + backend 全量 = 「本项目自己的代码」。
# 架构约束原则上要覆盖整个代码库，只盯 backend/ 会漏掉一半调用方。
_PROJECT = _BACKEND + [f for f in _root_scripts() if f not in _BACKEND]

# 请求路径上的写操作目录。仓储层也必须在列：SQL 搬进仓储之后，
# 「一次请求里写了哪几张表」这件事只有仓储层看得见——只扫路由层会
# 让 A6 静默失效（路由变成一句 `repo.foo()`，判据看不见里面的写）。
_WRITE_PATH_DIRS = ["backend/routers", "backend/services", "backend/repositories"]


# ---------------------------------------------------------------- A1 路由层无 SQL

_SQL_RE = re.compile(
    r"\bSELECT\b[\s\S]{0,120}?\bFROM\b"
    r"|\bINSERT\s+INTO\b"
    r"|\bUPDATE\b[\s\S]{0,120}?\bSET\b"
    r"|\bDELETE\s+FROM\b",
    re.IGNORECASE,
)


def _sql_literal_text(node):
    """从一个 AST 节点里取出「静态可判定」的 SQL 文本。

    认三种形态：
    - `ast.Constant`：直接的字面量（`db.execute("DELETE FROM t WHERE id=?")`）
    - `ast.JoinedStr`：f-string —— 仓储层普遍用 `f"DELETE FROM {TABLE}"`，
      只看 Constant 会把**全部仓储写函数漏掉**（本判据一度因此假绿）
    - `ast.BinOp`：`"DELETE FROM " + TABLE` 这种拼接

    取不出静态文本就返回 None（不猜）——宁可漏报，也不误报。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        # f-string：把字面量片段拼起来即可；插值部分对「是不是 SQL」
        # 这个判断无关（表名在不在，SELECT/INSERT 关键字都已经在字面量里）。
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append(" ")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _sql_literal_text(node.left), _sql_literal_text(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _sql_call_sites(tree):
    """返回 [(行号, sql文本)]：所有传给 execute/query/query_one 的静态 SQL。

    只看**实参位置**，不看全文所有字符串——否则注释与 docstring 里提到
    「SELECT ... FROM」也会被算成违规，判据会退化成需要一堆 ignore 的样子。
    这是 A1 与 A6 共用的底层判据。
    """
    _DB_METHODS = {"execute", "executemany", "query", "query_one"}
    out = []
    for c in ast.walk(tree):
        if not isinstance(c, ast.Call):
            continue
        f = c.func
        name = (f.attr if isinstance(f, ast.Attribute)
                else f.id if isinstance(f, ast.Name) else "")
        if name in _DB_METHODS and c.args:
            text = _sql_literal_text(c.args[0])
            if text and _SQL_RE.search(text):
                out.append((c.lineno, _SQL_RE.search(text).group(0).strip()[:48]))
    return out


def _sql_offenders(rel):
    return [f"行 {ln}: {snippet}"
            for ln, snippet in _sql_call_sites(_tree(rel))]


def test_routers_contain_no_sql():
    """路由层只做 HTTP 契约，SQL 属于仓储层。

    路由直接写 SQL 会让「业务规则」与「存储细节」耦合在一起：
    换表结构要改路由、同一个查询在多处复制（本项目曾出现 4 处重复取数）。

    技术债已于 S6 还清：14 个路由文件的 103 处 SQL 全部下沉到
    `backend/repositories/`。判据保留在此，防止后续改动把它加回来。
    """
    bad = {rel: hits for rel in _ROUTERS
           if (hits := _sql_offenders(rel))}
    assert not bad, (
        "以下路由文件直接包含 SQL，应下沉到 backend/repositories/："
        + "；".join(f"{k} → {v[:2]}" for k, v in bad.items()))


def test_a1_scans_statements_reachable_from_routers():
    """元测试：确认 A1 判据能看见「藏在仓储函数后面的 SQL」。

    路由层清零之后，A1 直接扫描路由文件必然通过——但如果它只能看见
    「路由里写死的 SQL 字符串」，那么任何一处仓储调用都会让它静默失效。
    这里做两层兜底：
    1. 判据必须能识别 f-string SQL（仓储层普遍用 `f"SELECT ... FROM {TABLE}"`）；
    2. 仓库里必须确实存在「写 SQL 的仓储函数」，否则说明下沉根本没发生过。
    """
    # 1) f-string 能识别
    fake = ast.parse('db.execute(f"DELETE FROM {TABLE} WHERE id = ?")')
    assert _sql_call_sites(fake), "判据认不出 f-string SQL —— 会漏掉整个仓储层"

    # 2) 仓储层确实在写 SQL（否则上面那条判据没意义）
    repo_files = _py_files("backend/repositories")
    assert repo_files, "找不到 backend/repositories —— 仓储层不存在"
    total = sum(len(_sql_call_sites(_tree(rel))) for rel in repo_files)
    assert total >= 20, (
        f"仓储层只扫到 {total} 处 SQL，与预期不符："
        f"要么判据失灵，要么下沉没有真正发生")


# ---------------------------------------------------------------- A2 视觉层无 print

def _print_calls(tree):
    return [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == "print"]


def test_vision_layer_does_not_print():
    """视觉层是库代码，输出必须走 logging。

    print 的问题不是风格：无法分级、无法路由到文件、无法结构化检索，
    而且让库函数带上输出副作用（测试要捕获 stdout 才能断言）。
    S4 之前本项目所有关键诊断（模板跳过、失稳帧、观测门控）都是 print，
    生产环境混在 uvicorn stdout 里根本无法检索；现已全部改为 logging，
    并由各入口（run.py、5 个 CLI 脚本、backend.main 的 lifespan）
    调用 logging_setup.setup() 保证命令行下照常可见。

    判据只认 print 的**调用**。`out=print` 这类默认参数引用不算违规：
    phone_cam._print_hint / print_qr 是纯展示器，还刻意留了可注入的 writer
    以便测试。
    """
    bad = {rel: _print_calls(_tree(rel)) for rel in _VISION
           if _print_calls(_tree(rel))}
    assert not bad, (
        "以下视觉层文件仍在使用 print，应改用 logging.getLogger(__name__)："
        + "；".join(f"{k} 共 {len(v)} 处" for k, v in bad.items()))


# ---------------------------------------------------------------- A3 角色集合单一定义

_ROLE_STRINGS = {"admin", "nursing_student", "long_term_caregiver",
                 "elderly_caregiver", "elderly_service_teacher"}

_ALLOWED_ROLE_SOURCE = {"backend/roles.py"}


def _collection_role_literals(tree):
    """返回 [(行号, [角色名...])] —— 只认 set/list/tuple **字面量**。

    刻意不认「单个角色字面量的比较」（`user["role"] == "admin"`）：
    那类写法不构成「集合被重复定义」，扫它只会产生大量误报。
    判定门槛是「同一个集合字面量里出现 ≥2 个角色名」。
    """
    out = []
    for n in ast.walk(tree):
        if isinstance(n, (ast.Set, ast.List, ast.Tuple)):
            vals = {e.value for e in n.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            roles = vals & _ROLE_STRINGS
            if len(roles) >= 2:
                out.append((n.lineno, sorted(roles)))
    return out


def test_role_sets_defined_only_in_roles_module():
    """角色集合只能有一处定义。

    此前同一组集合在 tasks / assessment / monitoring / training 四处各定义一份，
    值完全相同但分头维护——改一处漏三处不会报错，只会让权限出现**静默的不一致**。
    """
    bad = []
    for rel in _BACKEND:
        if rel in _ALLOWED_ROLE_SOURCE:
            continue
        for lineno, roles in _collection_role_literals(_tree(rel)):
            bad.append(f"{rel}:{lineno} 定义了角色集合 {roles}")
    assert not bad, (
        "以下位置重复定义了角色集合，应改为 from backend.roles import ...："
        + "；".join(bad))


# ---------------------------------------------------------------- A4 特征集一致性

def test_rule_authorable_joints_match_feature_vector():
    """规则可引用的关节特征，必须与序列模板的 2d 特征向量维度**完全一致**。

    这是一条已经发生过漂移的等式：`actions.JOINT_FIELDS` 曾少一个 `head_height`，
    于是 `pose_engine` 在算它、`FEATURE_ORDER` 在用它，
    但用户**写不出**针对它的规则（条件里的 joint 校验会拒掉）——
    一个纯粹因为「同一份特征集被手工维护在多处」而产生的功能缺口。
    """
    from backend.routers.actions import JOINT_FIELDS
    from backend.vision.template_matcher import FEATURE_ORDER

    declared = {f["key"] for f in JOINT_FIELDS}
    expected = set(FEATURE_ORDER)
    assert declared == expected, (
        f"可授权特征与特征向量维度不一致。"
        f"仅声明未实现：{sorted(declared - expected)}；"
        f"仅实现未声明（用户写不出规则）：{sorted(expected - declared)}")


# ---------------------------------------------------------------- A5 请求契约

def _dict_annotated_params(tree):
    out = []
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for a in (*n.args.posonlyargs, *n.args.args, *n.args.kwonlyargs):
                if isinstance(a.annotation, ast.Name) and a.annotation.id == "dict":
                    out.append((n.name, a.arg, n.lineno))
    return out


def test_write_endpoints_declare_a_schema():
    """写接口必须用请求模型，而不是裸 dict。

    裸 dict 的代价：没有类型校验、没有 OpenAPI 契约、校验靠手写且各处宽严不一
    （`register` 校验了长度与角色白名单，`create_action` 连 duration 都没校验）。

    S8 已还清：13 个路由文件、23 处 payload: dict 全部换成 backend.schemas 里的
    模型，故本判据不再 xfail。
    """
    bad = {}
    for rel in _ROUTERS:
        hits = [f"{fn}({arg}) 行 {ln}" for fn, arg, ln in
                _dict_annotated_params(_tree(rel))]
        if hits:
            bad[rel] = hits
    assert not bad, (
        "以下写接口仍使用裸 dict 作为请求体，应改为 Pydantic 模型："
        + "；".join(f"{k} → {len(v)} 处" for k, v in bad.items()))


# A5 的扫描覆盖面：判据只看「注解是 ast.Name 且 id == 'dict'」。
# 如果哪天有人把请求体写成 `payload: Dict[str, Any]`（typing.Dict）或
# `payload: dict | None`（BinOp），上面那条判据**看不见**——这是范围失效。
# 这条元测试把这两种形态也纳入，防止判据被绕过。
def _loose_request_body_params(tree):
    """比 _dict_annotated_params 更宽的识别：dict / Dict[...] / dict|None。"""
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for a in (*n.args.posonlyargs, *n.args.args, *n.args.kwonlyargs):
            ann = a.annotation
            if ann is None:
                continue
            if isinstance(ann, ast.Name) and ann.id in ("dict", "Dict"):
                out.append((n.name, a.arg, n.lineno))
            elif isinstance(ann, ast.Subscript) and isinstance(ann.value, ast.Name) \
                    and ann.value.id in ("dict", "Dict"):
                out.append((n.name, a.arg, n.lineno))
            elif isinstance(ann, ast.BinOp):
                flat = [x for x in ast.walk(ann) if isinstance(x, ast.Name)]
                if any(x.id in ("dict", "Dict") for x in flat):
                    out.append((n.name, a.arg, n.lineno))
    return out


def test_a5_scans_loose_dict_annotations():
    """元测试：判据能认出 Dict[str, Any] / dict|None 这类等价写法。"""
    src = textwrap.dedent('''
        def a(payload: dict): pass
        def b(payload: Dict[str, Any]): pass
        def c(payload: dict | None): pass
        def d(payload: ActionPayload): pass
    ''')
    tree = ast.parse(src)
    names = {fn for fn, _arg, _ln in _loose_request_body_params(tree)}
    assert names == {"a", "b", "c"}, f"漏识别了 {({'a','b','c'} - names)}"


def test_no_router_uses_loose_dict_request_body():
    """路由层不得以任何等价写法声明裸 dict 请求体。"""
    bad = {}
    for rel in _ROUTERS:
        hits = [f"{fn}({arg}) 行 {ln}" for fn, arg, ln in
                _loose_request_body_params(_tree(rel))]
        if hits:
            bad[rel] = hits
    assert not bad, (
        "以下接口用了裸 dict 的等价写法作为请求体："
        + "；".join(f"{k} → {v}" for k, v in bad.items()))


# ---------------------------------------------------------------- A6 多表写要事务

_WRITE_SQL_RE = re.compile(r"\b(INSERT|UPDATE|DELETE)\b", re.IGNORECASE)
_TX_NAMES = {"transaction", "tx"}


def _writes_things(fn_node):
    """该函数体内是否出现写库语句（INSERT/UPDATE/DELETE 传给 execute）。"""
    for c in ast.walk(fn_node):
        if not isinstance(c, ast.Call):
            continue
        f = c.func
        name = (f.attr if isinstance(f, ast.Attribute)
                else f.id if isinstance(f, ast.Name) else "")
        if name in ("execute", "executemany") and c.args:
            text = _sql_literal_text(c.args[0])
            if text and _WRITE_SQL_RE.search(text):
                return True
    return False


def _repo_write_functions():
    """仓储层里「会写库」的函数名集合。

    形如 `{"classes.remove_all_members", "users.delete", ...}`，
    以 `模块.函数` 为键，避免不同仓储的同名函数（如都叫 `delete`）互相污染。
    """
    out = set()
    for rel in _py_files("backend/repositories"):
        mod = os.path.basename(rel)[:-3]
        for n in ast.walk(_tree(rel)):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and _writes_things(n):
                out.add(f"{mod}.{n.name}")
    return out


def _callee_name(call_node):
    """把 `classes_repo.remove_all_members(cid)` 解析成 `classes.remove_all_members`。

    返回 None 表示认不出来（不猜）。仓储模块在调用方一侧通常以 `xxx_repo`
    为别名导入，所以这里按「别名去 _repo 后缀 == 模块名」匹配。
    """
    f = call_node.func
    if not isinstance(f, ast.Attribute):
        return None
    if not isinstance(f.value, ast.Name):
        return None
    alias = f.value.id
    mod = alias[:-5] if alias.endswith("_repo") else alias
    return f"{mod}.{f.attr}"


def _is_a_write(node, repo_writes):
    """这个调用节点是不是一次写库。"""
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    name = (f.attr if isinstance(f, ast.Attribute)
            else f.id if isinstance(f, ast.Name) else "")
    if name in ("execute", "executemany") and node.args:
        text = _sql_literal_text(node.args[0])
        return bool(text and _WRITE_SQL_RE.search(text))
    return _callee_name(node) in repo_writes


def _writes_outside_tx(node, repo_writes, in_tx=False):
    """沿控制流求「**不在事务内**执行的最大写次数」。

    与「有没有出现过 transaction」的区别很关键：后者会把

        def f():
            m.delete(x)              # 事务外
            with db.transaction():
                n.delete(x)

    判成合规（因为函数里确实出现过 `transaction`）。这里逐层携带
    `in_tx` 状态：进入 `with db.transaction():` 的 body 时置真，于是
    只有**真正落在事务块外**的写才计入。

    `with` 块内是嵌套函数时不算（另一作用域）；`with` 的上下文表达式
    本身（`db.transaction()` 那个调用）不是写操作，不影响计数。
    """
    def walk_block(stmts, in_tx):
        acc = 0
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue  # 另一作用域
            if isinstance(st, ast.If):
                acc += max(walk_block(st.body, in_tx),
                           walk_block(st.orelse, in_tx))
                continue
            if isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
                acc += max(walk_block(st.body, in_tx),
                           walk_block(st.orelse, in_tx))
                continue
            if isinstance(st, ast.Try):
                branch = [walk_block(st.body, in_tx)]
                branch += [walk_block(h.body, in_tx) for h in st.handlers]
                acc += max(branch) + walk_block(st.orelse, in_tx) \
                    + walk_block(st.finalbody, in_tx)
                continue
            if isinstance(st, (ast.With, ast.AsyncWith)):
                # 事务块？则块内的写不算「事务外」。
                inner = in_tx or _is_tx_with(st)
                acc += walk_block(st.body, inner)
                continue
            # 普通语句：数它内部的写调用，且只在「不在事务内」时计入。
            if not in_tx:
                for sub in ast.walk(st):
                    if _is_a_write(sub, repo_writes):
                        acc += 1
        return acc

    return walk_block(node, in_tx)


def _is_tx_with(stmt):
    """这个 with 语句是不是 `with db.transaction():`。"""
    for item in stmt.items:
        ctx = item.context_expr
        if not isinstance(ctx, ast.Call):
            continue
        f = ctx.func
        name = (f.attr if isinstance(f, ast.Attribute)
                else f.id if isinstance(f, ast.Name) else "")
        if name in _TX_NAMES:
            return True
    return False


def _multi_write_without_tx(tree, repo_writes=frozenset()):
    """返回 [(函数名, 行号, 写语句数)]：同一函数里 ≥2 次写库但没开事务。

    **写库** 有两种形态，两种都要认：
    1. 直接的字面量 SQL 传给 `execute`（仓储层内部就是这个样子）；
    2. 调用仓储里已知会写库的函数（路由层搬走 SQL 之后就只剩这一种）。

    只认第 1 种会让 A6 在「SQL 下沉到仓储」这一步之后静默失效——
    路由里那句 `db.execute("DELETE FROM classes ...")` 变成了
    `classes_repo.remove_all_members(cid)`，判据数不到，违规凭空消失。

    两个精度要求：
    - 计数按**控制流**：互斥分支（`if/else`）不累加，只取较大值；
    - 计数按**事务块**：包在 `with db.transaction():` 里的写不算违规，
      但**块外的写照常算**——不能因为函数里出现过 transaction 就整段放过。
    """
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        writes = _writes_outside_tx(n.body, repo_writes)
        if writes >= 2:
            out.append((n.name, n.lineno, writes))
    return out


def test_multi_table_writes_are_atomic():
    """同一请求内的多表写必须原子。

    数据层每条语句单独 commit，于是「删用户」这种三步操作中途失败会留下
    不一致状态（用户删了、会话还在 → 幽灵登录态）。

    技术债已于 S9 还清：`delete_user`（3 张表）与 `delete_class`（2 张表）
    都包进了 `with db.transaction():`。判据保留在此，防止后续新增的多表写
    绕过事务。
    """
    files = [rel for d in _WRITE_PATH_DIRS for rel in _py_files(d)]
    repo_writes = _repo_write_functions()
    bad = []
    for rel in files:
        for fn, ln, writes in _multi_write_without_tx(_tree(rel), repo_writes):
            bad.append(f"{rel}:{ln} {fn}() 有 {writes} 次写库但未开事务")
    assert not bad, "以下多表写需要包进 db.transaction()：" + "；".join(bad)


def test_a6_write_counter_handles_control_flow():
    """元测试：A6 的写次数计数必须区分「顺序」与「互斥」与「事务内外」。

    这三条精度都是**踩过坑才加上**的，任何一条退化都会让 A6 变成误报源
    或假绿源：

    - 简单累加（不按控制流）会把 `if/else` 里的 upsert 误报成多表写
      （`settings.upsert_setting` 就撞上过）；
    - 只看「函数内是否出现过 transaction」会把「事务外 2 次写 + 事务内 1 次」
      整段放过——真实的漏洞样子是「事务块包了一半」。
    """
    rw = {"m.delete", "n.delete"}

    def count(src):
        hits = _multi_write_without_tx(ast.parse(src), rw)
        return hits[0][2] if hits else 0

    # 顺序执行：相加
    assert count("def f(x):\n    m.delete(x)\n    n.delete(x)\n") == 2
    # if/else 互斥：取较大值（都只写 1 次 → 0）
    assert count("def f(x):\n    if x:\n        m.delete(x)\n"
                 "    else:\n        n.delete(x)\n") == 0
    # 顺序 + 循环体（循环按一次计）：1 + 2 = 3
    assert count("def f(xs):\n    m.delete(1)\n    for x in xs:\n"
                 "        m.delete(x)\n        n.delete(x)\n") == 3
    # 全包事务：合规
    assert count("def f(x):\n    with db.transaction():\n"
                 "        m.delete(x)\n        n.delete(x)\n") == 0
    # 事务只包了一半：块外的 2 次写仍要报
    assert count("def f(x):\n    m.delete(x)\n    n.delete(x)\n"
                 "    with db.transaction():\n        m.delete(x)\n") == 2
    # 块外 1 次 + 块内 1 次：事务外的写只有 1 次，不足 2 → 不报
    assert count("def f(x):\n    m.delete(x)\n"
                 "    with db.transaction():\n        n.delete(x)\n") == 0


# ---------------------------------------------------------------- A7 上帝类上限

def _class_body_lines(rel, class_name):
    for n in ast.walk(_tree(rel)):
        if isinstance(n, ast.ClassDef) and n.name == class_name:
            return n.end_lineno - n.lineno + 1
    return None


@pytest.mark.xfail(reason="技术债：MonitorSession 仍是上帝类，S10 拆解后摘掉",
                   strict=False)
def test_monitor_session_is_not_a_god_class():
    """单个类的行数是「职责是否过载」最廉价的可观测代理指标。

    当前 MonitorSession 一肩挑起视频 I/O、引擎持有、两类匹配器、宽高比方案、
    门控、JPEG 编码、状态存储、预警计算、落库、评估编排——任何一处算法改动
    都要在一个巨型方法里找插入点。
    """
    rel = "backend/vision/monitor_session.py"
    lines = _class_body_lines(rel, "MonitorSession")
    assert lines is not None, f"{rel} 里找不到 MonitorSession"
    assert lines <= 150, (
        f"MonitorSession 有 {lines} 行（上限 150），职责已过载。"
        f"按施工方案 S10 逐步抽离：PreviewEncoder → SessionState → "
        f"MatcherRegistry → FramePipeline → SessionRecorder。")


# ---------------------------------------------------------------- A8 角色与展示一致

def test_roles_cover_config_roles():
    """授权用的角色集合必须与展示用的 config.ROLES 覆盖同一批角色。

    防止以后新增角色时只改了 config.ROLES（界面能选）而忘了加到分组集合里
    ——那种情况的表现是「新角色登录后什么权限都没有」，且不会报错。
    """
    import config
    from backend import roles

    declared = set(roles.TEACHER_ROLES) | set(roles.STUDENT_ROLES)
    assert declared == set(config.ROLES), (
        f"角色分组与 config.ROLES 不一致。"
        f"仅 config 有：{sorted(set(config.ROLES) - declared)}；"
        f"仅分组有：{sorted(declared - set(config.ROLES))}")
    assert not (set(roles.TEACHER_ROLES) & set(roles.STUDENT_ROLES)), \
        "教师与学员角色不应重叠"


# ---------------------------------------------------------------- A9 决策只有一份

_TEMPLATE_DATA_KEYS = {"vectors", "excluded_dims", "engine_mode"}

_DECISION_SOURCE = "backend/vision/matcher_registry.py"


def _reads_template_data(tree):
    """函数里是否出现了「读取模板数据」的特征键字面量。

    判据只认**字面量键名**（`td.get("vectors")` 这类），不做数据流分析。
    这是有意的保守取舍：本文件的总原则是宁可少写几条，
    也不要写会误报的检查——会误报的约束很快会被 ignore 加到形同虚设。

    实测这个粒度已经够用：合并前 monitor_session 与 monitor.py 的
    两份实现都要读 `vectors` / `excluded_dims` / `engine_mode` 三个键，
    而且是**多键命中**；纯粹"路过"某个键的单次使用不会出现。
    """
    hits = set()
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get" and n.args
                and isinstance(n.args[0], ast.Constant)
                and isinstance(n.args[0].value, str)
                and n.args[0].value in _TEMPLATE_DATA_KEYS):
            hits.add(n.args[0].value)
    return hits


def test_matcher_decision_lives_in_one_place():
    """「动作列表 → 匹配器」的决策只允许有一份实现。

    ## 这条约束是怎么来的

    S5 之前这段逻辑在 `monitor_session._build_matchers`（平台）与
    `monitor.py:build_matchers`（命令行）各写了一遍，**并且已经分叉出四处**：
    engine_mode 一处是参数一处硬编码、IMAGE 重录建议只有一边有、
    关节告警一处独立函数一处内联、修复建议措辞一处说「重启」一处说「--space」。

    分叉的症状恰恰是本项目最难查的那种：两边都跑得通、都不报错，
    只是结论不同——「命令行能识别、平台里识别不出」。

    合并完成（S5）后，这条约束负责让它**不可能再分叉回去**。

    阈值取 2 是因为一份完整实现至少要读 vectors 和 excluded_dims
    （engine_mode 只在含 IMAGE 模板时才会被读到，不强制）。

    **扫描范围必须是整个项目而是不只 backend/**：合并前那份第二实现
    就在根目录的 monitor.py 里。判据最初写成只扫 backend/ 时，
    变异验证（往 monitor.py 注入一份实现）依然通过——约束形同虚设。
    这类「范围失效」比判据写错更隐蔽，所以另有
    `test_architecture_scan_covers_the_backend` 兜底。
    """
    bad = []
    for rel in _PROJECT:
        if rel == _DECISION_SOURCE:
            continue
        keys = _reads_template_data(_tree(rel))
        if len(keys) >= 2:
            bad.append(f"{rel} 读取了模板数据 {sorted(keys)}")
    assert not bad, (
        "以下位置疑似又实现了一份匹配器构建逻辑，应改为调用 "
        f"backend/vision/matcher_registry.build()：" + "；".join(bad))


# ---------------------------------------------------------------- 元测试
def test_architecture_scan_covers_the_backend():
    """防止扫描范围失效导致整套约束静默空过。"""
    assert len(_BACKEND) > 25, f"只扫到 {len(_BACKEND)} 个后端文件，范围疑似失效"
    for need in ("backend/routers/monitoring.py", "backend/roles.py",
                 "backend/vision/monitor_session.py",
                 "backend/vision/pose_engine.py"):
        assert need in _BACKEND, f"{need} 不在扫描范围内"
    assert _py_files("backend/routers"), "路由目录没扫到文件"


def test_architecture_scan_includes_root_scripts():
    """根目录的 CLI 脚本也必须在扫描范围内。

    ## 这条是踩出来的

    A9 第一版只扫 `backend/`，变异验证时往根目录的 monitor.py 注入了一份
    「第二实现」，A9 依然通过——因为那份文件从头到尾没被看过。
    「约束写了但范围没覆盖到目标文件」比「判据写错」更隐蔽：
    判据本身是对的（单测过），只是永远没有机会执行。

    monitor.py 尤其要紧：合并前的第二份匹配器实现就在它里面。
    """
    for need in ("monitor.py", "record_template.py", "calibrate_template.py",
                 "calibrate_rule.py", "check_source.py", "run.py"):
        assert need in _PROJECT, f"根目录脚本 {need} 不在扫描范围内"
    assert len(_PROJECT) > len(_BACKEND), "扫描范围疑似又缩回 backend/ 了"


def test_detectors_actually_detect():
    """元测试：确认每条判据本身没写坏。

    没有这一条的话，判据写错（例如正则少了个转义）会让对应约束
    永远通过——它比没有约束更糟，因为它给出「这块已钉住」的错觉。
    """
    # A1
    assert _SQL_RE.search("SELECT * FROM users WHERE id = %s")
    assert _SQL_RE.search("UPDATE users SET name = %s WHERE id = %s")
    assert _SQL_RE.search("DELETE FROM sessions WHERE token = ?")
    assert _SQL_RE.search("INSERT INTO audit_logs (id) VALUES (?)")
    assert not _SQL_RE.search("请选择有效的护理流程")

    # A2
    assert _print_calls(ast.parse("print('x')"))
    assert not _print_calls(ast.parse("logger.info('x')"))

    # A3
    assert _collection_role_literals(
        ast.parse('X = {"admin", "elderly_service_teacher"}'))
    assert _collection_role_literals(
        ast.parse('X = ["admin", "elderly_service_teacher"]'))
    assert not _collection_role_literals(ast.parse('X = {"admin"}'))
    assert not _collection_role_literals(
        ast.parse('X = [r for r in ROLES if r != "admin"]'))

    # A5
    assert _dict_annotated_params(ast.parse("def f(payload: dict): pass"))
    assert not _dict_annotated_params(ast.parse("def f(payload: ActionIn): pass"))

    # A6
    assert _multi_write_without_tx(ast.parse(
        "def f():\n"
        "    db.execute('INSERT INTO a VALUES (1)')\n"
        "    db.execute('DELETE FROM b')\n"))
    assert not _multi_write_without_tx(ast.parse(
        "def f():\n"
        "    with db.transaction() as tx:\n"
        "        tx.execute('INSERT INTO a VALUES (1)')\n"
        "        tx.execute('DELETE FROM b')\n"))

    # A7
    assert _class_body_lines("backend/vision/monitor_session.py",
                             "MonitorSession") > 0

    # A9：单键读不算、多键读才算；其它 .get 完全不认
    assert _reads_template_data(ast.parse(
        'td.get("vectors")')) == {"vectors"}
    assert len(_reads_template_data(ast.parse(
        'td.get("vectors")\ntd.get("excluded_dims")'))) == 2
    assert not _reads_template_data(ast.parse('a.get("name")'))
    assert not _reads_template_data(ast.parse('db.query_one("SELECT 1")'))

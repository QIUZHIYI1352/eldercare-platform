"""S4 引入的日志配置：约束与关键性质。

视觉层此前有 42 处 print，S4 全部改为 logging。改造本身很简单，
**真正的风险在于「看似换完了，实际输出没了」**：

- handler 若挂在 root，第三方库（mediapipe / urllib3）的 INFO 会淹没本项目日志；
- handler 若在构造时绑死当时的 sys.stdout，pytest 替换 stdout 后日志会
  绕过捕获漏到真实终端，而断言里什么也看不到；
- 命令行入口若不调用 setup()，那些原本是 print 的诊断信息会**静默消失**
  ——正是本项目最忌讳的失效方式。

所以下面几条断言的都是「静默失效」的防线，不是风格洁癖。
"""
import io
import logging
import os
import re
import sys

from backend import logging_setup


def teardown_function(_fn):
    """每条用例之后都还原，避免 handler 泄漏到别的测试。"""
    logging_setup.reset()


def test_default_format_matches_print():
    """默认只输出消息本身：CLI 输出与改造前逐字相同，用户习惯不被破坏。"""
    logging_setup.reset()
    buf = io.StringIO()
    logging_setup.setup(stream=buf)

    logging.getLogger("backend.vision.demo").info(
        "  [失稳帧] 第 1 帧测量崩坏，已按预测值修复：x")

    assert buf.getvalue() == "  [失稳帧] 第 1 帧测量崩坏，已按预测值修复：x\n"


def test_setup_is_idempotent():
    """重复调用不叠加 handler（服务端与 CLI 可能各调一次）。"""
    logging_setup.reset()
    logger = logging_setup.setup(stream=io.StringIO())
    before = len(logger.handlers)

    logging_setup.setup(stream=io.StringIO())

    assert len(logger.handlers) == before


def test_handler_is_on_backend_namespace_not_root():
    """挂 root 会把第三方库的 INFO 一并放出来，噪音淹没真正有用的信息。"""
    logging_setup.reset()
    logging_setup.setup(stream=io.StringIO())

    mine = logging.getLogger("backend").handlers[-1]
    assert mine not in logging.getLogger().handlers


def test_records_propagate_so_caplog_can_catch(caplog):
    """propagate 保持 True，测试才能断言「日志记录」而不是「标准输出」。"""
    logging_setup.reset()
    logging_setup.setup(stream=io.StringIO())

    with caplog.at_level(logging.INFO, logger="backend.vision.demo"):
        logging.getLogger("backend.vision.demo").warning("模板跳过")

    assert any(r.getMessage() == "模板跳过" for r in caplog.records), \
        "日志没传播到 root，caplog 抓不到"


def test_dynamic_stream_resolves_stdout_on_every_write(monkeypatch):
    """这条性质是「pytest 下能被捕获」的全部依据。

    若改成在构造时绑定 sys.stdout，pytest 替换 stdout 之后，
    日志会绕过捕获直接漏到真实终端——一跑测试就满屏诊断信息。
    """
    a, b = io.StringIO(), io.StringIO()
    stream = logging_setup._DynamicStream()

    monkeypatch.setattr(sys, "stdout", a)
    stream.write("一\n")
    monkeypatch.setattr(sys, "stdout", b)
    stream.write("二\n")

    assert a.getvalue() == "一\n"
    assert b.getvalue() == "二\n"


def test_env_vars_override_level_and_format(monkeypatch):
    """容器/生产环境不必改代码就能切到带时间与级别的格式。"""
    logging_setup.reset()
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("LOG_FORMAT", "%(levelname)s|%(message)s")
    buf = io.StringIO()

    logger = logging_setup.setup(stream=buf)
    logging.getLogger("backend.demo").debug("x")

    assert logger.level == logging.DEBUG
    assert buf.getvalue() == "DEBUG|x\n"


def test_reset_removes_handler():
    logging_setup.reset()
    logging_setup.setup(stream=io.StringIO())
    assert logging.getLogger("backend").handlers

    logging_setup.reset()
    assert not logging.getLogger("backend").handlers


def test_cli_entry_points_configure_logging():
    """所有会触发视觉层输出的入口都必须调用 setup()。

    没有这一条，「S4 换完了」这件事在命令行下会表现为
    「模板跳过 / 失稳帧 / 观测门控的提示全没了」，而且不报任何错。
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    entries = ("monitor.py", "record_template.py", "calibrate_template.py",
               "calibrate_rule.py", "check_source.py", "run.py",
               "backend/main.py", "backend/vision/phone_cam.py")
    missing = []
    for rel in entries:
        with open(os.path.join(root, rel), encoding="utf-8") as f:
            src = f.read()
        if not re.search(r"logging_setup\.setup\(\)", src):
            missing.append(rel)
    assert not missing, (
        "以下入口会经视觉层产生诊断输出，但没有配置本项目日志；"
        "改造后那些信息会静默消失：" + "、".join(missing))

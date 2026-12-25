"""日志配置：把视觉层的 print 收进标准 logging。

## 为什么必须做这一步（不只是"风格问题"）

视觉层此前有 42 处 print。问题不在好看与否：

- **无法分级**：失稳帧计数（正常运行信息）与「模板版本不符、已被跳过」
  （配置错误）混在同一档输出里，没有人能筛。
- **无法路由**：全部落在进程 stdout 里，进不了文件、进不了采集系统。
- **库函数带输出副作用**：`frame_norm.describe()` 这类纯计算函数直接写 stdout，
  测试只能靠捕获标准输出断言（本仓库确实有这么一条）。

## 默认格式与 print 逐字一致

默认 `%(message)s`，即**只输出消息本身**。这样 CLI
（monitor.py / record_template.py / calibrate_*.py / check_source.py）
的输出与改造前完全一致，用户既有习惯不被破坏。

要服务端风格（带时间与级别）用环境变量覆盖，不用改代码：

    LOG_FORMAT='%(asctime)s %(levelname)s %(name)s: %(message)s'
    LOG_LEVEL=DEBUG

## 为什么 handler 挂在自己的命名空间上

挂在 `backend` 这个 logger 上，而不是 root：
root 上挂 handler 会把第三方库（mediapipe / urllib3 等）的 INFO 一并放出来，
噪音会立刻淹没真正有用的信息。挂 `backend` 则只影响本项目的日志。

同时保持 `propagate=True`：记录继续向上传播，pytest 的 `caplog`
（它挂在 root 上）因此可以捕获到，测试就能断言"日志记录"而不是"标准输出"。
"""
import logging
import os
import sys

# 本项目所有 logger 的共同前缀（backend.vision.pose_engine 等都在它下面）
LOGGER_ROOT = "backend"

DEFAULT_FORMAT = "%(message)s"

_handler = None


class _DynamicStream:
    """每次写入时**重新解析** sys.stdout 的流代理。

    直接用 `StreamHandler(sys.stdout)` 会在构造时把当时那个流对象绑死。
    在 pytest 下这很要命：它会在每个用例前后替换 sys.stdout 来捕获输出，
    被绑死的旧对象会让日志**绕过捕获、漏到真实终端上**，
    于是一跑测试就满屏诊断信息，而断言里什么也看不到。

    改成写的时候再取 `sys.stdout`，两种场景同时正确：
    CLI 下正常输出，pytest 下被正常捕获。
    """

    def write(self, msg):
        try:
            sys.stdout.write(msg)
        except Exception:
            pass

    def flush(self):
        try:
            sys.stdout.flush()
        except Exception:
            pass


def setup(level=None, fmt=None, stream=None):
    """配置本项目日志。幂等：重复调用不会叠加 handler。

    level / fmt 未显式传入时读环境变量 LOG_LEVEL / LOG_FORMAT。
    """
    global _handler
    logger = logging.getLogger(LOGGER_ROOT)
    if _handler is not None:
        return logger

    if level is None:
        level = (os.environ.get("LOG_LEVEL") or "INFO").strip().upper()
    if fmt is None:
        fmt = os.environ.get("LOG_FORMAT") or DEFAULT_FORMAT

    handler = logging.StreamHandler(stream if stream is not None else _DynamicStream())
    try:
        formatter = logging.Formatter(fmt)
    except ValueError:
        formatter = logging.Formatter(DEFAULT_FORMAT)
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.setLevel(level)
    _handler = handler
    return logger


def get_logger(name):
    """取本项目命名空间下的 logger（用模块 __name__ 即可）。"""
    return logging.getLogger(name)


def reset():
    """移除本项目的 handler（测试用，避免用例之间互相影响）。"""
    global _handler
    logger = logging.getLogger(LOGGER_ROOT)
    if _handler is not None:
        logger.removeHandler(_handler)
        _handler = None
    logger.setLevel(logging.NOTSET)

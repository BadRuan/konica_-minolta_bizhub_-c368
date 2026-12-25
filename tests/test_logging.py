# tests/test_logging.py
"""应用日志配置：app 命名空间必须能输出 INFO（不被根 logger 的 WARNING 吞掉）。"""

import logging


def test_app_logger_emits_info():
    """导入入口即配置 app logger：INFO 级别 + 有 stderr handler + 不向上重复传播。"""
    import app.main  # noqa: F401 —— 导入副作用完成配置

    app_logger = logging.getLogger("app")
    assert app_logger.level == logging.INFO
    assert app_logger.handlers
    assert app_logger.propagate is False


def test_app_logger_is_info_enabled():
    import app.main  # noqa: F401

    assert logging.getLogger("app.repository.jobs").isEnabledFor(logging.INFO)

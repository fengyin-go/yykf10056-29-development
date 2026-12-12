"""测试支撑：在隔离模式（-I）下引导导入路径，并提供独立仓库重置。"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import store as store_module  # noqa: E402


def reset_store(prefix: str) -> str:
    """把全局 store 单例切到全新临时 sqlite，返回库路径。"""
    path = os.path.join(tempfile.mkdtemp(prefix=prefix), "workbench.sqlite3")
    os.environ["WORKBENCH_DB"] = path
    store_module.store.__init__()
    return path

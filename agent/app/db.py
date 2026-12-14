# agent/app/db.py
# sqlite3 共享 Node 端 DB, WAL + busy_timeout + check_same_thread=False
# R-1 风险: Python/Node 锁冲突, 已在 config.py 文档说明

import sqlite3
import threading
from typing import Optional
from contextlib import contextmanager
from .config import get_settings

_local = threading.local()


def _make_conn() -> sqlite3.Connection:
    settings = get_settings()
    conn = sqlite3.connect(
        settings.db_path,
        check_same_thread=False,  # FastAPI 多线程
        timeout=30.0,  # SQLITE_BUSY 时等 30s
        isolation_level=None  # autocommit, 显式 BEGIN/COMMIT
    )
    conn.execute('PRAGMA journal_mode = WAL;')
    conn.execute('PRAGMA busy_timeout = 5000;')
    conn.execute('PRAGMA foreign_keys = ON;')
    conn.row_factory = sqlite3.Row
    return conn


def get_db() -> sqlite3.Connection:
    """每线程一个连接"""
    if not hasattr(_local, 'conn') or _local.conn is None:
        _local.conn = _make_conn()
    return _local.conn


@contextmanager
def transaction():
    """显式事务, 出错回滚"""
    conn = get_db()
    try:
        conn.execute('BEGIN')
        yield conn
        conn.execute('COMMIT')
    except Exception:
        conn.execute('ROLLBACK')
        raise


def get_ai_config() -> dict:
    """读 ai_config (id=1)"""
    conn = get_db()
    row = conn.execute('SELECT * FROM ai_config WHERE id=1').fetchone()
    if not row:
        return {}
    return dict(row)


def close_db():
    if hasattr(_local, 'conn') and _local.conn is not None:
        _local.conn.close()
        _local.conn = None

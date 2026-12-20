# -*- coding: utf-8 -*-
"""
SQLite 访问层：线程独立连接、手动事务、WAL 模式。
"""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "resume.db"

_local = threading.local()
_lock = threading.Lock()
_all_conns = []  # 便于测试切换数据库时统一关闭


def configure(path):
    """覆盖数据库路径（测试用临时文件）。"""
    global DB_PATH
    with _lock:
        DB_PATH = Path(path)
        for conn in list(_all_conns):
            try:
                conn.close()
            except Exception:
                pass
        _all_conns.clear()
    try:
        _local.conn = None
    except Exception:
        pass


def get_conn():
    conn = getattr(_local, "conn", None)
    if conn is not None:
        return conn
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None  # 手动管理事务
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    _local.conn = conn
    with _lock:
        _all_conns.append(conn)
    return conn


def init_db():
    conn = get_conn()
    conn.execute("PRAGMA journal_mode=WAL")
    schema_path = Path(__file__).resolve().parent / "schema.sql"
    sql = schema_path.read_text(encoding="utf-8")
    conn.executescript(sql)
    # executescript 可能隐式提交并改变状态，确保连接仍处于自动提交模式
    conn.isolation_level = None


@contextmanager
def tx(immediate=False):
    conn = get_conn()
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    else:
        if conn.in_transaction:
            conn.execute("COMMIT")


def query_one(sql, params=()):
    return get_conn().execute(sql, params).fetchone()


def query_all(sql, params=()):
    return get_conn().execute(sql, params).fetchall()


def execute(sql, params=()):
    return get_conn().execute(sql, params)


def close_thread_conn():
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        _local.conn = None

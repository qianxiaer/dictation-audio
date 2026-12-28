#!/usr/bin/env python3
"""数据库连接泄漏回归：with db() 退出必须关闭连接。

背景：sqlite3.Connection.__exit__ 只 commit/rollback 不 close，
每请求泄漏一个连接，长期运行耗尽文件描述符致站点 500
（2026-12-26 服务器实测）。修复：_ClosingConnection 覆写 __exit__。
运行：python3 backend/test_db_connection_leak.py
"""
import os, pathlib, sqlite3, sys, tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="dict-leak-")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import app as A  # noqa: E402

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


def fd_count():
    return len(os.listdir("/proc/self/fd"))


A.init_db()

# WAL 在 init_db 设置一次
with A.db() as c:
    check("journal_mode=wal", c.execute("PRAGMA journal_mode").fetchone()[0] == "wal")

# commit 语义：with 正常退出落库
with A.db() as c:
    c.execute("INSERT INTO users(username,pass_hash,role,display_name,created_at)"
              " VALUES('leaktest','x','teacher','测',?)", (A.now(),))
with A.db() as c:
    n = c.execute("SELECT COUNT(*) n FROM users WHERE username='leaktest'").fetchone()["n"]
check("with 退出 commit 落库", n == 1)

# rollback 语义：异常退出不落库且连接关闭
try:
    with A.db() as c:
        c.execute("INSERT INTO users(username,pass_hash,role,display_name,created_at)"
                  " VALUES('rollbacktest','x','teacher','测',?)", (A.now(),))
        raise RuntimeError("boom")
except RuntimeError:
    pass
with A.db() as c:
    n = c.execute("SELECT COUNT(*) n FROM users WHERE username='rollbacktest'").fetchone()["n"]
check("异常退出 rollback 不落库", n == 0)

# 退出后连接已关闭（再用报 ProgrammingError）
with A.db() as c:
    pass
try:
    c.execute("SELECT 1")
    closed = False
except sqlite3.ProgrammingError:
    closed = True
check("with 退出后连接已关闭", closed)

# 大量循环 fd 不增长（读+写+异常路径混合）
base = fd_count()
for i in range(500):
    with A.db() as c:
        c.execute("SELECT COUNT(*) FROM users").fetchone()
    if i % 10 == 0:
        try:
            with A.db() as c:
                c.execute("SELECT * FROM no_such_table")
        except sqlite3.OperationalError:
            pass
check(f"500 次 with db() 后 fd 不增长 (base={base} now={fd_count()})",
      fd_count() <= base + 2)

# conn=None 的 helper 自有连接不泄漏（record/lookup 原先不关/异常不关）
base = fd_count()
for i in range(200):
    A.record_wordbook(1, "word", "纷器", "纷纭")
    A.wordbook_lookup(1, "纷器")
    A.dictation_words(999999)
    A.usage_summary(1)
check(f"helper 无 conn 循环 fd 不增长 (base={base} now={fd_count()})",
      fd_count() <= base + 2)
check("record_wordbook 无 conn 也落库",
      A.wordbook_lookup(1, "纷器")[0] == "纷纭")

# 传入外部 conn 的 helper 不擅自关闭（调用方事务内继续用）
with A.db() as c:
    A.record_wordbook(1, "word", "甲词", "乙词", conn=c)
    got = A.wordbook_lookup(1, "甲词", conn=c)
    still_open = c.execute("SELECT 1").fetchone()[0] == 1
check("外部 conn 不被 helper 关闭", still_open and got[0] == "乙词")

print(f"\n{len(fails)} FAIL" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)

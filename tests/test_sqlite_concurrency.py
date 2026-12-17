import sqlite3
import threading
import time

import pytest


def test_concurrent_writes_no_loss(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER)")
    conn.commit()
    conn.close()

    errors = []

    def worker(i):
        try:
            c = sqlite3.connect(db, timeout=30)
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("INSERT INTO t (v) VALUES (?)", (i,))
            c.commit()
            c.close()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    c = sqlite3.connect(db)
    assert c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 20
    c.close()


def test_read_during_write(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER)")
    conn.commit()
    conn.close()

    def writer():
        c = sqlite3.connect(db, timeout=30)
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("INSERT INTO t (v) VALUES (1)")
        time.sleep(0.2)
        c.commit()
        c.close()

    t = threading.Thread(target=writer)
    t.start()
    time.sleep(0.1)
    c = sqlite3.connect(db, timeout=30)
    c.execute("PRAGMA busy_timeout=30000")
    # read should not crash
    c.execute("SELECT COUNT(*) FROM t").fetchone()
    c.close()
    t.join()


def test_concurrent_same_row_update(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER)")
    conn.execute("INSERT INTO t (id, v) VALUES (1, 0)")
    conn.commit()
    conn.close()

    errors = []

    def worker():
        try:
            c = sqlite3.connect(db, timeout=30)
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("UPDATE t SET v = v + 1 WHERE id = 1")
            c.commit()
            c.close()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    c = sqlite3.connect(db)
    assert c.execute("SELECT v FROM t WHERE id=1").fetchone()[0] == 10
    c.close()

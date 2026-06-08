import sqlite3
import os
from datetime import datetime, timezone
from cryptography.fernet import Fernet
from config import ENCRYPTION_KEY, DB_PATH

_fernet = Fernet(ENCRYPTION_KEY.encode())


def _enc(value) -> str:
    return _fernet.encrypt(str(value).encode()).decode()


def _dec(value: str) -> str:
    return _fernet.decrypt(value.encode()).decode()


def _connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    return sqlite3.connect(DB_PATH)


def init_db():
    conn = _connect()
    conn.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id     INTEGER PRIMARY KEY,
            work_min    INTEGER NOT NULL,   -- total work minutes (e.g. 480 for 8h)
            lunch_min   INTEGER NOT NULL,   -- lunch break minutes (e.g. 60)
            lunch_inc   INTEGER NOT NULL,   -- 1 if lunch is inside work_min, 0 if on top
            created_at  TEXT    NOT NULL,
            updated_at  TEXT    NOT NULL
        )
    ''')
    conn.commit()
    conn.close()


def save_user(user_id: int, work_minutes: int, lunch_minutes: int, lunch_included: bool):
    now = datetime.now(timezone.utc).isoformat()
    conn = _connect()
    conn.execute('''
        INSERT INTO users (user_id, work_min, lunch_min, lunch_inc, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            work_min   = excluded.work_min,
            lunch_min  = excluded.lunch_min,
            lunch_inc  = excluded.lunch_inc,
            updated_at = excluded.updated_at
    ''', (
        user_id,
        _enc(work_minutes),
        _enc(lunch_minutes),
        _enc(1 if lunch_included else 0),
        now,
        now,
    ))
    conn.commit()
    conn.close()


def get_user(user_id: int) -> dict | None:
    conn = _connect()
    row = conn.execute(
        'SELECT work_min, lunch_min, lunch_inc FROM users WHERE user_id = ?',
        (user_id,)
    ).fetchone()
    conn.close()
    if not row:
        return None
    return {
        'work_minutes':   int(_dec(row[0])),
        'lunch_minutes':  int(_dec(row[1])),
        'lunch_included': _dec(row[2]) == '1',
    }


def delete_user(user_id: int):
    conn = _connect()
    conn.execute('DELETE FROM users WHERE user_id = ?', (user_id,))
    conn.commit()
    conn.close()

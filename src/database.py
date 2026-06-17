import sqlite3
import os
import csv
import io
from datetime import datetime, timezone
from cryptography.fernet import Fernet
from config import ENCRYPTION_KEY, DB_PATH

_fernet = Fernet(ENCRYPTION_KEY.encode())


def _enc(value) -> str:
    return _fernet.encrypt(str(value).encode()).decode()


def _dec(value: str) -> str:
    return _fernet.decrypt(value.encode()).decode()


def _dec_safe(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return _dec(value)
    except Exception:
        return value  # Legacy plaintext row


def _connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    return sqlite3.connect(DB_PATH)


def init_db():
    conn = _connect()

    conn.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id     INTEGER PRIMARY KEY,
            name        TEXT,
            company     TEXT,
            work_min    TEXT NOT NULL,
            lunch_min   TEXT NOT NULL,
            lunch_inc   TEXT NOT NULL,
            monthly_min TEXT,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        )
    ''')
    user_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    for col in ('monthly_min TEXT', 'name TEXT', 'company TEXT'):
        if col.split()[0] not in user_cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col}")

    conn.execute('''
        CREATE TABLE IF NOT EXISTS work_sessions (
            user_id   INTEGER NOT NULL,
            date      TEXT    NOT NULL,
            clock_in  TEXT,
            clock_out TEXT,
            minutes   TEXT    NOT NULL,
            PRIMARY KEY (user_id, date)
        )
    ''')
    sess_cols = [r[1] for r in conn.execute("PRAGMA table_info(work_sessions)").fetchall()]
    for col in ('clock_in TEXT', 'clock_out TEXT'):
        if col.split()[0] not in sess_cols:
            conn.execute(f"ALTER TABLE work_sessions ADD COLUMN {col}")

    conn.execute('''
        CREATE TABLE IF NOT EXISTS holidays (
            user_id  INTEGER NOT NULL,
            date     TEXT    NOT NULL,
            PRIMARY KEY (user_id, date)
        )
    ''')
    conn.commit()
    conn.close()


# ── User ──────────────────────────────────────────────────────────────────────

def save_user(user_id: int, work_minutes: int, lunch_minutes: int, lunch_included: bool,
              monthly_minutes: int | None = None, name: str | None = None, company: str | None = None):
    now = datetime.now(timezone.utc).isoformat()
    conn = _connect()
    conn.execute('''
        INSERT INTO users (user_id, name, company, work_min, lunch_min, lunch_inc, monthly_min, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            work_min    = excluded.work_min,
            lunch_min   = excluded.lunch_min,
            lunch_inc   = excluded.lunch_inc,
            monthly_min = excluded.monthly_min,
            updated_at  = excluded.updated_at
    ''', (
        user_id,
        _enc(name) if name else None,
        _enc(company) if company else None,
        _enc(work_minutes), _enc(lunch_minutes), _enc(1 if lunch_included else 0),
        _enc(monthly_minutes) if monthly_minutes is not None else None,
        now, now,
    ))
    if name is not None:
        conn.execute("UPDATE users SET name = ? WHERE user_id = ?", (_enc(name), user_id))
    if company is not None:
        conn.execute("UPDATE users SET company = ? WHERE user_id = ?", (_enc(company), user_id))
    conn.commit()
    conn.close()


def get_user(user_id: int) -> dict | None:
    conn = _connect()
    row = conn.execute(
        'SELECT work_min, lunch_min, lunch_inc, monthly_min, name, company FROM users WHERE user_id = ?',
        (user_id,)
    ).fetchone()
    conn.close()
    if not row:
        return None
    return {
        'work_minutes':    int(_dec(row[0])),
        'lunch_minutes':   int(_dec(row[1])),
        'lunch_included':  _dec(row[2]) == '1',
        'monthly_minutes': int(_dec(row[3])) if row[3] else None,
        'name':            _dec_safe(row[4]),
        'company':         _dec_safe(row[5]),
    }


def is_name_taken(name: str, exclude_user_id: int | None = None) -> bool:
    conn = _connect()
    rows = conn.execute("SELECT user_id, name FROM users WHERE name IS NOT NULL").fetchall()
    conn.close()
    for uid, enc_name in rows:
        if exclude_user_id is not None and uid == exclude_user_id:
            continue
        if _dec_safe(enc_name) and _dec_safe(enc_name).lower() == name.lower():
            return True
    return False


def delete_user(user_id: int):
    conn = _connect()
    conn.execute('DELETE FROM users WHERE user_id = ?', (user_id,))
    conn.execute('DELETE FROM work_sessions WHERE user_id = ?', (user_id,))
    conn.execute('DELETE FROM holidays WHERE user_id = ?', (user_id,))
    conn.commit()
    conn.close()


# ── Work sessions ─────────────────────────────────────────────────────────────

def set_session_clock_in(user_id: int, date: str, clock_in_iso: str, scheduled_minutes: int):
    """Start a session: record clock-in timestamp and pre-log the scheduled hours."""
    conn = _connect()
    conn.execute('''
        INSERT INTO work_sessions (user_id, date, clock_in, clock_out, minutes)
        VALUES (?, ?, ?, NULL, ?)
        ON CONFLICT(user_id, date) DO UPDATE SET
            clock_in  = excluded.clock_in,
            clock_out = NULL,
            minutes   = excluded.minutes
    ''', (user_id, date, clock_in_iso, _enc(scheduled_minutes)))
    conn.commit()
    conn.close()


def clock_out_session(user_id: int, date: str, actual_minutes: int, clock_out_iso: str):
    """Manual clock-out: store actual worked minutes and the exact clock-out time."""
    conn = _connect()
    conn.execute(
        "UPDATE work_sessions SET minutes = ?, clock_out = ? WHERE user_id = ? AND date = ?",
        (_enc(actual_minutes), clock_out_iso, user_id, date)
    )
    conn.commit()
    conn.close()


def mark_auto_clock_out(user_id: int, date: str, clock_out_iso: str):
    """Record clock-out time when the scheduled notification fires (minutes unchanged)."""
    conn = _connect()
    conn.execute(
        "UPDATE work_sessions SET clock_out = ? WHERE user_id = ? AND date = ? AND clock_out IS NULL",
        (clock_out_iso, user_id, date)
    )
    conn.commit()
    conn.close()


def get_session_clock_in(user_id: int, date: str) -> str | None:
    conn = _connect()
    row = conn.execute(
        "SELECT clock_in FROM work_sessions WHERE user_id = ? AND date = ?",
        (user_id, date)
    ).fetchone()
    conn.close()
    return row[0] if row else None


def get_active_session(user_id: int) -> dict | None:
    """Return the most recent session that has clock_in but no clock_out yet."""
    conn = _connect()
    row = conn.execute(
        "SELECT date, clock_in, minutes FROM work_sessions "
        "WHERE user_id = ? AND clock_in IS NOT NULL AND clock_out IS NULL "
        "ORDER BY date DESC LIMIT 1",
        (user_id,)
    ).fetchone()
    conn.close()
    if not row:
        return None
    return {'date': row[0], 'clock_in': row[1], 'minutes': int(_dec(row[2]))}


def has_session(user_id: int, date: str) -> bool:
    conn = _connect()
    row = conn.execute(
        "SELECT 1 FROM work_sessions WHERE user_id = ? AND date = ?",
        (user_id, date)
    ).fetchone()
    conn.close()
    return row is not None


def get_month_logged(user_id: int, year: int, month: int) -> int:
    prefix = f"{year}-{month:02d}-"
    conn = _connect()
    rows = conn.execute(
        "SELECT minutes FROM work_sessions WHERE user_id = ? AND date LIKE ?",
        (user_id, f"{prefix}%")
    ).fetchall()
    conn.close()
    return sum(int(_dec(r[0])) for r in rows)


def get_month_sessions(user_id: int, year: int, month: int) -> list[dict]:
    prefix = f"{year}-{month:02d}-"
    conn = _connect()
    rows = conn.execute(
        "SELECT date, minutes, clock_in, clock_out FROM work_sessions "
        "WHERE user_id = ? AND date LIKE ? ORDER BY date",
        (user_id, f"{prefix}%")
    ).fetchall()
    conn.close()
    return [
        {'date': r[0], 'minutes': int(_dec(r[1])), 'clock_in': r[2], 'clock_out': r[3]}
        for r in rows
    ]


# ── Holidays ──────────────────────────────────────────────────────────────────

def add_holiday(user_id: int, date: str):
    conn = _connect()
    conn.execute("INSERT OR IGNORE INTO holidays (user_id, date) VALUES (?, ?)", (user_id, date))
    conn.commit()
    conn.close()


def remove_holiday(user_id: int, date: str):
    conn = _connect()
    conn.execute("DELETE FROM holidays WHERE user_id = ? AND date = ?", (user_id, date))
    conn.commit()
    conn.close()


def get_month_holidays(user_id: int, year: int, month: int) -> list[str]:
    prefix = f"{year}-{month:02d}-"
    conn = _connect()
    rows = conn.execute(
        "SELECT date FROM holidays WHERE user_id = ? AND date LIKE ? ORDER BY date",
        (user_id, f"{prefix}%")
    ).fetchall()
    conn.close()
    return [r[0] for r in rows]


# ── Admin / analytics ─────────────────────────────────────────────────────────

def _all_users_decrypted() -> list[dict]:
    conn = _connect()
    rows = conn.execute(
        "SELECT user_id, name, company, work_min, lunch_min, lunch_inc, monthly_min FROM users"
    ).fetchall()
    conn.close()
    result = []
    for r in rows:
        try:
            result.append({
                'user_id':         r[0],
                'name':            _dec_safe(r[1]) or f"user_{r[0]}",
                'company':         _dec_safe(r[2]),
                'work_minutes':    int(_dec(r[3])),
                'lunch_minutes':   int(_dec(r[4])),
                'lunch_included':  _dec(r[5]) == '1',
                'monthly_minutes': int(_dec(r[6])) if r[6] else None,
            })
        except Exception:
            pass
    return result


def get_global_stats(year: int, month: int) -> dict:
    prefix = f"{year}-{month:02d}-"
    users  = _all_users_decrypted()
    conn   = _connect()

    active_ids = {r[0] for r in conn.execute(
        "SELECT DISTINCT user_id FROM work_sessions WHERE date LIKE ?", (f"{prefix}%",)
    ).fetchall()}

    all_min       = conn.execute(
        "SELECT minutes FROM work_sessions WHERE date LIKE ?", (f"{prefix}%",)
    ).fetchall()
    total_minutes = sum(int(_dec(r[0])) for r in all_min)

    companies = {}
    for u in users:
        co = u['company'] or '(no company)'
        if co not in companies:
            companies[co] = {'name': co, 'users': 0, 'active': 0, 'minutes': 0}
        companies[co]['users'] += 1
        if u['user_id'] in active_ids:
            companies[co]['active'] += 1
            co_min = conn.execute(
                "SELECT minutes FROM work_sessions WHERE user_id = ? AND date LIKE ?",
                (u['user_id'], f"{prefix}%")
            ).fetchall()
            companies[co]['minutes'] += sum(int(_dec(r[0])) for r in co_min)

    conn.close()
    return {
        'total_users':   len(users),
        'active':        len(active_ids),
        'total_minutes': total_minutes,
        'companies':     sorted(companies.values(), key=lambda x: x['minutes'], reverse=True),
    }


def get_company_users(company: str, year: int, month: int) -> list[dict]:
    prefix = f"{year}-{month:02d}-"
    users  = [u for u in _all_users_decrypted() if (u['company'] or '').lower() == company.lower()]
    conn   = _connect()
    result = []
    for u in users:
        rows = conn.execute(
            "SELECT minutes FROM work_sessions WHERE user_id = ? AND date LIKE ?",
            (u['user_id'], f"{prefix}%")
        ).fetchall()
        result.append({
            'name':    u['name'],
            'days':    len(rows),
            'minutes': sum(int(_dec(r[0])) for r in rows),
        })
    conn.close()
    return sorted(result, key=lambda x: x['minutes'], reverse=True)


def export_csv(year: int, month: int) -> bytes:
    """Fully decrypted CSV of all sessions for the given month."""
    prefix = f"{year}-{month:02d}-"
    users  = {u['user_id']: u for u in _all_users_decrypted()}
    conn   = _connect()
    rows   = conn.execute(
        "SELECT user_id, date, clock_in, clock_out, minutes "
        "FROM work_sessions WHERE date LIKE ? ORDER BY date, user_id",
        (f"{prefix}%",)
    ).fetchall()
    holiday_rows = conn.execute(
        "SELECT user_id, date FROM holidays WHERE date LIKE ? ORDER BY date",
        (f"{prefix}%",)
    ).fetchall()
    conn.close()

    buf    = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        'date', 'name', 'company',
        'clock_in', 'clock_out',
        'minutes_worked', 'hours_worked',
        'scheduled_hours', 'diff_hours',
        'clocked_out',
    ])
    for r in rows:
        u           = users.get(r[0], {})
        mins        = int(_dec(r[4]))
        sched_mins  = u.get('work_minutes', 0)
        writer.writerow([
            r[1],
            u.get('name', f"user_{r[0]}"),
            u.get('company', ''),
            r[2] or '',
            r[3] or '',
            mins,
            round(mins / 60, 2),
            round(sched_mins / 60, 2),
            round((mins - sched_mins) / 60, 2),
            'yes' if r[3] else 'no',
        ])

    if holiday_rows:
        writer.writerow([])
        writer.writerow(['--- holidays ---'])
        writer.writerow(['date', 'name', 'company'])
        for r in holiday_rows:
            u = users.get(r[0], {})
            writer.writerow([r[1], u.get('name', f"user_{r[0]}"), u.get('company', '')])

    return buf.getvalue().encode('utf-8')

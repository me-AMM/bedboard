"""Bed Board: hospital bed availability service (CET322 One Service, Four Ways).

Synthetic data only. Database settings, SECRET_KEY and the first passwords come from
environment variables (see .env.example).
"""
import atexit
import functools
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from psycopg import OperationalError
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from flask import (Flask, flash, g, has_request_context, jsonify, redirect, render_template,
                   request, session, url_for)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.exceptions import HTTPException, InternalServerError
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

STATUSES = ("Free", "Occupied", "Cleaning")
# A bed goes round this cycle and nothing else: Free -> Occupied -> Cleaning -> Free.
NEXT_STATUS = {"Free": "Occupied", "Occupied": "Cleaning", "Cleaning": "Free"}
# A ward with this share of its beds free (or less) is shown as "almost full".
NEAR_FULL_FREE_RATIO = 0.2
# How often the bed list reloads itself when JavaScript is off (meta refresh).
REFRESH_SECONDS = 30
# With JavaScript on, pages ask /api/board/version this often in seconds (a 304 when nothing changed)
# and reload only when the board really changed. No long-lived connections.
POLL_SECONDS = 5
# Bed page: status changes per page of the timeline.
BED_PAGE_SIZE = 20
# Bed page: the "time in each status" panel looks back this many days.
SHARE_DAYS = 7
# A Cleaning bed that has been Cleaning this long (or longer) is highlighted.
CLEAN_WARN_MINUTES = max(1, int(os.environ.get("CLEAN_WARN_MINUTES", "60")))
# Rules for the names an admin types when adding wards and beds.
WARD_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{1,39}")
BED_LABEL_RE = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,19}")
# Times on the pages are shown in the hospital's time zone (the database answers in UTC).
APP_TIMEZONE = os.environ.get("APP_TIMEZONE", "Africa/Cairo")
try:
    LOCAL_TZ = ZoneInfo(APP_TIMEZONE)
except (ZoneInfoNotFoundError, ValueError):
    LOCAL_TZ = timezone.utc
STRUCTURE_LOCK = 4244  # one advisory lock for every change to the list of wards and beds
# Database connections: each worker process keeps up to DB_POOL_MAX open and reuses them.
DB_POOL_MAX = max(1, int(os.environ.get("DB_POOL_MAX", "4")))
DB_POOL_WAIT = 5  # seconds a request waits for a free connection before giving up
# Messages the bed list can show after a redirect. Fixed texts only, never user input.
NOTICES = {
    "stale": "That bed was changed by someone else just before your click, so nothing was saved. "
             "The list below is up to date; check it and try again.",
}

# Roles, lowest to highest. viewer: read. staff: also change beds. admin: also manage users.
ROLES = ("viewer", "staff", "admin")
ROLE_RANK = {role: rank for rank, role in enumerate(ROLES, start=1)}
MIN_PASSWORD_LENGTH = 4
MAX_PASSWORD_LENGTH = 128
# After this many wrong passwords in a row from one client address, the account is locked
# for a while for that address only. Other addresses can still log in, so someone guessing
# cannot lock the real user out.
LOCK_AFTER_FAILURES = 5
LOCK_SECONDS = 60
# Stage 4 runs behind Nginx, which overwrites X-Forwarded-For with the real client address.
# Only with TRUST_PROXY=1 is that header used; without a proxy in front, clients could forge it.
TRUST_PROXY = os.environ.get("TRUST_PROXY") == "1"
USERNAME_RE = re.compile(r"[a-z0-9_.-]{3,30}")
PASSWORD_HASH_METHOD = os.environ.get("PASSWORD_HASH_METHOD", "scrypt")
DEFAULT_USERS = (("admin", "admin", "ADMIN_PASSWORD"),
                 ("staff", "staff", "STAFF_PASSWORD"),
                 ("viewer", "viewer", "VIEWER_PASSWORD"))
LOGIN_FAILED = ("Wrong username or password, or the account is locked for a minute "
                "after too many wrong tries.")
# Probes and monitoring: no login, and they must not need the database to answer.
PROBE_ENDPOINTS = {"health", "livez", "metrics"}
# CSS, JS and icons: no login and no database either (the login page needs its CSS too).
OPEN_ENDPOINTS = PROBE_ENDPOINTS | {"static"}
# Polled by open pages: answering them must not extend the login session.
QUIET_ENDPOINTS = {"api_board_version"}
THEMES = ("light", "dark")
# Pages may only load scripts, styles and images from this app: no inline script, no inline
# style, no other sites. JavaScript only improves pages; the server checks everything.
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; "
                           "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
                           "object-src 'none'; base-uri 'none'; form-action 'self'; "
                           "frame-ancestors 'none'")
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

app = Flask(__name__)
if TRUST_PROXY:  # request.remote_addr = the address Nginx put in X-Forwarded-For (one proxy)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=0, x_host=0, x_port=0, x_prefix=0)
app.secret_key = os.environ.get("SECRET_KEY", "")
if len(app.secret_key) < 32:
    raise RuntimeError("SECRET_KEY must be set to a random string of at least 32 characters "
                       "(see .env.example). All replicas need the same value.")
app.config.update(
    # Each stage sets its own cookie name: browsers share cookies between ports of one host.
    SESSION_COOKIE_NAME=os.environ.get("SESSION_COOKIE_NAME", "bedboard_session"),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Set COOKIE_SECURE=1 when the app is only reached over HTTPS: the browser then never
    # sends the session cookie over plain HTTP.
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    # Static files are linked with ?v=<hash of their content>, so browsers may keep them long.
    SEND_FILE_MAX_AGE_DEFAULT=timedelta(days=30),
)


class QuietSessionInterface(SecureCookieSessionInterface):
    """No new session cookie for the polling endpoint, so an open tab that only polls does
    not keep the login alive for ever: the 8-hour idle limit still applies."""

    def should_set_cookie(self, app, session):
        if has_request_context() and request.endpoint in QUIET_ENDPOINTS:
            return False
        return super().should_set_cookie(app, session)


app.session_interface = QuietSessionInterface()


def static_version():
    """A short hash of every file in static/, used as ?v= so a new image busts browser caches."""
    digest = hashlib.sha256()
    folder = app.static_folder or ""
    for root, _dirs, files in sorted(os.walk(folder)):
        for name in sorted(files):
            path = os.path.join(root, name)
            digest.update(os.path.relpath(path, folder).encode())
            with open(path, "rb") as fh:
                digest.update(fh.read())
    return digest.hexdigest()[:10]


ASSET_VERSION = static_version()
START_TIME = time.time()
REQUEST_COUNT = 0
# Checked when a username does not exist, so that case takes as long as a wrong password.
DUMMY_HASH = generate_password_hash("not a real password", method=PASSWORD_HASH_METHOD)


_pool = None
_pool_pid = None
_pool_lock = threading.Lock()


def get_pool():
    """This process's connection pool, created on first use.

    A pool must never be shared with a forked child (its sockets and threads would be shared
    too), so when the process id has changed a fresh pool is started and the old one is dropped.
    Connections are checked before they are handed out, so a database restart is survived.
    """
    global _pool, _pool_pid
    pid = os.getpid()
    if _pool is None or _pool_pid != pid:
        with _pool_lock:
            if _pool is None or _pool_pid != pid:
                pool = ConnectionPool(
                    kwargs=dict(
                        host=os.environ.get("DB_HOST", "localhost"),
                        port=int(os.environ.get("DB_PORT", "5432")),
                        dbname=os.environ.get("DB_NAME", "bedboard"),
                        user=os.environ.get("DB_USER", "bedboard"),
                        password=os.environ.get("DB_PASSWORD", ""),
                        connect_timeout=3,
                        row_factory=dict_row,
                    ),
                    min_size=1,
                    max_size=DB_POOL_MAX,
                    timeout=DB_POOL_WAIT,
                    max_idle=300,
                    max_lifetime=1800,
                    check=ConnectionPool.check_connection,
                    name="bedboard",
                    open=False,
                )
                pool.open()
                _pool, _pool_pid = pool, pid
    return _pool


def db(timeout=None):
    """A pooled connection. Use it as `with db() as conn:`: it commits when the block ends
    normally, rolls back on an error, and gives the connection back to the pool."""
    return get_pool().connection(timeout=timeout)


def pool_stats():
    """Counters of this process's pool; empty before the first use. Never touches the database."""
    if _pool is not None and _pool_pid == os.getpid():
        return _pool.get_stats()
    return {}


def close_pool():
    global _pool
    if _pool is not None and _pool_pid == os.getpid():
        _pool.close()
    _pool = None


atexit.register(close_pool)


SCHEMA = """
CREATE TABLE IF NOT EXISTS wards (
    id   SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS beds (
    id         SERIAL PRIMARY KEY,
    ward_id    INTEGER NOT NULL REFERENCES wards(id),
    label      TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'Free'
               CHECK (status IN ('Free', 'Occupied', 'Cleaning')),
    version    INTEGER NOT NULL DEFAULT 1,
    active     BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (ward_id, label)
);
CREATE TABLE IF NOT EXISTS bed_events (
    id         SERIAL PRIMARY KEY,
    bed_id     INTEGER NOT NULL REFERENCES beds(id),
    old_status TEXT NOT NULL,
    new_status TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    changed_by TEXT
);
CREATE INDEX IF NOT EXISTS bed_events_bed_idx ON bed_events (bed_id, changed_at DESC);
CREATE TABLE IF NOT EXISTS users (
    id              SERIAL PRIMARY KEY,
    username        TEXT NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,30}$'),
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('viewer', 'staff', 'admin')),
    active          BOOLEAN NOT NULL DEFAULT TRUE,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Image 1.6: wrong-password counts per account AND client address. The old columns
-- users.failed_attempts / users.locked_until are kept (older images use them) but not read.
CREATE TABLE IF NOT EXISTS login_locks (
    username        TEXT NOT NULL,
    client_ip       TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until    TIMESTAMPTZ,
    PRIMARY KEY (username, client_ip)
);
"""

BED_SELECT = """SELECT b.id, w.name AS ward, b.label, b.status, b.version, b.active, b.updated_at,
                       GREATEST(0, EXTRACT(EPOCH FROM (now() - b.updated_at)))::bigint AS seconds_in_status
                FROM beds b JOIN wards w ON w.id = b.ward_id"""
USER_COLUMNS = "id, username, role, active, created_at"


def add_column_if_missing(conn, table, column, definition):
    """Bring a database made by an older image up to date. Names come from this file only."""
    exists = conn.execute(
        """SELECT 1 FROM information_schema.columns
           WHERE table_schema = current_schema() AND table_name = %s AND column_name = %s""",
        (table, column),
    ).fetchone()
    if not exists:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def hash_password(password):
    return generate_password_hash(password, method=PASSWORD_HASH_METHOD)


def seed_default_users(conn):
    """On the very first start only: create admin, staff and viewer from the environment."""
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return
    for username, role, variable in DEFAULT_USERS:
        password = os.environ.get(variable)
        if not password:
            app.logger.warning("%s is not set, so no %s account was created", variable, username)
            continue
        conn.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (%s, %s, %s)",
            (username, hash_password(password), role),
        )


def init_db():
    with db() as conn:
        # Several replicas may start together: one lock so only one creates tables at a time.
        conn.execute("SELECT pg_advisory_xact_lock(4242)")
        conn.execute(SCHEMA)
        # Databases made by older images lack these columns. Older images keep working with them.
        add_column_if_missing(conn, "beds", "version", "INTEGER NOT NULL DEFAULT 1")
        add_column_if_missing(conn, "bed_events", "changed_by", "TEXT")
        add_column_if_missing(conn, "beds", "active", "BOOLEAN NOT NULL DEFAULT TRUE")
        seed_default_users(conn)


# ---------- Users and passwords ----------

def fetch_user(user_id):
    with db() as conn:
        return conn.execute(f"SELECT {USER_COLUMNS} FROM users WHERE id = %s", (user_id,)).fetchone()


def fetch_active_user(user_id):
    with db() as conn:
        return conn.execute(
            f"SELECT {USER_COLUMNS} FROM users WHERE id = %s AND active", (user_id,)
        ).fetchone()


def fetch_users():
    with db() as conn:
        return conn.execute(f"SELECT {USER_COLUMNS} FROM users ORDER BY username").fetchall()


def validate_username(username):
    username = (username or "").strip().lower()
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("username must be 3 to 30 characters: lower-case letters, digits, "
                         "dot, dash or underscore")
    return username


def validate_password(password):
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")
    return password


def create_user(username, password, role):
    username = validate_username(username)
    validate_password(password)
    if role not in ROLES:
        raise ValueError("role must be one of " + ", ".join(ROLES))
    try:
        with db() as conn:
            return conn.execute(
                f"INSERT INTO users (username, password_hash, role) VALUES (%s, %s, %s) "
                f"RETURNING {USER_COLUMNS}",
                (username, hash_password(password), role),
            ).fetchone()
    except UniqueViolation:
        raise ValueError("that username is already taken")


def set_password(user_id, password):
    validate_password(password)
    with db() as conn:
        conn.execute(
            "UPDATE users SET password_hash = %s, failed_attempts = 0, locked_until = NULL "
            "WHERE id = %s",
            (hash_password(password), user_id),
        )
        # A new password also lifts every lock on the account, from every address.
        conn.execute(
            "DELETE FROM login_locks WHERE username = (SELECT username FROM users WHERE id = %s)",
            (user_id,),
        )


def authenticate(username, password, client_ip=None):
    """The user for a correct username and password, else None.

    After LOCK_AFTER_FAILURES wrong passwords in a row from one client address, the account
    refuses every password from that address for LOCK_SECONDS. Other addresses are not
    affected, so someone guessing cannot lock the real user out. The counts live in the
    database (table login_locks), so all replicas share them. client_ip defaults to the
    address of the current request.
    """
    username = (username or "").strip().lower()
    password = password or ""
    if client_ip is None and has_request_context():
        client_ip = request.remote_addr
    client_ip = (client_ip or "unknown")[:64]
    if len(password) > MAX_PASSWORD_LENGTH:
        return None
    with db() as conn:
        row = conn.execute(
            """SELECT id, username, role, active, created_at, password_hash
               FROM users WHERE username = %s""",
            (username,),
        ).fetchone()
        if row is None:
            check_password_hash(DUMMY_HASH, password)
            return None
        # One row per account and address. The upsert also locks that row until this
        # transaction ends, so parallel tries from one address are counted one after another.
        lock = conn.execute(
            """INSERT INTO login_locks (username, client_ip) VALUES (%s, %s)
               ON CONFLICT (username, client_ip) DO UPDATE SET username = EXCLUDED.username
               RETURNING failed_attempts, COALESCE(locked_until > now(), FALSE) AS locked""",
            (username, client_ip),
        ).fetchone()
        if lock["locked"]:
            return None
        correct = check_password_hash(row["password_hash"], password)
        if correct and row["active"]:
            conn.execute("DELETE FROM login_locks WHERE username = %s AND client_ip = %s",
                         (username, client_ip))
            return {key: row[key] for key in ("id", "username", "role", "active", "created_at")}
        if not correct:
            failures = lock["failed_attempts"] + 1
            if failures >= LOCK_AFTER_FAILURES:
                conn.execute(
                    "UPDATE login_locks SET failed_attempts = 0, "
                    "locked_until = now() + %s * interval '1 second' "
                    "WHERE username = %s AND client_ip = %s",
                    (LOCK_SECONDS, username, client_ip),
                )
                # Locks that ran out more than a day ago are not needed any more.
                conn.execute("DELETE FROM login_locks WHERE locked_until < now() - interval '1 day'")
            else:
                conn.execute(
                    "UPDATE login_locks SET failed_attempts = %s "
                    "WHERE username = %s AND client_ip = %s",
                    (failures, username, client_ip),
                )
        return None


# ---------- Beds, summary and history ----------

def like_pattern(text):
    """Turn typed text into a 'contains' pattern in which % and _ are ordinary characters."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def with_timing(bed):
    """Add 'overdue': a bed that has been Cleaning for CLEAN_WARN_MINUTES or longer."""
    if bed is not None:
        bed["overdue"] = bed["status"] == "Cleaning" \
            and bed["seconds_in_status"] >= CLEAN_WARN_MINUTES * 60
    return bed


def read_bed(conn, bed_id):
    return with_timing(conn.execute(BED_SELECT + " WHERE b.id = %s", (bed_id,)).fetchone())


def fetch_beds(ward=None, status=None, q=None):
    """The beds on the board: retired beds are left out."""
    sql = BED_SELECT + " WHERE b.active"
    params = []
    if ward:
        sql += " AND w.name = %s"
        params.append(ward)
    if status:
        sql += " AND b.status = %s"
        params.append(status)
    if q:
        sql += " AND b.label ILIKE %s"
        params.append(like_pattern(q))
    sql += " ORDER BY w.name, b.label"
    with db() as conn:
        return [with_timing(row) for row in conn.execute(sql, params).fetchall()]


def fetch_bed(bed_id):
    """One bed, retired or not (history pages still need to find retired beds)."""
    with db() as conn:
        return read_bed(conn, bed_id)


def ward_level(free, total):
    """'full' with no free bed, 'near' when the free share is at or below the limit, else 'ok'."""
    if total == 0:
        return "ok"
    if free == 0:
        return "full"
    return "near" if free / total <= NEAR_FULL_FREE_RATIO else "ok"


def occupancy_percent(occupied, total):
    return round(100 * occupied / total) if total else 0


def fetch_summary():
    sql = """SELECT w.name AS ward,
                    COUNT(b.id) AS total,
                    COUNT(*) FILTER (WHERE b.status = 'Free') AS free,
                    COUNT(*) FILTER (WHERE b.status = 'Occupied') AS occupied,
                    COUNT(*) FILTER (WHERE b.status = 'Cleaning') AS cleaning,
                    COUNT(*) FILTER (WHERE b.status = 'Cleaning'
                                     AND b.updated_at <= now() - %s * interval '1 minute')
                        AS cleaning_overdue
             FROM wards w JOIN beds b ON b.ward_id = w.id AND b.active
             GROUP BY w.name ORDER BY w.name"""
    with db() as conn:
        rows = conn.execute(sql, (CLEAN_WARN_MINUTES,)).fetchall()
    for row in rows:
        row["occupancy"] = occupancy_percent(row["occupied"], row["total"])
        row["level"] = ward_level(row["free"], row["total"])
    return rows


def fetch_history(bed_id=None, limit=50, offset=0):
    """Status changes, newest first. One bed's changes, or the whole hospital's."""
    sql = """SELECT e.id, e.bed_id, w.name AS ward, b.label,
                    e.old_status, e.new_status, e.changed_at, e.changed_by
             FROM bed_events e
             JOIN beds b ON b.id = e.bed_id
             JOIN wards w ON w.id = b.ward_id"""
    params = []
    if bed_id is not None:
        sql += " WHERE e.bed_id = %s"
        params.append(bed_id)
    sql += " ORDER BY e.changed_at DESC, e.id DESC LIMIT %s OFFSET %s"
    params.extend([limit, offset])
    with db() as conn:
        return conn.execute(sql, params).fetchall()


def fetch_overdue_beds(limit=10):
    """Beds in Cleaning for CLEAN_WARN_MINUTES or longer, longest first (dashboard card)."""
    sql = BED_SELECT + """ WHERE b.active AND b.status = 'Cleaning'
                         AND b.updated_at <= now() - %s * interval '1 minute'
                         ORDER BY b.updated_at LIMIT %s"""
    with db() as conn:
        return [with_timing(row) for row in conn.execute(sql, (CLEAN_WARN_MINUTES, limit)).fetchall()]


def board_version():
    """A short fingerprint of everything the board shows. It changes when a bed changes status,
    is added, retired, restored or deleted, when a ward is added or deleted, and when a bed
    crosses the cleaning time limit. It does not depend on the clock or on which pod answers,
    so all replicas give the same value and an unchanged board can answer 304."""
    row = None
    with db() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS beds,
                      COALESCE(SUM(b.version), 0) AS versions,
                      COALESCE(MAX(EXTRACT(EPOCH FROM b.updated_at)), 0)::bigint AS latest,
                      COUNT(*) FILTER (WHERE b.active AND b.status = 'Cleaning'
                                       AND b.updated_at <= now() - %s * interval '1 minute') AS late,
                      (SELECT COALESCE(MAX(id), 0) FROM bed_events) AS last_event,
                      (SELECT COUNT(*) FROM wards) AS wards
               FROM beds b""",
            (CLEAN_WARN_MINUTES,),
        ).fetchone()
    raw = "{beds}-{versions}-{latest}-{late}-{last_event}-{wards}".format(**row)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def fetch_bed_page(bed_id, page):
    """Everything the bed page needs, in one connection: the bed, one page of its timeline
    (with how long each status lasted), the totals and the time spent in each status lately.
    Returns None when the bed does not exist."""
    with db() as conn:
        bed = read_bed(conn, bed_id)
        if bed is None:
            return None
        stats = conn.execute(
            """SELECT COUNT(*) AS n,
                      (SELECT changed_by FROM bed_events WHERE bed_id = %s
                       ORDER BY changed_at DESC, id DESC LIMIT 1) AS last_by,
                      (SELECT changed_at FROM bed_events WHERE bed_id = %s
                       ORDER BY changed_at DESC, id DESC LIMIT 1) AS last_at
               FROM bed_events WHERE bed_id = %s""",
            (bed_id, bed_id, bed_id),
        ).fetchone()
        pages = max(1, -(-stats["n"] // BED_PAGE_SIZE))
        page = min(page, pages)
        events = conn.execute(
            """SELECT id, old_status, new_status, changed_at, changed_by, current,
                      GREATEST(0, EXTRACT(EPOCH FROM (until - changed_at)))::bigint AS seconds
               FROM (SELECT e.id, e.old_status, e.new_status, e.changed_at, e.changed_by,
                            LEAD(e.changed_at) OVER w IS NULL AS current,
                            COALESCE(LEAD(e.changed_at) OVER w, now()) AS until
                     FROM bed_events e WHERE e.bed_id = %s
                     WINDOW w AS (ORDER BY e.changed_at, e.id)) t
               ORDER BY changed_at DESC, id DESC LIMIT %s OFFSET %s""",
            (bed_id, BED_PAGE_SIZE, (page - 1) * BED_PAGE_SIZE),
        ).fetchall()
        share_rows = conn.execute(
            """WITH ev AS (
                   SELECT new_status AS status, changed_at AS start_at,
                          COALESCE(LEAD(changed_at) OVER (ORDER BY changed_at, id), now()) AS end_at
                   FROM bed_events WHERE bed_id = %s)
               SELECT status,
                      SUM(GREATEST(0, EXTRACT(EPOCH FROM (
                          LEAST(end_at, now()) - GREATEST(start_at, now() - %s * interval '1 day')
                      ))))::bigint AS seconds
               FROM ev WHERE end_at > now() - %s * interval '1 day'
               GROUP BY status""",
            (bed_id, SHARE_DAYS, SHARE_DAYS),
        ).fetchall()
    seconds = {r["status"]: r["seconds"] for r in share_rows}
    total = sum(seconds.values())
    share = [{"status": st, "seconds": seconds.get(st, 0),
              "percent": round(100 * seconds.get(st, 0) / total) if total else 0}
             for st in STATUSES] if total else []
    return {"bed": bed, "events": events, "count": stats["n"], "last_by": stats["last_by"],
            "last_at": stats["last_at"], "page": page, "pages": pages, "share": share}


class StaleEdit(Exception):
    """The bed changed after the caller last looked at it. Carries the bed as it is now."""

    def __init__(self, bed):
        super().__init__("bed was changed by someone else")
        self.bed = bed


def parse_version(value):
    """The version a caller last saw, or None when it did not send one."""
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError("version must be a whole number")


def set_status(bed_id, new_status, expected_version=None, changed_by=None):
    """Move a bed one step round the cycle and record the change and who made it.

    Returns the bed, or None if it does not exist. Raises ValueError for a move the cycle
    does not allow, and StaleEdit when expected_version is given and no longer matches.
    """
    if new_status not in STATUSES:
        raise ValueError("status must be one of " + ", ".join(STATUSES))
    with db() as conn:
        row = conn.execute(
            "SELECT status, version, active FROM beds WHERE id = %s FOR UPDATE", (bed_id,)
        ).fetchone()
        if row is None:
            return None
        if expected_version is not None and expected_version != row["version"]:
            raise StaleEdit(read_bed(conn, bed_id))
        if not row["active"]:
            raise ValueError("this bed is retired; an admin has to restore it first")
        current = row["status"]
        if new_status == current:
            raise ValueError(f"bed is already {current}")
        if NEXT_STATUS[current] != new_status:
            raise ValueError(f"a {current} bed can only change to {NEXT_STATUS[current]}")
        conn.execute(
            "UPDATE beds SET status = %s, version = version + 1, updated_at = now() WHERE id = %s",
            (new_status, bed_id),
        )
        conn.execute(
            "INSERT INTO bed_events (bed_id, old_status, new_status, changed_by) "
            "VALUES (%s, %s, %s, %s)",
            (bed_id, current, new_status, changed_by),
        )
        return read_bed(conn, bed_id)


# ---------- Wards and beds (admin) ----------

def clean_ward_name(name):
    name = " ".join((name or "").split())
    if not WARD_NAME_RE.fullmatch(name):
        raise ValueError("ward name must be 2 to 40 characters: letters, digits, space, dot, "
                         "dash or underscore")
    return name


def clean_bed_label(label):
    label = (label or "").strip().upper()
    if not BED_LABEL_RE.fullmatch(label):
        raise ValueError("bed label must be 1 to 20 characters: letters, digits, dot, dash or "
                         "underscore (it is stored in capitals)")
    return label


def structure_lock(conn):
    """Adding and deleting wards and beds happen one at a time."""
    conn.execute(f"SELECT pg_advisory_xact_lock({STRUCTURE_LOCK})")


def add_ward(name):
    name = clean_ward_name(name)
    with db() as conn:
        structure_lock(conn)
        if conn.execute("SELECT 1 FROM wards WHERE lower(name) = lower(%s)", (name,)).fetchone():
            raise ValueError(f"a ward called {name} already exists")
        return conn.execute("INSERT INTO wards (name) VALUES (%s) RETURNING id, name",
                            (name,)).fetchone()


def add_bed(ward_id, label):
    label = clean_bed_label(label)
    with db() as conn:
        structure_lock(conn)
        ward = conn.execute("SELECT id, name FROM wards WHERE id = %s", (ward_id,)).fetchone()
        if ward is None:
            raise ValueError("choose a ward from the list")
        if conn.execute("SELECT 1 FROM beds WHERE ward_id = %s AND label = %s",
                        (ward_id, label)).fetchone():
            raise ValueError(f"{ward['name']} already has a bed {label} "
                             "(if it is retired, restore it instead)")
        new = conn.execute("INSERT INTO beds (ward_id, label) VALUES (%s, %s) RETURNING id",
                           (ward_id, label)).fetchone()
        return read_bed(conn, new["id"])


def lock_bed(conn, bed_id):
    return conn.execute(
        "SELECT id, label, status, active FROM beds WHERE id = %s FOR UPDATE", (bed_id,)
    ).fetchone()


def retire_bed(bed_id):
    """Take a bed off the board. Only a Free bed can go: nobody is in it and nothing is pending."""
    with db() as conn:
        bed = lock_bed(conn, bed_id)
        if bed is None:
            return None
        if not bed["active"]:
            raise ValueError(f"{bed['label']} is already retired")
        if bed["status"] != "Free":
            raise ValueError(f"only a Free bed can be retired, and {bed['label']} is {bed['status']}")
        conn.execute("UPDATE beds SET active = FALSE, version = version + 1 WHERE id = %s", (bed_id,))
        return read_bed(conn, bed_id)


def restore_bed(bed_id):
    with db() as conn:
        bed = lock_bed(conn, bed_id)
        if bed is None:
            return None
        if bed["active"]:
            raise ValueError(f"{bed['label']} is not retired")
        conn.execute("UPDATE beds SET active = TRUE, version = version + 1, updated_at = now() "
                     "WHERE id = %s", (bed_id,))
        return read_bed(conn, bed_id)


def delete_bed(bed_id):
    """Remove a bed for good. Only possible while it has no recorded status changes."""
    with db() as conn:
        bed = lock_bed(conn, bed_id)
        if bed is None:
            return None
        events = conn.execute("SELECT COUNT(*) AS n FROM bed_events WHERE bed_id = %s",
                              (bed_id,)).fetchone()["n"]
        if events:
            raise ValueError(f"{bed['label']} has {events} recorded status change(s), so it can "
                             "only be retired, not deleted")
        conn.execute("DELETE FROM beds WHERE id = %s", (bed_id,))
        return bed


def delete_ward(ward_id):
    """Remove a ward that has no beds at all (retired beds count: they still have history)."""
    with db() as conn:
        structure_lock(conn)
        ward = conn.execute("SELECT id, name FROM wards WHERE id = %s", (ward_id,)).fetchone()
        if ward is None:
            return None
        beds = conn.execute("SELECT COUNT(*) AS n FROM beds WHERE ward_id = %s",
                            (ward_id,)).fetchone()["n"]
        if beds:
            raise ValueError(f"{ward['name']} still has {beds} bed(s), retired ones included; "
                             "a ward can only be deleted when it has none")
        conn.execute("DELETE FROM wards WHERE id = %s", (ward_id,))
        return ward


def fetch_admin_wards():
    """Every ward with all its beds, retired ones too, for the admin page."""
    sql = """SELECT w.id AS ward_id, w.name AS ward, b.id, b.label, b.status, b.active,
                    b.updated_at,
                    GREATEST(0, EXTRACT(EPOCH FROM (now() - b.updated_at)))::bigint
                        AS seconds_in_status,
                    (SELECT COUNT(*) FROM bed_events e WHERE e.bed_id = b.id) AS events
             FROM wards w LEFT JOIN beds b ON b.ward_id = w.id
             ORDER BY w.name, b.label"""
    with db() as conn:
        rows = conn.execute(sql).fetchall()
    wards = {}
    for row in rows:
        ward = wards.setdefault(row["ward_id"], {"id": row["ward_id"], "name": row["ward"], "beds": []})
        if row["id"] is not None:
            ward["beds"].append(row)
    return list(wards.values())


def history_limit():
    """The ?limit= value: 1 to 200, default 50."""
    raw = request.args.get("limit", "50")
    try:
        return min(max(int(raw), 1), 200)
    except ValueError:
        raise ValueError("limit must be a whole number")


def page_arg():
    """The ?page= value: 1 or more, default 1."""
    raw = request.args.get("page", "1")
    try:
        return min(max(int(raw), 1), 100000)
    except ValueError:
        raise ValueError("page must be a whole number")


def format_duration(seconds):
    """'just now', '12 min', '3 h 05 min' or '2 d 4 h' for a number of seconds."""
    minutes = int(seconds or 0) // 60
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes:02d} min"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h"


def local_time(moment):
    """A database timestamp in the hospital's time zone (naive values are taken as UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LOCAL_TZ)


def format_when(moment):
    """'18 Dec 2026, 02:12' in local time, '' for none."""
    return local_time(moment).strftime("%d %b %Y, %H:%M") if moment else ""


def format_stamp(moment):
    """'2026-12-18 02:12:05' in local time (history tables), '' for none."""
    return local_time(moment).strftime("%Y-%m-%d %H:%M:%S") if moment else ""


def format_day(moment):
    return local_time(moment).strftime("%Y-%m-%d") if moment else ""


def tz_label():
    """'Cairo time (UTC+2)': shown in the footer so nobody wonders which clock the page uses."""
    offset = datetime.now(LOCAL_TZ).utcoffset() or timedelta(0)
    hours = int(offset.total_seconds() // 3600)
    city = APP_TIMEZONE.split("/")[-1].replace("_", " ") if LOCAL_TZ is not timezone.utc else "UTC"
    return f"{city} time (UTC{hours:+d})" if hours else f"{city} time (UTC)"


def percent(part, whole):
    """A share in per cent with one decimal, for widths in the SVG bars (0 for an empty whole)."""
    return round(100 * part / whole, 1) if whole else 0


app.jinja_env.filters["duration"] = format_duration
app.jinja_env.filters["when"] = format_when
app.jinja_env.filters["stamp"] = format_stamp
app.jinja_env.filters["day"] = format_day
app.jinja_env.globals["percent"] = percent


# ---------- Login, roles and CSRF ----------

def wants_json():
    return request.path.startswith("/api/")


ERROR_TITLES = {
    400: "That request didn't work",
    401: "Please log in",
    403: "You don't have access to this",
    404: "We can't find that page",
    405: "That action isn't allowed here",
    413: "That request is too large",
    500: "Something went wrong on our side",
    503: "The database is unavailable",
}
# Shown when the database can't be reached. Fixed text: no error details reach the browser.
DB_DOWN_MESSAGE = ("Bed Board can't reach its database, so bed status can't be shown or changed "
                   "right now. This page tries again by itself every {seconds} seconds.")
DB_RETRY_SECONDS = 15


def error_page(status, message, ref=None, retry=None):
    """A friendly error page (JSON for /api/). It only uses what the request already has,
    never the database, so it still works when the database is down. With `retry`, the page
    reloads itself after that many seconds (a meta refresh: works without JavaScript)."""
    if wants_json():
        return jsonify(error=message), status
    title = ERROR_TITLES.get(status, "Something went wrong")
    return render_template("error.html", status=status, title=title, message=message,
                           ref=ref, retry=retry), status


def deny(status, message):
    return error_page(status, message)


def not_found(message):
    return error_page(404, message)


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def safe_next(target):
    """Where to go after login: only a path on this site, never another address."""
    if target and target.startswith("/") and not target.startswith("//") \
            and not any(c in target for c in "\\\r\n"):
        return target
    return url_for("index")


@app.before_request
def gate():
    """Count the request, work out who is calling, and enforce login and CSRF."""
    global REQUEST_COUNT
    REQUEST_COUNT += 1
    g.user = None
    g.auth = None
    if request.endpoint is None or request.endpoint in OPEN_ENDPOINTS:
        return None  # unknown paths (404), the probes and static files: no login, no database

    uid = session.get("uid")
    if uid is not None:
        user = fetch_active_user(uid)
        if user:
            g.user, g.auth = user, "session"
        else:
            session.clear()  # the account was disabled or removed
    if g.user is None and wants_json():
        creds = request.authorization
        if creds and creds.type == "basic":
            g.user = authenticate(creds.username, creds.password)
            g.auth = "basic" if g.user else None

    if g.user is None and request.endpoint != "login":
        if wants_json():
            reply = jsonify(error="login required")
            reply.status_code = 401
            # Our own pages poll in the background: a Basic challenge would make the browser
            # pop up its login dialog, so it is only sent to other clients (curl, scripts).
            if request.headers.get("X-Requested-With") != "fetch":
                reply.headers["WWW-Authenticate"] = 'Basic realm="Bed Board"'
            return reply
        target = request.full_path.rstrip("?") if request.method == "GET" else None
        return redirect(url_for("login", next=target))

    # A page that acts on a logged-in browser session must prove the request came from our
    # own forms. Basic authentication is sent on purpose by the caller, so it needs no token.
    if request.method in UNSAFE_METHODS and g.auth != "basic":
        expected = session.get("csrf")
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
        if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
            return deny(403, "missing or wrong security token; reload the page and try again")
    return None


def require_role(minimum):
    """Allow the view only for this role or a higher one (viewer < staff < admin)."""
    def decorator(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if ROLE_RANK[g.user["role"]] < ROLE_RANK[minimum]:
                return deny(403, f"your role ({g.user['role']}) may not do this; "
                                 f"it needs {minimum} or higher")
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.context_processor
def inject_globals():
    user = g.get("user")
    return {
        "host": os.environ.get("HOSTNAME") or os.uname().nodename,
        "user": user,
        "can_edit": bool(user) and ROLE_RANK[user["role"]] >= ROLE_RANK["staff"],
        "is_admin": bool(user) and user["role"] == "admin",
        "csrf_token": csrf_token,
        "theme": theme if (theme := request.cookies.get("bb_theme")) in THEMES else "system",
        "asset_version": ASSET_VERSION,
        "poll_seconds": POLL_SECONDS,
        "clean_warn_minutes": CLEAN_WARN_MINUTES,
        "server_now": int(time.time()),
        "tz_label": tz_label(),
    }


@app.after_request
def security_headers(response):
    """Browser-side protection for every answer. Set here so it holds behind any proxy."""
    response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.errorhandler(HTTPException)
def http_error(err):
    """403, 404, 405 and the rest as a friendly page (JSON for /api/)."""
    if err.code is None or err.code < 400:
        return err
    if err.code >= 500:
        return server_error(err)
    message = {404: "There is no page at this address.",
               405: "This address doesn't accept that kind of request."}.get(err.code, err.description)
    return error_page(err.code, message)


@app.errorhandler(OperationalError)
@app.errorhandler(PoolTimeout)
def database_down(err):
    """The database is down or unreachable (connection refused, timeout, no free connection).
    Say so plainly with 503 instead of a generic 500, and ask the browser to retry."""
    app.logger.error("Database unavailable: %s", type(err).__name__)
    if wants_json():
        reply = jsonify(error="database unavailable")
        reply.status_code = 503
    else:
        reply = app.make_response(error_page(
            503, DB_DOWN_MESSAGE.format(seconds=DB_RETRY_SECONDS), retry=DB_RETRY_SECONDS))
    reply.headers["Retry-After"] = str(DB_RETRY_SECONDS)
    reply.headers["Cache-Control"] = "no-store"
    return reply


@app.errorhandler(InternalServerError)
def server_error(err):
    """An unexpected error: a calm page with a reference to look up in the log."""
    ref = secrets.token_hex(3)
    original = getattr(err, "original_exception", None)
    app.logger.error("Error reference %s: %s", ref, type(original or err).__name__)
    return error_page(500, f"Please try again in a moment. Reference {ref}.", ref=ref)


# ---------- Login pages ----------

@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("index"))
    error = None
    if request.method == "POST":
        user = authenticate(request.form.get("username"), request.form.get("password"))
        if user:
            session.clear()  # a fresh session and token for the logged-in user
            session["uid"] = user["id"]
            session["csrf"] = secrets.token_hex(16)
            session.permanent = True
            return redirect(safe_next(request.form.get("next")))
        error = LOGIN_FAILED
    return render_template("login.html", error=error, next=request.values.get("next", ""))


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/account/password", methods=["GET", "POST"])
def account_password():
    if request.method == "POST":
        new = request.form.get("new_password", "")
        if new != request.form.get("confirm_password", ""):
            flash("The two new passwords are not the same.", "error")
        elif authenticate(g.user["username"], request.form.get("current_password", "")) is None:
            flash("The current password is wrong.", "error")
        else:
            try:
                set_password(g.user["id"], new)
            except ValueError as err:
                flash(str(err), "error")
            else:
                flash("Password changed.", "ok")
                return redirect(url_for("account_password"))
    return render_template("account_password.html", min_length=MIN_PASSWORD_LENGTH)


# ---------- Admin: users ----------

@app.get("/admin/users")
@require_role("admin")
def admin_users():
    return render_template("admin_users.html", users=fetch_users(), roles=ROLES,
                           min_length=MIN_PASSWORD_LENGTH)


@app.post("/admin/users")
@require_role("admin")
def admin_create_user():
    try:
        created = create_user(request.form.get("username"), request.form.get("password"),
                              request.form.get("role"))
    except ValueError as err:
        flash(str(err), "error")
    else:
        flash(f"Created {created['username']} ({created['role']}).", "ok")
    return redirect(url_for("admin_users"))


@app.post("/admin/users/<int:user_id>/password")
@require_role("admin")
def admin_reset_password(user_id):
    target = fetch_user(user_id)
    if target is None:
        return not_found("user not found")
    try:
        set_password(user_id, request.form.get("password"))
    except ValueError as err:
        flash(str(err), "error")
    else:
        flash(f"New password set for {target['username']}.", "ok")
    return redirect(url_for("admin_users"))


@app.post("/admin/users/<int:user_id>/role")
@require_role("admin")
def admin_set_role(user_id):
    target = fetch_user(user_id)
    if target is None:
        return not_found("user not found")
    role = request.form.get("role")
    if role not in ROLES:
        flash("role must be one of " + ", ".join(ROLES), "error")
    elif user_id == g.user["id"]:
        flash("You can't change your own role. Ask another admin.", "error")
    else:
        with db() as conn:
            conn.execute("UPDATE users SET role = %s WHERE id = %s", (role, user_id))
        flash(f"{target['username']} is now {role}.", "ok")
    return redirect(url_for("admin_users"))


@app.post("/admin/users/<int:user_id>/active")
@require_role("admin")
def admin_set_active(user_id):
    target = fetch_user(user_id)
    if target is None:
        return not_found("user not found")
    active = request.form.get("active") == "1"
    if user_id == g.user["id"]:
        flash("You can't disable your own account. Ask another admin.", "error")
    else:
        with db() as conn:
            conn.execute("UPDATE users SET active = %s WHERE id = %s", (active, user_id))
        flash(f"{target['username']} is now {'active' if active else 'disabled'}.", "ok")
    return redirect(url_for("admin_users"))


# ---------- Admin: wards and beds ----------

def bed_action(action, done):
    """Run retire/restore/delete for a bed and show the result or the reason it was refused."""
    def run(bed_id):
        try:
            bed = action(bed_id)
        except ValueError as err:
            flash(str(err), "error")
        else:
            if bed is None:
                return not_found("bed not found")
            flash(done.format(label=bed["label"]), "ok")
        return redirect(url_for("admin_beds"))
    return run


@app.get("/admin/beds")
@require_role("admin")
def admin_beds():
    return render_template("admin_beds.html", wards=fetch_admin_wards(),
                           clean_warn_minutes=CLEAN_WARN_MINUTES)


@app.post("/admin/wards")
@require_role("admin")
def admin_add_ward():
    try:
        ward = add_ward(request.form.get("name"))
    except ValueError as err:
        flash(str(err), "error")
    else:
        flash(f"Ward {ward['name']} added. It shows on the board once it has a bed.", "ok")
    return redirect(url_for("admin_beds"))


@app.post("/admin/wards/<int:ward_id>/delete")
@require_role("admin")
def admin_delete_ward(ward_id):
    try:
        ward = delete_ward(ward_id)
    except ValueError as err:
        flash(str(err), "error")
    else:
        if ward is None:
            return not_found("ward not found")
        flash(f"Ward {ward['name']} deleted.", "ok")
    return redirect(url_for("admin_beds"))


@app.post("/admin/beds")
@require_role("admin")
def admin_add_bed():
    try:
        try:
            ward_id = int(request.form.get("ward_id", ""))
        except ValueError:
            raise ValueError("choose a ward from the list")
        bed = add_bed(ward_id, request.form.get("label"))
    except ValueError as err:
        flash(str(err), "error")
    else:
        flash(f"Bed {bed['label']} added to {bed['ward']} (Free).", "ok")
    return redirect(url_for("admin_beds"))


app.add_url_rule("/admin/beds/<int:bed_id>/retire", "admin_retire_bed",
                 require_role("admin")(bed_action(retire_bed, "Bed {label} retired: it is off the board.")),
                 methods=["POST"])
app.add_url_rule("/admin/beds/<int:bed_id>/restore", "admin_restore_bed",
                 require_role("admin")(bed_action(restore_bed, "Bed {label} restored (Free).")),
                 methods=["POST"])
app.add_url_rule("/admin/beds/<int:bed_id>/delete", "admin_delete_bed",
                 require_role("admin")(bed_action(delete_bed, "Bed {label} deleted.")),
                 methods=["POST"])


# ---------- Web pages ----------

@app.get("/")
def index():
    ward = request.args.get("ward") or None
    status = request.args.get("status") or None
    q = (request.args.get("q") or "").strip()[:30] or None
    summary = fetch_summary()
    total_free = sum(s["free"] for s in summary)
    total_beds = sum(s["total"] for s in summary)
    total_occupied = sum(s["occupied"] for s in summary)
    total_cleaning = sum(s["cleaning"] for s in summary)
    return render_template(
        "index.html",
        beds=fetch_beds(ward, status, q),
        summary=summary,
        near_full=[s for s in summary if s["level"] != "ok"],
        overdue_beds=fetch_overdue_beds(),
        version=board_version(),
        total_free=total_free,
        total_beds=total_beds,
        total_occupied=total_occupied,
        total_cleaning=total_cleaning,
        total_occupancy=occupancy_percent(total_occupied, total_beds),
        total_level=ward_level(total_free, total_beds),
        wards=[s["ward"] for s in summary],
        statuses=STATUSES,
        next_status=NEXT_STATUS,
        ward=ward,
        status=status,
        q=q,
        notice=NOTICES.get(request.args.get("notice")),
        refresh_seconds=REFRESH_SECONDS,
        refresh_url=url_for("index", ward=ward, status=status, q=q),
        now=datetime.now(LOCAL_TZ).strftime("%H:%M:%S"),
        near_full_percent=round(NEAR_FULL_FREE_RATIO * 100),
    )


@app.get("/screen")
def ward_screen():
    """Ward screen: every active bed as a big coloured tile, grouped by ward, for a TV or a
    nurses' station display. Read-only for everyone; it updates itself like the board."""
    beds = fetch_beds()
    summary = fetch_summary()
    wards = []
    for s in summary:
        s["beds"] = [b for b in beds if b["ward"] == s["ward"]]
        wards.append(s)
    return render_template("screen.html", wards=wards, version=board_version(),
                           total_free=sum(s["free"] for s in summary),
                           total_beds=sum(s["total"] for s in summary),
                           now=datetime.now(LOCAL_TZ).strftime("%H:%M"))


@app.post("/beds/<int:bed_id>/status")
@require_role("staff")
def change_status_form(bed_id):
    notice = None
    try:
        bed = set_status(bed_id, request.form.get("status", ""),
                         parse_version(request.form.get("version")), g.user["username"])
    except StaleEdit:
        notice = "stale"
    except ValueError as err:
        return error_page(400, str(err))
    else:
        if bed is None:
            return not_found("bed not found")
        flash(f"Saved. {bed['label']} is now {bed['status']}.", "ok")
    if request.form.get("back") == "bed":
        return redirect(url_for("bed_page", bed_id=bed_id, notice=notice))
    return redirect(url_for("index", ward=request.form.get("ward") or None,
                            status=request.form.get("filter_status") or None,
                            q=request.form.get("q") or None, notice=notice,
                            _anchor=f"bed-{bed_id}"))


def history_view(bed=None):
    """The history table, one page of `limit` changes at a time (?page=)."""
    try:
        limit = history_limit()
        page = page_arg()
    except ValueError as err:
        return error_page(400, str(err))
    rows = fetch_history(bed["id"] if bed else None, limit + 1, (page - 1) * limit)
    return render_template("history.html", bed=bed, events=rows[:limit], limit=limit,
                           page=page, has_next=len(rows) > limit)


@app.get("/history")
def history_page():
    return history_view()


@app.get("/beds/<int:bed_id>/history")
def bed_history_page(bed_id):
    bed = fetch_bed(bed_id)
    if bed is None:
        return not_found("bed not found")
    return history_view(bed)


@app.get("/beds/<int:bed_id>")
def bed_page(bed_id):
    """One bed: its state, the next step in the cycle and its whole timeline, page by page."""
    try:
        page = page_arg()
    except ValueError as err:
        return error_page(400, str(err))
    data = fetch_bed_page(bed_id, page)
    if data is None:
        return not_found("bed not found")
    return render_template("bed.html", **data, next_status=NEXT_STATUS,
                           notice=NOTICES.get(request.args.get("notice")),
                           version=board_version(), share_days=SHARE_DAYS,
                           page_size=BED_PAGE_SIZE)


# ---------- Confirmation pages for risky admin actions ----------
# They only show what will happen and post to the normal admin routes, which do all the checks.

def confirm_page(**page):
    return render_template("confirm.html", **page)


@app.get("/admin/users/<int:user_id>/confirm/<action>")
@require_role("admin")
def admin_user_confirm(user_id, action):
    target = fetch_user(user_id)
    if target is None or action not in ("disable", "enable", "password"):
        return not_found("user not found" if target is None else "unknown action")
    if action in ("disable", "enable") and user_id == g.user["id"]:
        flash("You can't disable your own account. Ask another admin.", "error")
        return redirect(url_for("admin_users"))
    details = [("User", target["username"]), ("Role", target["role"]),
               ("Status", "active" if target["active"] else "disabled"),
               ("Created", format_when(target["created_at"]))]
    if action == "password":
        return confirm_page(
            kind="primary", icon="lock", title=f"Set a new password for {target['username']}?",
            text="Their old password stops working at once, and any login lock on the account "
                 "is lifted. Tell them the new password in person.",
            details=details, action=url_for("admin_reset_password", user_id=user_id),
            fields=[], password=True, min_length=MIN_PASSWORD_LENGTH,
            button="Set new password", back=url_for("admin_users"))
    disable = action == "disable"
    return confirm_page(
        kind="danger" if disable else "primary", icon="alert" if disable else "check",
        title=f"{'Disable' if disable else 'Enable'} user {target['username']}?",
        text=("They are signed out on their next click and can't sign in until an admin "
              "enables them again. Their past changes stay in the history.") if disable else
             "They can sign in again with their current password.",
        details=details, action=url_for("admin_set_active", user_id=user_id),
        fields=[("active", "0" if disable else "1")],
        button="Disable user" if disable else "Enable user", back=url_for("admin_users"))


@app.get("/admin/beds/<int:bed_id>/confirm/<action>")
@require_role("admin")
def admin_bed_confirm(bed_id, action):
    if action not in ("retire", "delete"):
        return not_found("unknown action")
    with db() as conn:
        bed = read_bed(conn, bed_id)
        events = conn.execute("SELECT COUNT(*) AS n FROM bed_events WHERE bed_id = %s",
                              (bed_id,)).fetchone()["n"] if bed else 0
    if bed is None:
        return not_found("bed not found")
    details = [("Bed", bed["label"]), ("Ward", bed["ward"]), ("Status", bed["status"]),
               ("State", "active" if bed["active"] else "retired"),
               ("Recorded changes", str(events))]
    if action == "retire":
        blocked = None
        if not bed["active"]:
            blocked = f"{bed['label']} is already retired."
        elif bed["status"] != "Free":
            blocked = f"Only a Free bed can be retired, and {bed['label']} is {bed['status']}."
        return confirm_page(
            kind="danger", icon="alert", title=f"Retire bed {bed['label']}?",
            text="It leaves the board and the counts. Its history stays, and you can restore it "
                 "at any time.",
            details=details, blocked=blocked,
            action=url_for("admin_retire_bed", bed_id=bed_id), fields=[],
            button="Retire bed", back=url_for("admin_beds"))
    blocked = None
    if events:
        blocked = (f"{bed['label']} has {events} recorded status change(s), so it can only be "
                   "retired, not removed.")
    return confirm_page(
        kind="danger", icon="alert", title=f"Remove bed {bed['label']} for good?",
        text="The bed is deleted. This can't be undone.",
        details=details, blocked=blocked,
        action=url_for("admin_delete_bed", bed_id=bed_id), fields=[],
        button="Remove bed", back=url_for("admin_beds"))


@app.get("/admin/wards/<int:ward_id>/confirm/delete")
@require_role("admin")
def admin_ward_confirm(ward_id):
    with db() as conn:
        ward = conn.execute("SELECT id, name FROM wards WHERE id = %s", (ward_id,)).fetchone()
        beds = conn.execute("SELECT COUNT(*) AS n FROM beds WHERE ward_id = %s",
                            (ward_id,)).fetchone()["n"] if ward else 0
    if ward is None:
        return not_found("ward not found")
    blocked = None
    if beds:
        blocked = (f"{ward['name']} still has {beds} bed(s), retired ones included; a ward can "
                   "only be deleted when it has none.")
    return confirm_page(
        kind="danger", icon="alert", title=f"Delete ward {ward['name']}?",
        text="The ward is removed from the list. This can't be undone.",
        details=[("Ward", ward["name"]), ("Beds", str(beds))], blocked=blocked,
        action=url_for("admin_delete_ward", ward_id=ward_id), fields=[],
        button="Delete ward", back=url_for("admin_beds"))


# ---------- JSON API ----------
# Log in with a browser session, or send HTTP Basic credentials (curl -u staff:password).

@app.get("/api/beds")
def api_beds():
    q = (request.args.get("q") or "").strip()[:30] or None
    return jsonify(fetch_beds(request.args.get("ward"), request.args.get("status"), q))


@app.get("/api/summary")
def api_summary():
    return jsonify(fetch_summary())


@app.get("/api/board/version")
def api_board_version():
    """Tiny answer for pages that poll: {"version": ...} with the same value as ETag.
    Send If-None-Match and an unchanged board answers 304 with no body."""
    version = board_version()
    reply = jsonify(version=version, poll_seconds=POLL_SECONDS)
    reply.set_etag(version)
    reply.headers["Cache-Control"] = "no-cache, private"
    return reply.make_conditional(request)


@app.get("/api/history")
def api_history():
    try:
        return jsonify(fetch_history(limit=history_limit()))
    except ValueError as err:
        return jsonify(error=str(err)), 400


@app.get("/api/beds/<int:bed_id>/history")
def api_bed_history(bed_id):
    try:
        limit = history_limit()
    except ValueError as err:
        return jsonify(error=str(err)), 400
    if fetch_bed(bed_id) is None:
        return jsonify(error="bed not found"), 404
    return jsonify(fetch_history(bed_id, limit))


@app.route("/api/beds/<int:bed_id>", methods=["PATCH", "POST"])
@require_role("staff")
def api_set_status(bed_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    try:
        bed = set_status(bed_id, data.get("status", ""), parse_version(data.get("version")),
                         g.user["username"])
    except StaleEdit as err:
        return jsonify(error="bed was changed by someone else; reload and try again",
                       bed=err.bed), 409
    except ValueError as err:
        return jsonify(error=str(err)), 400
    if bed is None:
        return jsonify(error="bed not found"), 404
    return jsonify(bed)


# ---------- Health and metrics (open: probes and monitoring need no login) ----------

@app.get("/livez")
def livez():
    """Liveness: answers as long as this process can serve requests. It never touches
    the database, so a database outage cannot make Kubernetes restart the app."""
    return jsonify(status="ok")


@app.get("/health")
def health():
    try:
        with db(timeout=3) as conn:
            conn.execute("SELECT 1")
        return jsonify(status="ok", db="ok")
    except Exception as err:  # report, never crash the probe
        return jsonify(status="error", db=str(err)), 503


@app.get("/metrics")
def metrics():
    lines = [
        "# HELP bedboard_up 1 if the app is running.",
        "# TYPE bedboard_up gauge",
        "bedboard_up 1",
        "# HELP bedboard_uptime_seconds Seconds since this worker started.",
        "# TYPE bedboard_uptime_seconds gauge",
        f"bedboard_uptime_seconds {time.time() - START_TIME:.0f}",
        "# HELP bedboard_requests_total Requests handled by this worker.",
        "# TYPE bedboard_requests_total counter",
        f"bedboard_requests_total {REQUEST_COUNT}",
        "# HELP bedboard_db_pool_connections Database connections open in this worker's pool.",
        "# TYPE bedboard_db_pool_connections gauge",
        f"bedboard_db_pool_connections {pool_stats().get('pool_size', 0)}",
        "# HELP bedboard_db_pool_idle Pooled connections not in use right now.",
        "# TYPE bedboard_db_pool_idle gauge",
        f"bedboard_db_pool_idle {pool_stats().get('pool_available', 0)}",
        "# HELP bedboard_db_pool_waiting Requests waiting for a free connection.",
        "# TYPE bedboard_db_pool_waiting gauge",
        f"bedboard_db_pool_waiting {pool_stats().get('requests_waiting', 0)}",
        "# HELP bedboard_db_connections_opened_total Connections this worker has opened.",
        "# TYPE bedboard_db_connections_opened_total counter",
        f"bedboard_db_connections_opened_total {pool_stats().get('connections_num', 0)}",
        "# HELP bedboard_beds Beds by ward and status.",
        "# TYPE bedboard_beds gauge",
    ]
    try:
        for s in fetch_summary():
            for st in ("free", "occupied", "cleaning"):
                lines.append(f'bedboard_beds{{ward="{s["ward"]}",status="{st}"}} {s[st]}')
    except Exception:
        lines.append("bedboard_db_up 0")
    return "\n".join(lines) + "\n", 200, {"Content-Type": "text/plain; version=0.0.4"}


# Create tables on start-up (safe to repeat).
try:
    init_db()
except Exception as err:
    app.logger.warning("Database not ready at start-up: %s", err)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)

"""Bed Board: hospital bed availability service (CET322 One Service, Four Ways).

Synthetic data only. Database settings come from environment variables.
"""
import os
import time

import psycopg
from psycopg.rows import dict_row
from flask import Flask, jsonify, redirect, render_template, request, url_for

STATUSES = ("Free", "Occupied", "Cleaning")

app = Flask(__name__)
START_TIME = time.time()
REQUEST_COUNT = 0


def db():
    return psycopg.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ.get("DB_NAME", "bedboard"),
        user=os.environ.get("DB_USER", "bedboard"),
        password=os.environ.get("DB_PASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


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
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (ward_id, label)
);
CREATE TABLE IF NOT EXISTS bed_events (
    id         SERIAL PRIMARY KEY,
    bed_id     INTEGER NOT NULL REFERENCES beds(id),
    old_status TEXT NOT NULL,
    new_status TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def init_db():
    with db() as conn:
        # Several replicas may start together: one lock so only one creates tables at a time.
        conn.execute("SELECT pg_advisory_xact_lock(4242)")
        conn.execute(SCHEMA)


def fetch_beds(ward=None, status=None):
    sql = """SELECT b.id, w.name AS ward, b.label, b.status, b.updated_at
             FROM beds b JOIN wards w ON w.id = b.ward_id WHERE TRUE"""
    params = []
    if ward:
        sql += " AND w.name = %s"
        params.append(ward)
    if status:
        sql += " AND b.status = %s"
        params.append(status)
    sql += " ORDER BY w.name, b.label"
    with db() as conn:
        return conn.execute(sql, params).fetchall()


def fetch_summary():
    sql = """SELECT w.name AS ward,
                    COUNT(b.id) AS total,
                    COUNT(*) FILTER (WHERE b.status = 'Free') AS free,
                    COUNT(*) FILTER (WHERE b.status = 'Occupied') AS occupied,
                    COUNT(*) FILTER (WHERE b.status = 'Cleaning') AS cleaning
             FROM wards w LEFT JOIN beds b ON b.ward_id = w.id
             GROUP BY w.name ORDER BY w.name"""
    with db() as conn:
        return conn.execute(sql).fetchall()


def set_status(bed_id, new_status):
    """Change a bed's status and record the change. Returns the bed or None."""
    if new_status not in STATUSES:
        raise ValueError("status must be one of " + ", ".join(STATUSES))
    with db() as conn:
        row = conn.execute(
            "SELECT status FROM beds WHERE id = %s FOR UPDATE", (bed_id,)
        ).fetchone()
        if row is None:
            return None
        if row["status"] != new_status:
            conn.execute(
                "UPDATE beds SET status = %s, updated_at = now() WHERE id = %s",
                (new_status, bed_id),
            )
            conn.execute(
                "INSERT INTO bed_events (bed_id, old_status, new_status) VALUES (%s, %s, %s)",
                (bed_id, row["status"], new_status),
            )
        return conn.execute(
            """SELECT b.id, w.name AS ward, b.label, b.status, b.updated_at
               FROM beds b JOIN wards w ON w.id = b.ward_id WHERE b.id = %s""",
            (bed_id,),
        ).fetchone()


@app.before_request
def count_request():
    global REQUEST_COUNT
    REQUEST_COUNT += 1


# ---------- Web pages ----------

@app.get("/")
def index():
    ward = request.args.get("ward") or None
    status = request.args.get("status") or None
    summary = fetch_summary()
    return render_template(
        "index.html",
        beds=fetch_beds(ward, status),
        summary=summary,
        total_free=sum(s["free"] for s in summary),
        total_beds=sum(s["total"] for s in summary),
        wards=[s["ward"] for s in summary],
        statuses=STATUSES,
        ward=ward,
        status=status,
        host=os.environ.get("HOSTNAME") or os.uname().nodename,
    )


@app.post("/beds/<int:bed_id>/status")
def change_status_form(bed_id):
    try:
        bed = set_status(bed_id, request.form.get("status", ""))
    except ValueError as err:
        return str(err), 400
    if bed is None:
        return "bed not found", 404
    return redirect(url_for("index", ward=request.form.get("ward") or None,
                            status=request.form.get("filter_status") or None))


# ---------- JSON API ----------

@app.get("/api/beds")
def api_beds():
    return jsonify(fetch_beds(request.args.get("ward"), request.args.get("status")))


@app.get("/api/summary")
def api_summary():
    return jsonify(fetch_summary())


@app.route("/api/beds/<int:bed_id>", methods=["PATCH", "POST"])
def api_set_status(bed_id):
    data = request.get_json(silent=True) or {}
    try:
        bed = set_status(bed_id, data.get("status", ""))
    except ValueError as err:
        return jsonify(error=str(err)), 400
    if bed is None:
        return jsonify(error="bed not found"), 404
    return jsonify(bed)


# ---------- Health and metrics ----------

@app.get("/livez")
def livez():
    """Liveness: answers as long as this process can serve requests. It never touches
    the database, so a database outage cannot make Kubernetes restart the app."""
    return jsonify(status="ok")


@app.get("/health")
def health():
    try:
        with db() as conn:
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

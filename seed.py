"""Load synthetic wards and beds. Safe to run more than once: it only seeds an empty database."""
import random
import time

from app import db, init_db

WARDS = {
    "Emergency": 16,
    "ICU": 8,
    "Medical": 14,
    "Surgical": 12,
    "Pediatrics": 10,
}  # 60 beds in total


def wait_for_db(seconds=60):
    """Containers and Pods can start before the database is ready, so retry for a while."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            init_db()
            return
        except Exception as err:
            if time.monotonic() > deadline:
                raise SystemExit(f"Database not reachable, giving up: {err}")
            print(f"Waiting for database: {err}")
            time.sleep(1)


def main():
    wait_for_db()
    random.seed(42)  # same data every time
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(4243)")  # only one replica seeds
        if conn.execute("SELECT COUNT(*) AS n FROM wards").fetchone()["n"]:
            print("Database already seeded, nothing to do.")
            return
        for name, count in WARDS.items():
            ward_id = conn.execute(
                "INSERT INTO wards (name) VALUES (%s) RETURNING id", (name,)
            ).fetchone()["id"]
            prefix = name[:3].upper()
            for n in range(1, count + 1):
                status = random.choices(["Free", "Occupied", "Cleaning"], [3, 6, 1])[0]
                conn.execute(
                    "INSERT INTO beds (ward_id, label, status) VALUES (%s, %s, %s)",
                    (ward_id, f"{prefix}-{n:02d}", status),
                )
    print(f"Seeded {len(WARDS)} wards and {sum(WARDS.values())} beds.")


if __name__ == "__main__":
    main()

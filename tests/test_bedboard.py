"""Tests for Bed Board: status cycle, stale-edit check, history, dashboard, search,
login, roles, CSRF, lockout, user admin and database upgrades.

They need a real PostgreSQL database and WIPE its tables, so they refuse to run unless
DB_NAME ends in "_test". Example (on the VM, from the project folder):

    set -a; . ./.env; set +a
    DB_NAME=bedboard_test venv/bin/python -m unittest discover -s tests -v
"""
import base64
import logging
import os
import subprocess
import sys
import unittest
from unittest import mock

if not os.environ.get("DB_NAME", "").endswith("_test"):
    raise SystemExit("Refusing to run: DB_NAME must end in _test because these tests wipe the database.")

# Settings that must be in place before the app is imported.
os.environ["SECRET_KEY"] = "test-secret-key-" + "k" * 32
os.environ["PASSWORD_HASH_METHOD"] = "pbkdf2:sha256:1000"  # fast hashes: tests log in a lot
for _name in ("ADMIN_PASSWORD", "STAFF_PASSWORD", "VIEWER_PASSWORD"):
    os.environ.pop(_name, None)  # the tests create their own users

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app as bedapp  # noqa: E402  (imports after the safety check on purpose)

bedapp.app.config["TESTING"] = True
bedapp.app.logger.setLevel(logging.ERROR)

WRONG_TRIES_TO_LOCK = 5  # fixed on purpose: the tests check the real rule, not whatever the code says
PASSWORDS = {"admin": "admin-pass", "staff": "staff-pass", "viewer": "viewer-pass"}

SCHEMA_12 = """
CREATE TABLE wards (id SERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE beds (
    id SERIAL PRIMARY KEY, ward_id INTEGER NOT NULL REFERENCES wards(id), label TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Free' CHECK (status IN ('Free', 'Occupied', 'Cleaning')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (ward_id, label));
CREATE TABLE bed_events (
    id SERIAL PRIMARY KEY, bed_id INTEGER NOT NULL REFERENCES beds(id),
    old_status TEXT NOT NULL, new_status TEXT NOT NULL, changed_at TIMESTAMPTZ NOT NULL DEFAULT now());
"""
# Image 1.3: the same plus the version column.
SCHEMA_13 = SCHEMA_12.replace("updated_at TIMESTAMPTZ", "version INTEGER NOT NULL DEFAULT 1, updated_at TIMESTAMPTZ", 1)


def basic(username, password):
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()


def direct_connection():
    """A connection that is not from the app's pool (to look at, or kill, the pool's connections)."""
    import psycopg
    return psycopg.connect(
        host=os.environ.get("DB_HOST", "localhost"), port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"], user=os.environ.get("DB_USER", "bedboard"),
        password=os.environ.get("DB_PASSWORD", ""), autocommit=True)


def wipe():
    with bedapp.db() as conn:
        conn.execute("DROP TABLE IF EXISTS bed_events, beds, wards, users, login_locks CASCADE")


def load_beds():
    """ICU-01..03 and MED-01..02, all Free. Returns {label: id}."""
    ids = {}
    with bedapp.db() as conn:
        for ward, prefix, count in (("ICU", "ICU", 3), ("Medical", "MED", 2)):
            ward_id = conn.execute("INSERT INTO wards (name) VALUES (%s) RETURNING id", (ward,)).fetchone()["id"]
            for n in range(1, count + 1):
                label = f"{prefix}-{n:02d}"
                ids[label] = conn.execute(
                    "INSERT INTO beds (ward_id, label) VALUES (%s, %s) RETURNING id", (ward_id, label)
                ).fetchone()["id"]
    return ids


def column_names(table):
    with bedapp.db() as conn:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,)
        ).fetchall()
    return {r["column_name"] for r in rows}


class Base(unittest.TestCase):
    """Users admin, staff and viewer, five beds, a Basic-auth API client and a staff browser."""

    def setUp(self):
        wipe()
        bedapp.init_db()
        for name, password in PASSWORDS.items():
            bedapp.create_user(name, password, name)
        self.ids = load_beds()
        self.client = bedapp.app.test_client()  # API calls, logged in as staff with Basic auth
        self.client.environ_base["HTTP_AUTHORIZATION"] = basic("staff", PASSWORDS["staff"])
        self.web = self.login_as("staff")       # a browser session as staff

    def login_as(self, username, password=None):
        browser = bedapp.app.test_client()
        browser.get("/login")
        r = browser.post("/login", data={"username": username, "password": password or PASSWORDS[username],
                                         "csrf_token": self.token(browser)})
        self.assertEqual(r.status_code, 302, f"login as {username} failed")
        return browser

    @staticmethod
    def token(browser):
        with browser.session_transaction() as s:
            return s["csrf"]

    def form(self, browser, path, **data):
        """POST a form the way the pages do, with the security token."""
        data.setdefault("csrf_token", self.token(browser))
        return browser.post(path, data=data)

    def user_id(self, username):
        with bedapp.db() as conn:
            return conn.execute("SELECT id FROM users WHERE username = %s", (username,)).fetchone()["id"]

    def force_status(self, label, status):
        with bedapp.db() as conn:
            conn.execute("UPDATE beds SET status = %s WHERE id = %s", (status, self.ids[label]))

    def patch(self, label, status, **extra):
        return self.client.patch(f"/api/beds/{self.ids[label]}", json={"status": status, **extra})


class StatusCycle(Base):
    def test_full_cycle_bumps_version_each_step(self):
        for status, version in (("Occupied", 2), ("Cleaning", 3), ("Free", 4)):
            r = self.patch("ICU-01", status)
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertEqual((r.get_json()["status"], r.get_json()["version"]), (status, version))

    def test_moves_outside_the_cycle_are_rejected(self):
        cases = [("Free", "Cleaning"), ("Free", "Free"), ("Occupied", "Free"),
                 ("Occupied", "Occupied"), ("Cleaning", "Occupied"), ("Cleaning", "Cleaning")]
        for current, wanted in cases:
            with self.subTest(current=current, wanted=wanted):
                self.force_status("ICU-02", current)
                r = self.patch("ICU-02", wanted)
                self.assertEqual(r.status_code, 400)
                self.assertIn("error", r.get_json())
                self.assertEqual(bedapp.fetch_bed(self.ids["ICU-02"])["status"], current)

    def test_rejected_move_writes_no_history(self):
        self.patch("ICU-01", "Cleaning")
        self.assertEqual(bedapp.fetch_history(), [])

    def test_unknown_status_and_unknown_bed(self):
        self.assertEqual(self.patch("ICU-01", "Broken").status_code, 400)
        self.assertEqual(self.client.patch("/api/beds/999999", json={"status": "Occupied"}).status_code, 404)

    def test_request_without_json_is_a_400_not_a_crash(self):
        r = self.client.patch(f"/api/beds/{self.ids['ICU-01']}", data="not json")
        self.assertEqual(r.status_code, 400)


class StaleEdit(Base):
    def test_matching_version_is_accepted(self):
        r = self.patch("ICU-01", "Occupied", version=1)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["version"], 2)

    def test_old_version_gets_409_and_changes_nothing(self):
        self.assertEqual(self.patch("ICU-01", "Occupied", version=1).status_code, 200)
        r = self.patch("ICU-01", "Occupied", version=1)  # a second user still looking at version 1
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["bed"]["version"], 2)
        self.assertEqual(r.get_json()["bed"]["status"], "Occupied")
        self.assertEqual(len(bedapp.fetch_history()), 1)

    def test_version_is_optional(self):
        self.assertEqual(self.patch("ICU-01", "Occupied").status_code, 200)

    def test_version_must_be_a_number(self):
        self.assertEqual(self.patch("ICU-01", "Occupied", version="abc").status_code, 400)

    def test_two_users_racing_only_one_wins(self):
        first = self.patch("ICU-03", "Occupied", version=1)
        second = self.patch("ICU-03", "Occupied", version=1)
        self.assertEqual(sorted([first.status_code, second.status_code]), [200, 409])

    def test_form_with_old_version_redirects_with_notice(self):
        path = f"/beds/{self.ids['MED-01']}/status"
        self.form(self.web, path, status="Occupied", version="1")
        r = self.form(self.web, path, status="Occupied", version="1", q="MED")
        self.assertEqual(r.status_code, 302)
        self.assertIn("notice=stale", r.headers["Location"])
        self.assertIn("q=MED", r.headers["Location"])
        self.assertIn(b"changed by someone else", self.web.get(r.headers["Location"]).data)

    def test_form_success_redirects_without_notice(self):
        r = self.form(self.web, f"/beds/{self.ids['MED-02']}/status", status="Occupied", version="1")
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("notice", r.headers["Location"])
        self.assertEqual(bedapp.fetch_bed(self.ids["MED-02"])["status"], "Occupied")

    def test_form_with_bad_version_is_a_400(self):
        r = self.form(self.web, f"/beds/{self.ids['MED-02']}/status", status="Occupied", version="x")
        self.assertEqual(r.status_code, 400)


class History(Base):
    def test_api_lists_changes_newest_first(self):
        for status in ("Occupied", "Cleaning", "Free"):
            self.patch("ICU-01", status)
        r = self.client.get(f"/api/beds/{self.ids['ICU-01']}/history")
        self.assertEqual(r.status_code, 200)
        moves = [(e["old_status"], e["new_status"]) for e in r.get_json()]
        self.assertEqual(moves, [("Cleaning", "Free"), ("Occupied", "Cleaning"), ("Free", "Occupied")])

    def test_one_bed_history_excludes_other_beds(self):
        self.patch("ICU-01", "Occupied")
        self.patch("MED-01", "Occupied")
        events = self.client.get(f"/api/beds/{self.ids['MED-01']}/history").get_json()
        self.assertEqual([e["label"] for e in events], ["MED-01"])
        self.assertEqual(len(self.client.get("/api/history").get_json()), 2)

    def test_limit_is_applied_and_validated(self):
        for status in ("Occupied", "Cleaning", "Free"):
            self.patch("ICU-01", status)
        self.assertEqual(len(self.client.get("/api/history?limit=2").get_json()), 2)
        self.assertEqual(len(self.client.get("/api/history?limit=0").get_json()), 1)  # clamped to 1
        self.assertEqual(self.client.get("/api/history?limit=abc").status_code, 400)

    def test_unknown_bed_is_404(self):
        self.assertEqual(self.client.get("/api/beds/999999/history").status_code, 404)
        self.assertEqual(self.web.get("/beds/999999/history").status_code, 404)

    def test_pages_render(self):
        self.patch("ICU-01", "Occupied")
        page = self.web.get(f"/beds/{self.ids['ICU-01']}/history")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"History of ICU ICU-01", page.data)
        recent = self.web.get("/history")
        self.assertEqual(recent.status_code, 200)
        self.assertIn(b"ICU-01", recent.data)

    def test_empty_history_page(self):
        page = self.web.get(f"/beds/{self.ids['ICU-01']}/history")
        self.assertIn(b"No status changes recorded yet", page.data)


class WhoChangedIt(Base):
    def test_api_change_records_the_username(self):
        self.patch("ICU-01", "Occupied")
        events = self.client.get("/api/history").get_json()
        self.assertEqual(events[0]["changed_by"], "staff")

    def test_form_change_records_the_username(self):
        admin = self.login_as("admin")
        self.form(admin, f"/beds/{self.ids['ICU-02']}/status", status="Occupied", version="1")
        self.assertEqual(bedapp.fetch_history()[0]["changed_by"], "admin")
        page = admin.get("/history").get_data(as_text=True)
        self.assertIn("admin", page)

    def test_old_events_without_a_user_say_before_login(self):
        with bedapp.db() as conn:
            conn.execute("INSERT INTO bed_events (bed_id, old_status, new_status) VALUES (%s, 'Free', 'Occupied')",
                         (self.ids["ICU-01"],))
        page = self.web.get("/history").get_data(as_text=True)
        self.assertIn("before login", page)


class Dashboard(Base):
    def test_ward_level_rules(self):
        cases = [((0, 10), "full"), ((1, 10), "near"), ((2, 10), "near"), ((3, 10), "ok"),
                 ((3, 16), "near"), ((4, 16), "ok"), ((0, 0), "ok"), ((5, 5), "ok")]
        for (free, total), expected in cases:
            with self.subTest(free=free, total=total):
                self.assertEqual(bedapp.ward_level(free, total), expected)

    def test_summary_has_occupancy_and_level(self):
        for label in ("ICU-01", "ICU-02", "ICU-03"):
            self.patch(label, "Occupied")
        summary = self.client.get("/api/summary").get_json()
        icu = next(s for s in summary if s["ward"] == "ICU")
        self.assertEqual((icu["occupancy"], icu["level"], icu["free"]), (100, "full", 0))
        med = next(s for s in summary if s["ward"] == "Medical")
        self.assertEqual((med["occupancy"], med["level"]), (0, "ok"))

    def test_page_shows_warning_and_refresh(self):
        for label in ("ICU-01", "ICU-02", "ICU-03"):
            self.patch(label, "Occupied")
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("Full", page)
        self.assertIn("100% occupied", page)
        self.assertIn('content="30;url=/"', page)  # no-script fallback
        # 1.7: the reload script moved to static/js/app.js (no inline scripts); the page carries the timing.
        self.assertIn('data-refresh="30"', page)
        self.assertIn("/static/js/app.js", page)

    def test_refresh_url_keeps_filters_and_drops_notice(self):
        page = self.web.get("/?ward=ICU&q=ICU&notice=stale").get_data(as_text=True)
        self.assertIn("url=/?ward=ICU&amp;q=ICU", page)
        self.assertNotIn("url=/?ward=ICU&amp;q=ICU&amp;notice", page)

    def test_page_buttons_follow_the_cycle(self):
        self.force_status("ICU-02", "Occupied")
        self.force_status("ICU-03", "Cleaning")
        page = self.web.get("/").get_data(as_text=True)
        for label in ("Mark Occupied", "Mark Cleaning", "Mark Free"):
            self.assertIn(label, page)

    def test_metrics_still_work(self):
        r = bedapp.app.test_client().get("/metrics")  # open: no login needed
        self.assertEqual(r.status_code, 200)
        self.assertIn('bedboard_beds{ward="ICU",status="free"} 3', r.get_data(as_text=True))


class Search(Base):
    def labels(self, query):
        return [b["label"] for b in self.client.get("/api/beds" + query).get_json()]

    def test_partial_and_case_insensitive(self):
        self.assertEqual(self.labels("?q=icu-0"), ["ICU-01", "ICU-02", "ICU-03"])
        self.assertEqual(self.labels("?q=02"), ["ICU-02", "MED-02"])

    def test_combines_with_ward_and_status(self):
        self.force_status("MED-02", "Occupied")
        self.assertEqual(self.labels("?q=02&ward=Medical"), ["MED-02"])
        self.assertEqual(self.labels("?q=0&status=Occupied"), ["MED-02"])

    def test_wildcards_are_plain_characters(self):
        self.assertEqual(self.labels("?q=%25"), [])
        self.assertEqual(self.labels("?q=_"), [])
        self.assertEqual(self.labels("?q=I_U"), [])

    def test_empty_search_returns_everything(self):
        self.assertEqual(len(self.labels("?q=")), 5)

    def test_page_search_box_keeps_its_value(self):
        page = self.web.get("/?q=MED").get_data(as_text=True)
        self.assertIn('value="MED"', page)
        self.assertIn("2 of 5 beds shown", page)


class Login(Base):
    def setUp(self):
        super().setUp()
        self.anon = bedapp.app.test_client()

    def attempt(self, browser, username, password, **extra):
        return browser.post("/login", data={"username": username, "password": password,
                                            "csrf_token": self.token(browser), **extra})

    def test_pages_send_visitors_to_the_login_page(self):
        for path in ("/", "/history", f"/beds/{self.ids['ICU-01']}/history", "/admin/users", "/account/password"):
            with self.subTest(path=path):
                r = self.anon.get(path)
                self.assertEqual(r.status_code, 302)
                self.assertIn("/login", r.headers["Location"])

    def test_api_without_login_gets_401_and_a_challenge(self):
        r = self.anon.get("/api/beds")
        self.assertEqual(r.status_code, 401)
        self.assertIn("Basic", r.headers["WWW-Authenticate"])
        self.assertIn("error", r.get_json())
        self.assertEqual(self.anon.patch("/api/beds/1", json={"status": "Occupied"}).status_code, 401)

    def test_probes_need_no_login(self):
        for path in ("/health", "/livez", "/metrics"):
            with self.subTest(path=path):
                self.assertEqual(self.anon.get(path).status_code, 200)

    def test_probes_work_even_when_the_database_is_down(self):
        with mock.patch.object(bedapp, "db", side_effect=RuntimeError("database down")):
            self.assertEqual(self.anon.get("/livez").status_code, 200)   # liveness never uses the DB
            self.assertEqual(self.anon.get("/health").status_code, 503)  # readiness reports it
            self.assertEqual(self.anon.get("/metrics").status_code, 200)

    def test_login_then_logout(self):
        self.anon.get("/login")
        r = self.attempt(self.anon, "staff", PASSWORDS["staff"])
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.anon.get("/").status_code, 200)
        out = self.form(self.anon, "/logout")
        self.assertEqual(out.status_code, 302)
        self.assertIn("/login", self.anon.get("/").headers["Location"])

    def test_username_is_not_case_sensitive_password_is(self):
        self.anon.get("/login")
        self.assertEqual(self.attempt(self.anon, " STAFF ", PASSWORDS["staff"]).status_code, 302)
        other = bedapp.app.test_client()
        other.get("/login")
        self.assertEqual(self.attempt(other, "staff", PASSWORDS["staff"].upper()).status_code, 200)

    def test_wrong_password_and_unknown_user_look_the_same(self):
        self.anon.get("/login")
        wrong = self.attempt(self.anon, "staff", "nope-nope")
        unknown = self.attempt(self.anon, "nobody", "nope-nope")
        for r in (wrong, unknown):
            self.assertEqual(r.status_code, 200)
            self.assertIn(b"Wrong username or password", r.data)
        self.assertEqual(self.anon.get("/").status_code, 302)  # still logged out

    def test_next_page_is_followed_but_only_on_this_site(self):
        cases = [("/history", "/history"), ("//evil.example/x", "/"), ("https://evil.example", "/"),
                 ("/\\evil.example", "/"), ("", "/")]
        for wanted, expected in cases:
            with self.subTest(next=wanted):
                browser = bedapp.app.test_client()
                browser.get("/login")
                r = self.attempt(browser, "viewer", PASSWORDS["viewer"], next=wanted)
                self.assertEqual(r.status_code, 302)
                self.assertEqual(r.headers["Location"], expected)

    def test_login_page_does_not_echo_html(self):
        page = self.anon.get('/login?next="><script>alert(1)</script>').get_data(as_text=True)
        self.assertNotIn("<script>alert(1)", page)

    def test_a_logged_in_visitor_skips_the_login_page(self):
        self.assertEqual(self.web.get("/login").status_code, 302)

    def test_disabled_account_cannot_log_in_and_loses_its_session(self):
        viewer = self.login_as("viewer")
        self.assertEqual(viewer.get("/").status_code, 200)
        admin = self.login_as("admin")
        self.form(admin, f"/admin/users/{self.user_id('viewer')}/active", active="0")
        self.assertEqual(viewer.get("/").status_code, 302)
        fresh = bedapp.app.test_client()
        fresh.get("/login")
        self.assertEqual(self.attempt(fresh, "viewer", PASSWORDS["viewer"]).status_code, 200)

    def test_five_wrong_passwords_lock_the_account_for_a_while(self):
        self.anon.get("/login")
        for _ in range(WRONG_TRIES_TO_LOCK):
            self.attempt(self.anon, "viewer", "wrong-wrong")
        self.assertEqual(self.attempt(self.anon, "viewer", PASSWORDS["viewer"]).status_code, 200)  # locked
        self.assertIsNone(bedapp.authenticate("viewer", PASSWORDS["viewer"], "127.0.0.1"))  # the test client's address
        with bedapp.db() as conn:  # the lock runs out
            conn.execute("UPDATE login_locks SET locked_until = now() - interval '1 second' WHERE username = 'viewer'")
        self.assertEqual(self.attempt(self.anon, "viewer", PASSWORDS["viewer"]).status_code, 302)

    def test_failures_do_not_add_up_across_successful_logins(self):
        for _ in range(3):
            self.assertIsNone(bedapp.authenticate("viewer", "wrong-wrong"))
        self.assertIsNotNone(bedapp.authenticate("viewer", PASSWORDS["viewer"]))
        for _ in range(3):
            self.assertIsNone(bedapp.authenticate("viewer", "wrong-wrong"))
        self.assertIsNotNone(bedapp.authenticate("viewer", PASSWORDS["viewer"]))

    def test_other_accounts_are_not_locked(self):
        for _ in range(WRONG_TRIES_TO_LOCK):
            bedapp.authenticate("viewer", "wrong-wrong")
        self.assertIsNotNone(bedapp.authenticate("staff", PASSWORDS["staff"]))

    def test_a_lock_holds_only_for_the_address_that_guessed(self):
        # Someone guessing from one address must not lock the real user out everywhere.
        for _ in range(WRONG_TRIES_TO_LOCK):
            self.assertIsNone(bedapp.authenticate("viewer", "wrong-wrong", "10.0.0.66"))
        self.assertIsNone(bedapp.authenticate("viewer", PASSWORDS["viewer"], "10.0.0.66"))  # locked there
        self.assertIsNotNone(bedapp.authenticate("viewer", PASSWORDS["viewer"], "10.0.0.7"))  # not here

    def test_the_login_form_counts_per_caller_address(self):
        guesser = bedapp.app.test_client()
        guesser.environ_base["REMOTE_ADDR"] = "10.0.0.66"
        guesser.get("/login")
        for _ in range(WRONG_TRIES_TO_LOCK):
            self.attempt(guesser, "viewer", "wrong-wrong")
        self.assertEqual(self.attempt(guesser, "viewer", PASSWORDS["viewer"]).status_code, 200)  # locked
        self.anon.get("/login")
        self.assertEqual(self.attempt(self.anon, "viewer", PASSWORDS["viewer"]).status_code, 302)  # other address

    def test_basic_auth_wrong_password_is_401_and_counts_toward_the_lock(self):
        bad = bedapp.app.test_client()
        bad.environ_base["HTTP_AUTHORIZATION"] = basic("viewer", "wrong-wrong")
        for _ in range(WRONG_TRIES_TO_LOCK):
            self.assertEqual(bad.get("/api/beds").status_code, 401)
        good = bedapp.app.test_client()
        good.environ_base["HTTP_AUTHORIZATION"] = basic("viewer", PASSWORDS["viewer"])
        self.assertEqual(good.get("/api/beds").status_code, 401)  # locked now

    def test_basic_auth_is_only_for_the_api(self):
        r = self.client.get("/")  # self.client sends Basic credentials
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

    def test_passwords_are_stored_hashed(self):
        with bedapp.db() as conn:
            stored = conn.execute("SELECT password_hash FROM users WHERE username = 'staff'").fetchone()["password_hash"]
        self.assertNotIn(PASSWORDS["staff"], stored)
        self.assertTrue(stored.startswith("pbkdf2:"))


class Csrf(Base):
    def test_form_without_token_is_refused(self):
        r = self.web.post(f"/beds/{self.ids['ICU-01']}/status", data={"status": "Occupied"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(bedapp.fetch_bed(self.ids["ICU-01"])["status"], "Free")

    def test_form_with_wrong_token_is_refused(self):
        r = self.form(self.web, f"/beds/{self.ids['ICU-01']}/status", status="Occupied", csrf_token="0" * 32)
        self.assertEqual(r.status_code, 403)

    def test_api_call_from_a_browser_session_needs_the_header(self):
        path = f"/api/beds/{self.ids['ICU-01']}"
        self.assertEqual(self.web.patch(path, json={"status": "Occupied"}).status_code, 403)
        ok = self.web.patch(path, json={"status": "Occupied"}, headers={"X-CSRF-Token": self.token(self.web)})
        self.assertEqual(ok.status_code, 200)

    def test_basic_auth_needs_no_token(self):
        self.assertEqual(self.patch("ICU-01", "Occupied").status_code, 200)

    def test_logout_needs_the_token(self):
        self.assertEqual(self.web.post("/logout").status_code, 403)
        self.assertEqual(self.web.get("/").status_code, 200)  # still logged in

    def test_login_form_needs_the_token(self):
        browser = bedapp.app.test_client()
        browser.get("/login")
        r = browser.post("/login", data={"username": "staff", "password": PASSWORDS["staff"]})
        self.assertEqual(r.status_code, 403)

    def test_token_changes_after_login(self):
        browser = bedapp.app.test_client()
        browser.get("/login")
        before = self.token(browser)
        self.form(browser, "/login", username="staff", password=PASSWORDS["staff"])
        self.assertNotEqual(self.token(browser), before)


class Roles(Base):
    def test_viewer_can_read_but_sees_no_buttons(self):
        viewer = self.login_as("viewer")
        page = viewer.get("/").get_data(as_text=True)
        self.assertNotIn("Mark ", page)
        self.assertIn("read only", page)
        self.assertEqual(viewer.get("/history").status_code, 200)
        self.assertEqual(viewer.get("/api/beds").status_code, 200)

    def test_viewer_cannot_change_a_bed(self):
        viewer = self.login_as("viewer")
        r = self.form(viewer, f"/beds/{self.ids['ICU-01']}/status", status="Occupied", version="1")
        self.assertEqual(r.status_code, 403)
        api = viewer.patch(f"/api/beds/{self.ids['ICU-01']}", json={"status": "Occupied"},
                           headers={"X-CSRF-Token": self.token(viewer)})
        self.assertEqual(api.status_code, 403)
        basic_viewer = bedapp.app.test_client()
        basic_viewer.environ_base["HTTP_AUTHORIZATION"] = basic("viewer", PASSWORDS["viewer"])
        self.assertEqual(basic_viewer.patch(f"/api/beds/{self.ids['ICU-01']}",
                                            json={"status": "Occupied"}).status_code, 403)
        self.assertEqual(bedapp.fetch_bed(self.ids["ICU-01"])["status"], "Free")

    def test_staff_can_change_beds_but_not_manage_users(self):
        self.assertIn("Mark Occupied", self.web.get("/").get_data(as_text=True))
        self.assertEqual(self.web.get("/admin/users").status_code, 403)
        r = self.form(self.web, "/admin/users", username="newbie", password="newbie-pass", role="staff")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client.get("/api/beds").status_code, 200)

    def test_admin_can_change_beds_and_sees_the_users_page(self):
        admin = self.login_as("admin")
        r = self.form(admin, f"/beds/{self.ids['ICU-01']}/status", status="Occupied", version="1")
        self.assertEqual(r.status_code, 302)
        page = admin.get("/admin/users")
        self.assertEqual(page.status_code, 200)
        for name in PASSWORDS:
            self.assertIn(name.encode(), page.data)
        self.assertIn(b"Users", admin.get("/").data)

    def test_non_admins_do_not_see_the_users_link(self):
        self.assertNotIn(b"/admin/users", self.web.get("/").data)

    def test_role_change_takes_effect_on_the_next_request(self):
        admin = self.login_as("admin")
        path = f"/api/beds/{self.ids['ICU-01']}"
        headers = {"X-CSRF-Token": self.token(self.web)}
        self.form(admin, f"/admin/users/{self.user_id('staff')}/role", role="viewer")
        self.assertEqual(self.web.patch(path, json={"status": "Occupied"}, headers=headers).status_code, 403)
        self.form(admin, f"/admin/users/{self.user_id('staff')}/role", role="staff")
        self.assertEqual(self.web.patch(path, json={"status": "Occupied"}, headers=headers).status_code, 200)


class UserAdmin(Base):
    def setUp(self):
        super().setUp()
        self.admin = self.login_as("admin")

    def create(self, username, password, role="viewer"):
        return self.admin.post("/admin/users", follow_redirects=True,
                               data={"username": username, "password": password, "role": role,
                                     "csrf_token": self.token(self.admin)})

    def test_admin_creates_a_user_who_can_log_in(self):
        page = self.create("Nurse.Amal", "amal-pass", "staff")
        self.assertIn(b"Created nurse.amal (staff)", page.data)
        browser = self.login_as("nurse.amal", "amal-pass")
        self.assertIn("Mark ", browser.get("/").get_data(as_text=True))

    def test_bad_new_users_are_refused_with_a_reason(self):
        cases = [("staff", "whatever-1", "viewer", b"already taken"),
                 ("A!", "whatever-1", "viewer", b"username must be"),
                 ("ab", "whatever-1", "viewer", b"username must be"),
                 ("good.name", "abc", "viewer", b"at least 4"),
                 ("good.name", "whatever-1", "boss", b"role must be")]
        for username, password, role, message in cases:
            with self.subTest(username=username, password=password, role=role):
                self.assertIn(message, self.create(username, password, role).data)
        self.assertEqual(len(bedapp.fetch_users()), 3)

    def test_admin_cannot_change_or_disable_their_own_account(self):
        me = self.user_id("admin")
        self.assertIn(b"can&#39;t change your own role",
                      self.admin.post(f"/admin/users/{me}/role", follow_redirects=True,
                                      data={"role": "viewer", "csrf_token": self.token(self.admin)}).data)
        self.assertIn(b"can&#39;t disable your own account",
                      self.admin.post(f"/admin/users/{me}/active", follow_redirects=True,
                                      data={"active": "0", "csrf_token": self.token(self.admin)}).data)
        self.assertEqual(bedapp.fetch_user(me)["role"], "admin")
        self.assertTrue(bedapp.fetch_user(me)["active"])

    def test_invalid_role_is_refused(self):
        r = self.form(self.admin, f"/admin/users/{self.user_id('viewer')}/role", role="boss")
        self.assertEqual(bedapp.fetch_user(self.user_id("viewer"))["role"], "viewer")
        self.assertEqual(r.status_code, 302)

    def test_unknown_user_is_404(self):
        for action, data in (("password", {"password": "newpass"}), ("role", {"role": "staff"}), ("active", {"active": "0"})):
            with self.subTest(action=action):
                self.assertEqual(self.form(self.admin, f"/admin/users/999999/{action}", **data).status_code, 404)

    def test_admin_resets_a_password_and_clears_a_lock(self):
        for _ in range(WRONG_TRIES_TO_LOCK):
            bedapp.authenticate("viewer", "wrong-wrong")
        self.form(self.admin, f"/admin/users/{self.user_id('viewer')}/password", password="brand-new-1")
        self.assertIsNone(bedapp.authenticate("viewer", PASSWORDS["viewer"]))
        self.assertIsNotNone(bedapp.authenticate("viewer", "brand-new-1"))

    def test_short_password_reset_is_refused(self):
        self.form(self.admin, f"/admin/users/{self.user_id('viewer')}/password", password="abc")
        self.assertIsNotNone(bedapp.authenticate("viewer", PASSWORDS["viewer"]))

    def test_admin_can_disable_and_enable(self):
        target = self.user_id("viewer")
        self.form(self.admin, f"/admin/users/{target}/active", active="0")
        self.assertFalse(bedapp.fetch_user(target)["active"])
        self.assertIsNone(bedapp.authenticate("viewer", PASSWORDS["viewer"]))
        self.form(self.admin, f"/admin/users/{target}/active", active="1")
        self.assertIsNotNone(bedapp.authenticate("viewer", PASSWORDS["viewer"]))


class OwnPassword(Base):
    def change(self, browser, current, new, again=None):
        return browser.post("/account/password", follow_redirects=True,
                            data={"current_password": current, "new_password": new,
                                  "confirm_password": new if again is None else again,
                                  "csrf_token": self.token(browser)})

    def test_user_changes_their_own_password(self):
        page = self.change(self.web, PASSWORDS["staff"], "fresh-pass-1")
        self.assertIn(b"Password changed", page.data)
        self.assertIsNone(bedapp.authenticate("staff", PASSWORDS["staff"]))
        self.assertIsNotNone(bedapp.authenticate("staff", "fresh-pass-1"))

    def test_wrong_current_password_mismatch_and_short_are_refused(self):
        self.assertIn(b"current password is wrong", self.change(self.web, "not-it-at-all", "fresh-pass-1").data)
        self.assertIn(b"not the same", self.change(self.web, PASSWORDS["staff"], "fresh-pass-1", "other-pass-2").data)
        self.assertIn(b"at least 4", self.change(self.web, PASSWORDS["staff"], "abc").data)
        self.assertIsNotNone(bedapp.authenticate("staff", PASSWORDS["staff"]))

    def test_every_role_can_open_the_page(self):
        for name in PASSWORDS:
            with self.subTest(role=name):
                self.assertEqual(self.login_as(name).get("/account/password").status_code, 200)


class Upgrade(unittest.TestCase):
    """Databases made by older images are upgraded in place and keep their data."""

    def tearDown(self):
        wipe()
        bedapp.init_db()

    def make_old(self, schema):
        wipe()
        with bedapp.db() as conn:
            conn.execute(schema)
            conn.execute("INSERT INTO wards (name) VALUES ('ICU')")
            conn.execute("INSERT INTO beds (ward_id, label, status) VALUES (1, 'ICU-01', 'Occupied')")

    def test_image_1_2_database_is_upgraded(self):
        self.make_old(SCHEMA_12)
        bedapp.init_db()
        bedapp.init_db()  # running it again changes nothing and does not fail
        self.assertIn("version", column_names("beds"))
        self.assertIn("changed_by", column_names("bed_events"))
        self.assertIn("password_hash", column_names("users"))
        self.assertIn("active", column_names("beds"))
        bed = bedapp.fetch_bed(1)
        self.assertEqual((bed["status"], bed["version"], bed["active"]), ("Occupied", 1, True))
        self.assertEqual(len(bedapp.fetch_beds()), 1)  # an upgraded bed is on the board
        self.assertEqual(bedapp.set_status(1, "Cleaning", 1, "staff")["version"], 2)

    def test_image_1_3_database_is_upgraded(self):
        self.make_old(SCHEMA_13)
        with bedapp.db() as conn:
            conn.execute("UPDATE beds SET version = 7 WHERE id = 1")
        bedapp.init_db()
        self.assertIn("changed_by", column_names("bed_events"))
        self.assertIn("password_hash", column_names("users"))
        self.assertIn("active", column_names("beds"))
        self.assertEqual(bedapp.fetch_bed(1)["version"], 7)  # existing versions are kept

    def test_older_image_style_update_still_works_after_upgrade(self):
        self.make_old(SCHEMA_12)
        bedapp.init_db()
        with bedapp.db() as conn:  # the statements image 1.2 runs
            conn.execute("UPDATE beds SET status = 'Cleaning', updated_at = now() WHERE id = 1")
            conn.execute("INSERT INTO bed_events (bed_id, old_status, new_status) VALUES (1, 'Occupied', 'Cleaning')")
        self.assertEqual(bedapp.fetch_bed(1)["status"], "Cleaning")

    def test_first_start_creates_the_three_accounts_from_the_environment(self):
        wipe()
        env = {"ADMIN_PASSWORD": "env-admin-1", "STAFF_PASSWORD": "env-staff-1", "VIEWER_PASSWORD": "env-viewer-1"}
        with mock.patch.dict(os.environ, env), mock.patch.object(bedapp, "PASSWORD_HASH_METHOD", "scrypt"):
            bedapp.init_db()
        roles = {u["username"]: u["role"] for u in bedapp.fetch_users()}
        self.assertEqual(roles, {"admin": "admin", "staff": "staff", "viewer": "viewer"})
        self.assertIsNotNone(bedapp.authenticate("admin", "env-admin-1"))
        with bedapp.db() as conn:
            stored = conn.execute("SELECT password_hash FROM users WHERE username = 'admin'").fetchone()["password_hash"]
        self.assertTrue(stored.startswith("scrypt:"))

    def test_later_starts_do_not_reset_changed_passwords_or_recreate_users(self):
        wipe()
        env = {"ADMIN_PASSWORD": "env-admin-1", "STAFF_PASSWORD": "env-staff-1", "VIEWER_PASSWORD": "env-viewer-1"}
        with mock.patch.dict(os.environ, env):
            bedapp.init_db()
            admin = bedapp.authenticate("admin", "env-admin-1")
            bedapp.set_password(admin["id"], "changed-pass-1")
            with bedapp.db() as conn:
                conn.execute("DELETE FROM users WHERE username = 'viewer'")
            bedapp.init_db()
        self.assertIsNone(bedapp.authenticate("admin", "env-admin-1"))
        self.assertIsNotNone(bedapp.authenticate("admin", "changed-pass-1"))
        self.assertNotIn("viewer", {u["username"] for u in bedapp.fetch_users()})

    def test_a_missing_password_variable_skips_that_account(self):
        wipe()
        with mock.patch.dict(os.environ, {"ADMIN_PASSWORD": "env-admin-1"}):
            bedapp.init_db()
        self.assertEqual({u["username"] for u in bedapp.fetch_users()}, {"admin"})


class ConnectionPool(Base):
    def test_connections_are_reused_between_requests(self):
        self.client.get("/api/summary")  # make sure the pool is warm
        before = bedapp.pool_stats()["connections_num"]
        for _ in range(40):
            self.assertEqual(self.client.get("/api/summary").status_code, 200)
        self.assertLessEqual(bedapp.pool_stats()["connections_num"] - before, 2)

    def test_pool_is_capped(self):
        with bedapp.db() as a, bedapp.db() as b:
            a.execute("SELECT 1")
            b.execute("SELECT 1")
        stats = bedapp.pool_stats()
        self.assertLessEqual(stats["pool_size"], bedapp.DB_POOL_MAX)
        self.assertEqual(stats["pool_max"], bedapp.DB_POOL_MAX)

    def test_requests_still_work_after_the_database_drops_every_connection(self):
        with bedapp.db() as a, bedapp.db() as b:  # make two pooled connections
            a.execute("SELECT 1")
            b.execute("SELECT 1")
        with direct_connection() as killer:       # a database restart looks like this to the app
            killer.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                           "WHERE datname = current_database() AND pid <> pg_backend_pid()")
        for _ in range(3):
            self.assertEqual(self.client.get("/api/summary").status_code, 200)
        self.assertEqual(self.patch("ICU-01", "Occupied").status_code, 200)

    def test_an_error_rolls_the_transaction_back_and_the_connection_stays_usable(self):
        try:
            with bedapp.db() as conn:
                conn.execute("UPDATE beds SET label = 'CHANGED' WHERE id = %s", (self.ids["ICU-01"],))
                raise RuntimeError("something went wrong half way")
        except RuntimeError:
            pass
        self.assertEqual(bedapp.fetch_bed(self.ids["ICU-01"])["label"], "ICU-01")

    def test_a_forked_process_gets_its_own_pool(self):
        old = bedapp.get_pool()
        bedapp._pool_pid = -1  # pretend this pool was made by another process
        new = bedapp.get_pool()
        self.assertIsNot(new, old)
        self.assertEqual(bedapp._pool_pid, os.getpid())
        old.close()  # in this test the old pool is ours to close

    def test_metrics_show_the_pool(self):
        self.client.get("/api/summary")
        text = bedapp.app.test_client().get("/metrics").get_data(as_text=True)
        for name in ("bedboard_db_pool_connections", "bedboard_db_pool_idle",
                     "bedboard_db_pool_waiting", "bedboard_db_connections_opened_total"):
            self.assertIn(name + " ", text)
        opened = int(next(l for l in text.splitlines()
                          if l.startswith("bedboard_db_connections_opened_total ")).split()[1])
        self.assertGreaterEqual(opened, 1)

    def test_metrics_do_not_open_the_pool(self):
        with mock.patch.object(bedapp, "_pool", None), mock.patch.object(bedapp, "get_pool") as get_pool:
            self.assertEqual(bedapp.pool_stats(), {})
            get_pool.assert_not_called()


class TimeInStatus(Base):
    def age(self, label, minutes):
        with bedapp.db() as conn:
            conn.execute("UPDATE beds SET updated_at = now() - %s * interval '1 minute' WHERE id = %s",
                         (minutes, self.ids[label]))

    def bed(self, label):
        return next(b for b in self.client.get("/api/beds").get_json() if b["label"] == label)

    def test_api_gives_seconds_in_status(self):
        self.age("ICU-01", 5)
        seconds = self.bed("ICU-01")["seconds_in_status"]
        self.assertTrue(300 <= seconds < 330, seconds)

    def test_only_a_cleaning_bed_can_be_overdue_and_only_at_the_limit(self):
        self.force_status("ICU-01", "Cleaning")
        self.force_status("ICU-02", "Cleaning")
        self.force_status("ICU-03", "Occupied")
        self.age("ICU-01", 59)
        self.age("ICU-02", 60)
        self.age("ICU-03", 60 * 24 * 5)  # occupied for days is normal
        self.assertFalse(self.bed("ICU-01")["overdue"])
        self.assertTrue(self.bed("ICU-02")["overdue"])
        self.assertFalse(self.bed("ICU-03")["overdue"])

    def test_summary_counts_overdue_cleaning_beds(self):
        for label in ("ICU-01", "ICU-02"):
            self.force_status(label, "Cleaning")
        self.age("ICU-01", 90)
        summary = {s["ward"]: s for s in self.client.get("/api/summary").get_json()}
        self.assertEqual((summary["ICU"]["cleaning"], summary["ICU"]["cleaning_overdue"]), (2, 1))
        self.assertEqual(summary["Medical"]["cleaning_overdue"], 0)

    def test_page_shows_duration_and_highlights_overdue(self):
        self.force_status("MED-01", "Cleaning")
        self.age("MED-01", 125)
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn('<tr class="overdue">', page)
        self.assertIn("2 h 05 min", page)
        self.assertIn("cleaning for over 60 min", page)

    def test_page_without_overdue_beds_has_no_highlight(self):
        self.force_status("MED-01", "Cleaning")
        self.age("MED-01", 10)
        page = self.web.get("/").get_data(as_text=True)
        self.assertNotIn('<tr class="overdue">', page)
        self.assertNotIn("cleaning for over", page)
        self.assertIn("10 min", page)

    def test_a_status_change_starts_the_clock_again(self):
        self.age("ICU-01", 180)
        self.assertEqual(self.patch("ICU-01", "Occupied").status_code, 200)
        self.assertLess(self.bed("ICU-01")["seconds_in_status"], 60)

    def test_the_limit_comes_from_one_setting(self):
        self.assertEqual(bedapp.CLEAN_WARN_MINUTES, 60)

    def test_format_duration(self):
        cases = [(0, "just now"), (59, "just now"), (60, "1 min"), (3599, "59 min"),
                 (3600, "1 h 00 min"), (7500, "2 h 05 min"), (86399, "23 h 59 min"),
                 (86400, "1 d 0 h"), (90000, "1 d 1 h"), (None, "just now"), (-5, "just now")]
        for seconds, expected in cases:
            with self.subTest(seconds=seconds):
                self.assertEqual(bedapp.format_duration(seconds), expected)


class BedsAndWards(Base):
    def setUp(self):
        super().setUp()
        self.admin = self.login_as("admin")

    def act(self, path, browser=None, **data):
        browser = browser or self.admin
        return browser.post(path, data={"csrf_token": self.token(browser), **data}, follow_redirects=True)

    def ward_id(self, name):
        with bedapp.db() as conn:
            return conn.execute("SELECT id FROM wards WHERE name = %s", (name,)).fetchone()["id"]

    def bed_row(self, label, ward="ICU"):
        with bedapp.db() as conn:
            return conn.execute("SELECT b.* FROM beds b JOIN wards w ON w.id = b.ward_id "
                                "WHERE w.name = %s AND b.label = %s", (ward, label)).fetchone()

    def board_labels(self):
        return [b["label"] for b in self.client.get("/api/beds").get_json()]

    def summary(self):
        return {s["ward"]: s for s in self.client.get("/api/summary").get_json()}

    # --- who may do it
    def test_only_admins_reach_the_page_and_the_actions(self):
        self.assertEqual(self.admin.get("/admin/beds").status_code, 200)
        self.assertIn(b"Beds &amp; wards", self.admin.get("/").data)
        viewer = self.login_as("viewer")
        anon = bedapp.app.test_client()
        bed = self.ids["ICU-01"]
        actions = [("/admin/wards", {"name": "Oncology"}), ("/admin/beds", {"ward_id": "1", "label": "X-1"}),
                   (f"/admin/beds/{bed}/retire", {}), (f"/admin/beds/{bed}/restore", {}),
                   (f"/admin/beds/{bed}/delete", {}), (f"/admin/wards/{self.ward_id('ICU')}/delete", {})]
        for path, data in actions:
            for who, browser in (("staff", self.web), ("viewer", viewer)):
                with self.subTest(path=path, who=who):
                    self.assertEqual(browser.post(path, data={"csrf_token": self.token(browser), **data}).status_code, 403)
            with self.subTest(path=path, who="nobody"):
                self.assertEqual(anon.post(path, data=data).status_code, 302)
        self.assertEqual(self.web.get("/admin/beds").status_code, 403)
        self.assertNotIn(b"Beds &amp; wards", self.web.get("/").data)
        self.assertEqual(self.board_labels().count("ICU-01"), 1)  # nothing happened

    def test_actions_need_the_security_token(self):
        r = self.admin.post("/admin/wards", data={"name": "Oncology"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.admin.post(f"/admin/beds/{self.ids['ICU-01']}/retire").status_code, 403)

    # --- wards
    def test_add_a_ward_it_shows_on_the_board_once_it_has_a_bed(self):
        page = self.act("/admin/wards", name="  Oncology  ")
        self.assertIn(b"Ward Oncology added", page.data)
        self.assertNotIn("Oncology", self.summary())
        self.assertNotIn(b"<option>Oncology</option>", self.web.get("/").data)
        self.act("/admin/beds", ward_id=str(self.ward_id("Oncology")), label="onc-01")
        self.assertEqual(self.summary()["Oncology"]["total"], 1)
        self.assertEqual(self.bed_row("ONC-01", "Oncology")["status"], "Free")

    def test_bad_ward_names_are_refused_with_a_reason(self):
        cases = [("a", b"ward name must be"), ("x" * 41, b"ward name must be"), ("<b>x</b>", b"ward name must be"),
                 ("", b"ward name must be"), ("icu", b"already exists"), ("  Medical ", b"already exists")]
        for name, message in cases:
            with self.subTest(name=name[:20]):
                self.assertIn(message, self.act("/admin/wards", name=name).data)
        self.assertEqual(len(bedapp.fetch_admin_wards()), 2)

    def test_delete_an_empty_ward_only(self):
        self.act("/admin/wards", name="Oncology")
        oncology = self.ward_id("Oncology")
        self.assertIn(b"Ward Oncology deleted", self.act(f"/admin/wards/{oncology}/delete").data)
        self.assertIn(b"still has 3 bed", self.act(f"/admin/wards/{self.ward_id('ICU')}/delete").data)
        self.assertEqual(self.act("/admin/wards/999999/delete").status_code, 404)
        self.assertEqual(len(bedapp.fetch_admin_wards()), 2)

    def test_a_ward_whose_beds_are_all_retired_cannot_be_deleted_but_leaves_the_board(self):
        for label in ("MED-01", "MED-02"):
            self.act(f"/admin/beds/{self.ids[label]}/retire")
        self.assertNotIn("Medical", self.summary())
        self.assertNotIn(b"<option>Medical</option>", self.web.get("/").data)
        self.assertIn(b"still has 2 bed", self.act(f"/admin/wards/{self.ward_id('Medical')}/delete").data)

    # --- adding beds
    def test_add_a_bed(self):
        page = self.act("/admin/beds", ward_id=str(self.ward_id("ICU")), label=" icu-04 ")
        self.assertIn(b"Bed ICU-04 added to ICU", page.data)
        bed = self.bed_row("ICU-04")
        self.assertEqual((bed["status"], bed["version"], bed["active"]), ("Free", 1, True))
        self.assertIn("ICU-04", self.board_labels())
        self.assertEqual(self.summary()["ICU"]["total"], 4)

    def test_bad_beds_are_refused_with_a_reason(self):
        icu = str(self.ward_id("ICU"))
        cases = [({"ward_id": icu, "label": ""}, b"bed label must be"),
                 ({"ward_id": icu, "label": "A" * 21}, b"bed label must be"),
                 ({"ward_id": icu, "label": "A B"}, b"bed label must be"),
                 ({"ward_id": icu, "label": "<x>"}, b"bed label must be"),
                 ({"ward_id": icu, "label": "icu-01"}, b"already has a bed ICU-01"),
                 ({"ward_id": "999999", "label": "NEW-1"}, b"choose a ward"),
                 ({"ward_id": "abc", "label": "NEW-1"}, b"choose a ward"),
                 ({"label": "NEW-1"}, b"choose a ward")]
        for data, message in cases:
            with self.subTest(data=data):
                self.assertIn(message, self.act("/admin/beds", **data).data)
        self.assertEqual(len(self.board_labels()), 5)

    def test_same_label_in_another_ward_is_fine(self):
        self.assertIn(b"added", self.act("/admin/beds", ward_id=str(self.ward_id("Medical")), label="ICU-01").data)

    def test_a_retired_bed_still_holds_its_label(self):
        self.act(f"/admin/beds/{self.ids['ICU-01']}/retire")
        page = self.act("/admin/beds", ward_id=str(self.ward_id("ICU")), label="ICU-01")
        self.assertIn(b"restore it instead", page.data)

    # --- retire and restore
    def test_retire_takes_a_free_bed_off_the_board_and_the_counts(self):
        page = self.act(f"/admin/beds/{self.ids['ICU-01']}/retire")
        self.assertIn(b"Bed ICU-01 retired", page.data)
        self.assertNotIn("ICU-01", self.board_labels())
        self.assertEqual(self.summary()["ICU"]["total"], 2)
        self.assertEqual(self.summary()["ICU"]["free"], 2)
        metrics = bedapp.app.test_client().get("/metrics").get_data(as_text=True)
        self.assertIn('bedboard_beds{ward="ICU",status="free"} 2', metrics)
        self.assertNotIn(b"ICU-01", self.web.get("/").data.replace(b"ICU-01 ", b""))  # not as a row
        self.assertNotIn("ICU-01", [b["label"] for b in self.client.get("/api/beds?q=ICU-01").get_json()])

    def test_only_a_free_bed_can_be_retired(self):
        for status in ("Occupied", "Cleaning"):
            with self.subTest(status=status):
                self.force_status("ICU-02", status)
                self.assertIn(b"only a Free bed can be retired", self.act(f"/admin/beds/{self.ids['ICU-02']}/retire").data)
                self.assertTrue(self.bed_row("ICU-02")["active"])

    def test_retire_twice_and_restore_an_active_bed_are_refused(self):
        bed = self.ids["ICU-03"]
        self.act(f"/admin/beds/{bed}/retire")
        self.assertIn(b"already retired", self.act(f"/admin/beds/{bed}/retire").data)
        self.act(f"/admin/beds/{bed}/restore")
        self.assertIn(b"is not retired", self.act(f"/admin/beds/{bed}/restore").data)

    def test_restore_puts_the_bed_back_as_free_with_a_fresh_clock(self):
        bed = self.ids["ICU-01"]
        with bedapp.db() as conn:
            conn.execute("UPDATE beds SET updated_at = now() - interval '5 hours' WHERE id = %s", (bed,))
        self.act(f"/admin/beds/{bed}/retire")
        self.assertIn(b"Bed ICU-01 restored", self.act(f"/admin/beds/{bed}/restore").data)
        self.assertIn("ICU-01", self.board_labels())
        shown = next(b for b in self.client.get("/api/beds").get_json() if b["label"] == "ICU-01")
        self.assertEqual(shown["status"], "Free")
        self.assertLess(shown["seconds_in_status"], 60)

    def test_a_retired_bed_cannot_change_status(self):
        bed = self.ids["ICU-01"]
        self.act(f"/admin/beds/{bed}/retire")
        r = self.client.patch(f"/api/beds/{bed}", json={"status": "Occupied"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("retired", r.get_json()["error"])
        self.assertEqual(self.form(self.web, f"/beds/{bed}/status", status="Occupied").status_code, 400)
        self.assertEqual(bedapp.fetch_bed(bed)["status"], "Free")

    def test_retiring_makes_an_open_page_stale(self):
        bed = self.ids["ICU-01"]
        self.act(f"/admin/beds/{bed}/retire")
        r = self.client.patch(f"/api/beds/{bed}", json={"status": "Occupied", "version": 1})
        self.assertEqual(r.status_code, 409)

    def test_history_of_a_retired_bed_is_still_readable(self):
        bed = self.ids["ICU-01"]
        self.patch("ICU-01", "Occupied"); self.patch("ICU-01", "Cleaning"); self.patch("ICU-01", "Free")
        self.act(f"/admin/beds/{bed}/retire")
        self.assertEqual(len(self.client.get(f"/api/beds/{bed}/history").get_json()), 3)
        page = self.web.get(f"/beds/{bed}/history").get_data(as_text=True)
        self.assertIn("retired", page)
        self.assertEqual(len(self.client.get("/api/history").get_json()), 3)

    # --- delete
    def test_a_bed_without_history_can_be_deleted(self):
        self.act("/admin/beds", ward_id=str(self.ward_id("ICU")), label="MISTAKE")
        bed = self.bed_row("MISTAKE")["id"]
        self.assertIn(b"Bed MISTAKE deleted", self.act(f"/admin/beds/{bed}/delete").data)
        self.assertIsNone(self.bed_row("MISTAKE"))
        self.assertEqual(self.client.get(f"/api/beds/{bed}/history").status_code, 404)

    def test_a_bed_with_history_cannot_be_deleted(self):
        self.patch("ICU-01", "Occupied")
        page = self.act(f"/admin/beds/{self.ids['ICU-01']}/delete")
        self.assertIn(b"1 recorded status change", page.data)
        self.assertIn(b"only be retired", page.data)
        self.assertIsNotNone(self.bed_row("ICU-01"))

    def test_unknown_beds_are_404(self):
        for action in ("retire", "restore", "delete"):
            with self.subTest(action=action):
                self.assertEqual(self.act(f"/admin/beds/999999/{action}").status_code, 404)

    def test_admin_page_lists_retired_beds_and_the_right_buttons(self):
        self.act(f"/admin/beds/{self.ids['ICU-01']}/retire")
        self.force_status("ICU-02", "Occupied")
        page = self.admin.get("/admin/beds").get_data(as_text=True)
        self.assertIn("ICU-01", page)
        self.assertIn("Restore", page)
        self.assertIn("retire needs Free", page)
        self.assertIn("1 retired", page)


class SecureCookie(Base):
    def cookie_header(self):
        r = bedapp.app.test_client().get("/login")
        return r.headers.get("Set-Cookie", "")

    def test_cookie_is_not_secure_by_default(self):
        self.assertNotIn("Secure", self.cookie_header())

    def test_cookie_gets_the_secure_flag_when_configured(self):
        with mock.patch.dict(bedapp.app.config, {"SESSION_COOKIE_SECURE": True}):
            header = self.cookie_header()
        self.assertIn("Secure", header)
        self.assertIn("HttpOnly", header)

    def test_the_setting_comes_from_the_environment(self):
        for value, expected in (("1", "True"), ("0", "False"), ("", "False"), (None, "False")):
            with self.subTest(value=value):
                env = dict(os.environ, SECRET_KEY="s" * 40)
                env.pop("COOKIE_SECURE", None)
                if value is not None:
                    env["COOKIE_SECURE"] = value
                r = subprocess.run([sys.executable, "-c", "import app; print(app.app.config['SESSION_COOKIE_SECURE'])"],
                                   cwd=ROOT, env=env, capture_output=True, text=True)
                self.assertEqual(r.stdout.strip().splitlines()[-1], expected, r.stderr)


class StartUpChecks(unittest.TestCase):
    def run_import(self, secret_key):
        env = dict(os.environ)
        env.pop("SECRET_KEY", None)
        if secret_key is not None:
            env["SECRET_KEY"] = secret_key
        return subprocess.run([sys.executable, "-c", "import app"], cwd=ROOT, env=env,
                              capture_output=True, text=True)

    def test_app_refuses_to_start_without_a_strong_secret_key(self):
        for key in (None, "", "too-short"):
            with self.subTest(key=key):
                r = self.run_import(key)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("SECRET_KEY", r.stderr)

    def test_app_starts_with_a_long_secret_key(self):
        self.assertEqual(self.run_import("s" * 40).returncode, 0)

    def test_seed_gives_up_when_the_database_stays_away(self):
        import seed
        with mock.patch.object(seed, "init_db", side_effect=RuntimeError("no database")), \
                mock.patch.object(seed.time, "sleep"), mock.patch("builtins.print"):
            with self.assertRaises(SystemExit) as caught:
                seed.wait_for_db(seconds=0)
        self.assertIn("giving up", str(caught.exception))

    def test_seed_waits_and_then_succeeds(self):
        import seed
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("not yet")

        with mock.patch.object(seed, "init_db", side_effect=flaky), \
                mock.patch.object(seed.time, "sleep"), mock.patch("builtins.print"):
            seed.wait_for_db(seconds=60)
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()

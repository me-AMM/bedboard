"""Tests for the 1.7 web interface: shared layout and security headers, bed page with paged
timeline, near-live polling (ETag/304), filters in the URL, paging, friendly error pages,
confirmation steps for risky admin actions, roles on the new routes, theme and escaping.

Same rules as test_bedboard.py: needs a real PostgreSQL database whose name ends in _test,
which these tests WIPE. Run: venv/bin/python -m unittest discover -s tests
"""
import re
import unittest
from unittest import mock

from test_bedboard import Base, PASSWORDS, bedapp  # noqa: F401  (safety check runs on import)

INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.I)
INLINE_HANDLER = re.compile(r"\son[a-z]+\s*=", re.I)
INLINE_STYLE = re.compile(r"\sstyle\s*=", re.I)


class Stage4(Base):
    def setUp(self):
        super().setUp()
        self.admin = self.login_as("admin")
        self.viewer = self.login_as("viewer")
        self.anon = bedapp.app.test_client()

    def age(self, label, minutes):
        with bedapp.db() as conn:
            conn.execute("UPDATE beds SET updated_at = now() - %s * interval '1 minute' WHERE id = %s",
                         (minutes, self.ids[label]))

    def add_events(self, label, count):
        """Write `count` status changes for one bed straight into the table, oldest first."""
        cycle = ("Free", "Occupied", "Cleaning")
        with bedapp.db() as conn:
            for n in range(count):
                old, new = cycle[n % 3], cycle[(n + 1) % 3]
                conn.execute(
                    "INSERT INTO bed_events (bed_id, old_status, new_status, changed_at, changed_by) "
                    "VALUES (%s, %s, %s, now() - %s * interval '1 minute', 'staff')",
                    (self.ids[label], old, new, (count - n) * 10))

    def version(self, client=None):
        r = (client or self.web).get("/api/board/version")
        self.assertEqual(r.status_code, 200, r.data)
        return r


class LayoutAndHeaders(Stage4):
    def pages(self):
        bed = self.ids["ICU-01"]
        users = self.user_id("staff")
        return [
            (self.anon, "/login"),
            (self.web, "/"), (self.web, "/?ward=ICU&status=Free&q=01"), (self.web, f"/beds/{bed}"),
            (self.web, "/history"), (self.web, f"/beds/{bed}/history"), (self.web, "/account/password"),
            (self.viewer, "/"), (self.viewer, f"/beds/{bed}"),
            (self.admin, "/admin/users"), (self.admin, "/admin/beds"),
            (self.admin, f"/admin/users/{users}/confirm/disable"),
            (self.admin, f"/admin/users/{users}/confirm/password"),
            (self.admin, f"/admin/beds/{bed}/confirm/delete"),
            (self.web, "/no/such/page"), (self.viewer, "/admin/users"),
        ]

    def test_every_page_uses_the_shared_layout_and_static_files(self):
        for client, path in self.pages():
            with self.subTest(path=path):
                page = client.get(path).get_data(as_text=True)
                self.assertIn('class="topbar"', page)
                self.assertIn('class="footer"', page)
                self.assertIn("/static/css/app.css?v=", page)
                self.assertIn("/static/js/app.js?v=", page)

    def test_no_inline_scripts_handlers_or_styles(self):
        for client, path in self.pages():
            with self.subTest(path=path):
                page = client.get(path).get_data(as_text=True)
                self.assertIsNone(INLINE_SCRIPT.search(page), "inline <script>")
                self.assertIsNone(INLINE_HANDLER.search(page), "inline on...= handler")
                self.assertIsNone(INLINE_STYLE.search(page), "inline style=")

    def test_security_headers_on_pages_and_api(self):
        for client, path in ((self.web, "/"), (self.anon, "/login"), (self.client, "/api/beds")):
            with self.subTest(path=path):
                r = client.get(path)
                csp = r.headers.get("Content-Security-Policy", "")
                self.assertIn("script-src 'self'", csp)
                self.assertIn("style-src 'self'", csp)
                self.assertIn("frame-ancestors 'none'", csp)
                self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")

    def test_static_files_need_no_login_and_no_database(self):
        with mock.patch.object(bedapp, "db", side_effect=AssertionError("static must not use the db")):
            for path, kind in (("/static/css/app.css", "text/css"), ("/static/js/app.js", "javascript"),
                               ("/static/favicon.svg", "image/svg+xml")):
                with self.subTest(path=path):
                    r = self.anon.get(path)
                    self.assertEqual(r.status_code, 200)
                    self.assertIn(kind, r.headers["Content-Type"])
                    self.assertIn("max-age=", r.headers.get("Cache-Control", ""))
                    r.close()

    def test_static_js_has_no_external_urls(self):
        r = self.anon.get("/static/js/app.js")
        js = r.get_data(as_text=True)
        r.close()
        self.assertNotRegex(js, r"https?://")
        self.assertIn("visibilitychange", js)
        self.assertIn("If-None-Match", js)

    def test_theme_cookie_is_read_on_the_server(self):
        self.assertIn('data-theme="system"', self.web.get("/").get_data(as_text=True))
        self.web.set_cookie("bb_theme", "dark")
        self.assertIn('data-theme="dark"', self.web.get("/").get_data(as_text=True))
        self.web.set_cookie("bb_theme", '"><script>x</script>')
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn('data-theme="system"', page)
        self.assertNotIn("<script>x", page)


class Navigation(Stage4):
    def test_admin_sees_admin_links_staff_and_viewer_do_not(self):
        admin = self.admin.get("/").get_data(as_text=True)
        self.assertIn("/admin/users", admin)
        self.assertIn("/admin/beds", admin)
        for client in (self.web, self.viewer):
            page = client.get("/").get_data(as_text=True)
            self.assertNotIn("/admin/users", page)
            self.assertNotIn("/admin/beds", page)

    def test_viewer_board_is_read_only(self):
        page = self.viewer.get("/").get_data(as_text=True)
        self.assertIn("read-only access", page)
        self.assertNotIn("Mark ", page)
        self.assertNotIn("/status", page)

    def test_staff_board_has_next_step_buttons(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("Mark Occupied", page)
        self.assertNotIn("read-only access", page)


class Dashboard17(Stage4):
    def test_summary_cards_and_occupancy_bars(self):
        self.patch("ICU-01", "Occupied")
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("Occupancy by ward", page)
        self.assertIn('class="stack"', page)                 # inline SVG bar, no inline style
        self.assertIn('aria-label="ICU: 2 free, 1 occupied, 0 cleaning"', page)
        self.assertIn("33% occupied", page)

    def test_almost_full_card_uses_the_near_full_rule(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("Every ward has more than 20% of its beds free.", page)
        for label in ("ICU-01", "ICU-02", "ICU-03"):
            self.patch(label, "Occupied")
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("0 of 3 free", page)
        self.assertNotIn("Every ward has more than", page)

    def test_cleaning_too_long_card_lists_overdue_beds_with_links(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("No bed has been in Cleaning that long.", page)
        self.force_status("MED-02", "Cleaning")
        self.age("MED-02", bedapp.CLEAN_WARN_MINUTES + 5)
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn(f'href="/beds/{self.ids["MED-02"]}"', page)
        self.assertNotIn("No bed has been in Cleaning that long.", page)

    def test_empty_board_shows_an_empty_state(self):
        with bedapp.db() as conn:
            conn.execute("DELETE FROM beds")
        page = self.admin.get("/").get_data(as_text=True)
        self.assertIn("No beds on the board yet", page)
        self.assertIn("Add wards and beds", page)
        self.assertNotIn("Add wards and beds", self.web.get("/").get_data(as_text=True))


class Filters(Stage4):
    def test_ward_status_and_search_work_together(self):
        self.patch("ICU-02", "Occupied")
        page = self.web.get("/?ward=ICU&status=Free&q=01").get_data(as_text=True)
        self.assertIn("1 of 5 beds shown", page)
        self.assertIn(f'href="/beds/{self.ids["ICU-01"]}"', page)
        self.assertNotIn(f'href="/beds/{self.ids["ICU-03"]}"', page)
        self.assertIn("<option selected>ICU</option>", page)
        self.assertIn("<option selected>Free</option>", page)
        self.assertIn('value="01"', page)

    def test_filters_stay_in_the_url_after_a_status_change(self):
        r = self.form(self.web, f"/beds/{self.ids['ICU-01']}/status", status="Occupied", version="1",
                      ward="ICU", filter_status="Free", q="01")
        self.assertEqual(r.status_code, 302)
        self.assertIn("ward=ICU", r.headers["Location"])
        self.assertIn("status=Free", r.headers["Location"])
        self.assertIn("q=01", r.headers["Location"])

    def test_no_match_shows_an_empty_state_with_a_way_out(self):
        page = self.web.get("/?q=ZZZ").get_data(as_text=True)
        self.assertIn("No beds match this filter.", page)
        self.assertIn("Clear filters", page)

    def test_search_text_is_escaped(self):
        page = self.web.get('/?q="><b>x').get_data(as_text=True)
        self.assertNotIn('"><b>x', page)
        self.assertIn("&#34;&gt;&lt;b&gt;x", page)


class BedPage(Stage4):
    def test_shows_state_timeline_and_how_long_each_status_lasted(self):
        bed = self.ids["ICU-01"]
        self.patch("ICU-01", "Occupied")
        self.patch("ICU-01", "Cleaning")
        page = self.web.get(f"/beds/{bed}").get_data(as_text=True)
        self.assertIn("<h1>ICU-01</h1>", page)
        self.assertIn("Status history", page)
        self.assertIn("by staff", page)
        self.assertIn("Cleaning for just now so far", page)   # newest: still in that status
        self.assertIn("Occupied stayed", page)                # older: how long it lasted
        self.assertIn("Showing 1&ndash;2 of 2", page)
        self.assertIn("Time in each status", page)

    def test_timeline_is_paged(self):
        bed = self.ids["MED-01"]
        self.add_events("MED-01", 25)
        page1 = self.web.get(f"/beds/{bed}").get_data(as_text=True)
        self.assertEqual(page1.count('class="tl-item'), bedapp.BED_PAGE_SIZE)
        self.assertIn("Page 1 of 2", page1)
        self.assertIn(f"/beds/{bed}?page=2", page1)
        page2 = self.web.get(f"/beds/{bed}?page=2").get_data(as_text=True)
        self.assertEqual(page2.count('class="tl-item'), 5)
        self.assertIn("Showing 21&ndash;25 of 25", page2)
        far = self.web.get(f"/beds/{bed}?page=99").get_data(as_text=True)
        self.assertIn("Page 2 of 2", far)                     # past the end: the last page
        self.assertEqual(self.web.get(f"/beds/{bed}?page=abc").status_code, 400)

    def test_durations_follow_the_events(self):
        self.add_events("MED-01", 3)  # changes 30, 20 and 10 minutes ago
        page = self.web.get(f"/beds/{self.ids['MED-01']}").get_data(as_text=True)
        self.assertEqual(page.count("stayed 10 min"), 2)
        self.assertIn("for 10 min so far", page)

    def test_no_history_yet(self):
        page = self.web.get(f"/beds/{self.ids['ICU-03']}").get_data(as_text=True)
        self.assertIn("No status changes recorded yet", page)
        self.assertIn("Not enough history yet.", page)

    def test_unknown_bed_is_a_friendly_404(self):
        r = self.web.get("/beds/999999")
        self.assertEqual(r.status_code, 404)
        self.assertIn(b"bed not found", r.data)
        self.assertIn(b"error-card", r.data)

    def test_staff_get_the_next_step_viewer_does_not(self):
        bed = self.ids["ICU-01"]
        staff = self.web.get(f"/beds/{bed}").get_data(as_text=True)
        self.assertIn("Mark Occupied", staff)
        self.assertIn('name="back" value="bed"', staff)
        viewer = self.viewer.get(f"/beds/{bed}").get_data(as_text=True)
        self.assertNotIn("Mark ", viewer)
        self.assertIn("read-only access", viewer)

    def test_change_from_bed_page_returns_there_with_a_message(self):
        bed = self.ids["ICU-01"]
        r = self.form(self.web, f"/beds/{bed}/status", status="Occupied", version="1", back="bed")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith(f"/beds/{bed}"))
        page = self.web.get(r.headers["Location"]).get_data(as_text=True)
        self.assertIn("Saved. ICU-01 is now Occupied.", page)

    def test_stale_edit_from_bed_page_explains_and_saves_nothing(self):
        bed = self.ids["ICU-01"]
        self.patch("ICU-01", "Occupied")                      # someone else, version 1 -> 2
        r = self.form(self.web, f"/beds/{bed}/status", status="Occupied", version="1", back="bed")
        self.assertIn(f"/beds/{bed}?notice=stale", r.headers["Location"])
        self.assertIn(b"changed by someone else", self.web.get(r.headers["Location"]).data)
        self.assertEqual(self.client.get("/api/beds?q=ICU-01").get_json()[0]["version"], 2)

    def test_viewer_still_cannot_post_a_change(self):
        r = self.form(self.viewer, f"/beds/{self.ids['ICU-01']}/status", status="Occupied", back="bed")
        self.assertEqual(r.status_code, 403)
        self.assertIn(b"may not do this", r.data)

    def test_retired_bed_has_no_action(self):
        bed = self.ids["MED-02"]
        self.form(self.admin, f"/admin/beds/{bed}/retire")
        page = self.web.get(f"/beds/{bed}").get_data(as_text=True)
        self.assertIn("Retired", page)
        self.assertNotIn("Mark Occupied", page)

    def test_changed_by_is_escaped(self):
        with bedapp.db() as conn:
            conn.execute("INSERT INTO bed_events (bed_id, old_status, new_status, changed_by) "
                         "VALUES (%s, 'Free', 'Occupied', '<img src=x>')", (self.ids["ICU-02"],))
        page = self.web.get(f"/beds/{self.ids['ICU-02']}").get_data(as_text=True)
        self.assertNotIn("<img src=x>", page)
        self.assertIn("&lt;img src=x&gt;", page)

    def test_needs_login(self):
        r = self.anon.get(f"/beds/{self.ids['ICU-01']}")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])


class Polling(Stage4):
    def test_needs_login(self):
        r = self.anon.get("/api/board/version")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json(), {"error": "login required"})

    def test_unchanged_board_answers_304(self):
        r = self.version()
        etag = r.headers["ETag"]
        self.assertEqual(etag, f'"{r.get_json()["version"]}"')
        self.assertEqual(r.get_json()["poll_seconds"], bedapp.POLL_SECONDS)
        again = self.web.get("/api/board/version", headers={"If-None-Match": etag})
        self.assertEqual(again.status_code, 304)
        self.assertEqual(again.data, b"")
        self.assertIn("no-cache", again.headers.get("Cache-Control", ""))

    def test_version_changes_when_a_bed_changes(self):
        before = self.version().headers["ETag"]
        self.patch("ICU-01", "Occupied")
        r = self.web.get("/api/board/version", headers={"If-None-Match": before})
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(r.headers["ETag"], before)

    def test_version_changes_on_admin_changes(self):
        seen = {self.version().get_json()["version"]}
        self.form(self.admin, "/admin/wards", name="Oncology")
        seen.add(self.version().get_json()["version"])
        self.form(self.admin, f"/admin/beds/{self.ids['MED-02']}/retire")
        seen.add(self.version().get_json()["version"])
        self.assertEqual(len(seen), 3)

    def test_version_changes_when_cleaning_runs_late(self):
        self.force_status("MED-01", "Cleaning")
        self.age("MED-01", 30)
        with mock.patch.object(bedapp, "CLEAN_WARN_MINUTES", 60):
            before = self.version().get_json()["version"]
            self.assertEqual(self.version().get_json()["version"], before)  # the clock alone: no change
        with mock.patch.object(bedapp, "CLEAN_WARN_MINUTES", 20):           # now the bed is late
            self.assertNotEqual(self.version().get_json()["version"], before)

    def test_version_does_not_extend_the_session(self):
        r = self.version()
        self.assertNotIn("Set-Cookie", r.headers)

    def test_basic_auth_clients_can_poll_too(self):
        r = self.client.get("/api/board/version")
        self.assertEqual(r.status_code, 200)

    def test_pages_carry_the_version_for_the_script(self):
        version = self.version().get_json()["version"]
        for path in ("/", f"/beds/{self.ids['ICU-01']}"):
            page = self.web.get(path).get_data(as_text=True)
            self.assertIn(f'data-version="{version}"', page)
            self.assertIn('data-poll="/api/board/version"', page)
            self.assertIn(f'data-poll-seconds="{bedapp.POLL_SECONDS}"', page)

    def test_no_js_fallback_is_kept(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn('<noscript><meta http-equiv="refresh" content="30;url=/"></noscript>', page)


class HistoryPaging(Stage4):
    def test_history_pages_through_changes(self):
        self.add_events("ICU-01", 5)
        first = self.web.get("/history?limit=2").get_data(as_text=True)
        self.assertIn("/history?page=2&amp;limit=2", first)
        last = self.web.get("/history?limit=2&page=3").get_data(as_text=True)
        self.assertEqual(last.count('data-label="When"'), 1)
        self.assertNotIn("page=4", last)
        bed = self.web.get(f"/beds/{self.ids['ICU-01']}/history?limit=2&page=2").get_data(as_text=True)
        self.assertEqual(bed.count('data-label="When"'), 2)

    def test_bad_page_value(self):
        self.assertEqual(self.web.get("/history?page=x").status_code, 400)

    def test_api_history_shape_unchanged(self):
        self.patch("ICU-01", "Occupied")
        rows = self.client.get("/api/history").get_json()
        self.assertEqual(set(rows[0]), {"id", "bed_id", "ward", "label", "old_status", "new_status",
                                        "changed_at", "changed_by"})


class ErrorPages(Stage4):
    def test_unknown_page_is_a_friendly_404_without_the_database(self):
        with mock.patch.object(bedapp, "db", side_effect=AssertionError("404 must not use the db")):
            for client in (self.anon, self.web):
                r = client.get("/no/such/page")
                self.assertEqual(r.status_code, 404)
                self.assertIn(b"We can&#39;t find that page", r.data)
                self.assertIn(b"error-card", r.data)

    def test_403_page_for_the_wrong_role(self):
        r = self.viewer.get("/admin/users")
        self.assertEqual(r.status_code, 403)
        self.assertIn(b"You don&#39;t have access to this", r.data)
        self.assertIn(b"may not do this", r.data)

    def test_csrf_failure_is_a_friendly_403(self):
        r = self.web.post(f"/beds/{self.ids['ICU-01']}/status", data={"status": "Occupied"})
        self.assertEqual(r.status_code, 403)
        self.assertIn(b"security token", r.data)
        self.assertIn(b"error-card", r.data)

    def test_405_page(self):
        r = self.web.get("/logout")
        self.assertEqual(r.status_code, 405)
        self.assertIn(b"error-card", r.data)

    def test_500_page_renders_when_the_database_is_down(self):
        with mock.patch.dict(bedapp.app.config, {"PROPAGATE_EXCEPTIONS": False}), \
                mock.patch.object(bedapp, "db", side_effect=RuntimeError("database down")):
            r = self.web.get("/")
        self.assertEqual(r.status_code, 500)
        page = r.get_data(as_text=True)
        self.assertIn("Something went wrong on our side", page)
        self.assertIn("Reference ", page)
        self.assertNotIn("database down", page)
        self.assertNotIn("Traceback", page)

    def test_api_errors_stay_json(self):
        r = self.client.get("/api/no-such-thing")
        self.assertEqual(r.status_code, 404)
        self.assertIn("error", r.get_json())
        viewer_api = bedapp.app.test_client()
        from test_bedboard import basic
        viewer_api.environ_base["HTTP_AUTHORIZATION"] = basic("viewer", PASSWORDS["viewer"])
        r = viewer_api.patch(f"/api/beds/{self.ids['ICU-01']}", json={"status": "Occupied"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("may not do this", r.get_json()["error"])

    def test_stale_api_edit_still_409(self):
        self.patch("ICU-01", "Occupied")
        r = self.patch("ICU-01", "Cleaning", version=1)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["bed"]["version"], 2)


class DatabaseDown(Stage4):
    """The database VM is off or unreachable: users must be told, not shown stale data."""

    def down(self, error=None):
        import psycopg
        return mock.patch.object(bedapp, "db", side_effect=error or psycopg.OperationalError("connection refused"))

    def test_pages_say_the_database_is_unavailable(self):
        with self.down():
            for path in ("/", f"/beds/{self.ids['ICU-01']}", "/history", "/admin/users"):
                with self.subTest(path=path):
                    r = self.web.get(path) if path != "/admin/users" else self.admin.get(path)
                    page = r.get_data(as_text=True)
                    self.assertEqual(r.status_code, 503)
                    self.assertIn("The database is unavailable", page)
                    self.assertIn("can&#39;t reach its database", page)
                    self.assertIn('<meta http-equiv="refresh" content="15">', page)  # retries without JS
                    self.assertIn("Try again now", page)
                    self.assertNotIn("connection refused", page)                      # no internals
                    self.assertEqual(r.headers.get("Retry-After"), "15")

    def test_pool_timeout_counts_as_database_down(self):
        from psycopg_pool import PoolTimeout
        with self.down(PoolTimeout("no free connection")):
            r = self.web.get("/")
        self.assertEqual(r.status_code, 503)
        self.assertIn(b"The database is unavailable", r.data)

    def test_api_and_polling_answer_503_json(self):
        with self.down():
            for client, path in ((self.web, "/api/board/version"), (self.client, "/api/beds"),
                                 (self.client, "/api/summary")):
                with self.subTest(path=path):
                    r = client.get(path)
                    self.assertEqual(r.status_code, 503)
                    self.assertEqual(r.get_json(), {"error": "database unavailable"})
                    self.assertEqual(r.headers.get("Retry-After"), "15")

    def test_changing_a_bed_while_down_is_refused_clearly(self):
        token = self.token(self.web)
        with self.down():
            r = self.web.post(f"/beds/{self.ids['ICU-01']}/status",
                              data={"status": "Occupied", "csrf_token": token})
        self.assertEqual(r.status_code, 503)
        self.assertIn(b"The database is unavailable", r.data)

    def test_login_page_while_down(self):
        with self.down():
            r = self.anon.get("/login")              # the form itself needs no database
            self.assertEqual(r.status_code, 200)
            r = self.anon.post("/login", data={"username": "staff", "password": "x",
                                               "csrf_token": ""})
        self.assertIn(r.status_code, (403, 503))     # CSRF first, then the database

    def test_probes_still_answer(self):
        with self.down():
            self.assertEqual(self.anon.get("/livez").status_code, 200)
            self.assertEqual(self.anon.get("/health").status_code, 503)
            r = self.anon.get("/static/css/app.css"); r.close()
            self.assertEqual(r.status_code, 200)

    def test_open_pages_carry_the_offline_banner_for_the_script(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("data-offline role=\"alert\" hidden", page)
        self.assertIn("The beds below may be out of date", page)
        r = self.anon.get("/static/js/app.js"); js = r.get_data(as_text=True); r.close()
        self.assertIn('"database unavailable"', js)
        self.assertIn("is-offline", js)


class Confirmations(Stage4):
    def test_disable_user_needs_a_confirm_page_first(self):
        staff = self.user_id("staff")
        users = self.admin.get("/admin/users").get_data(as_text=True)
        self.assertIn(f"/admin/users/{staff}/confirm/disable", users)
        self.assertNotIn('name="active" value="0"', users)     # no one-click disable any more
        r = self.admin.get(f"/admin/users/{staff}/confirm/disable")
        page = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Disable user staff?", page)
        self.assertIn(f'action="/admin/users/{staff}/active"', page)
        self.assertIn('name="active" value="0"', page)
        self.assertTrue(bedapp.fetch_user(staff)["active"])     # looking changes nothing
        self.form(self.admin, f"/admin/users/{staff}/active", active="0")
        self.assertFalse(bedapp.fetch_user(staff)["active"])

    def test_reset_password_is_done_on_the_confirm_page(self):
        viewer = self.user_id("viewer")
        page = self.admin.get(f"/admin/users/{viewer}/confirm/password").get_data(as_text=True)
        self.assertIn("Set a new password for viewer?", page)
        self.assertIn('type="password" name="password"', page)
        self.assertIn(f'action="/admin/users/{viewer}/password"', page)
        self.form(self.admin, f"/admin/users/{viewer}/password", password="brand-new-1")
        self.login_as("viewer", "brand-new-1")

    def test_cannot_confirm_disabling_yourself(self):
        me = self.user_id("admin")
        r = self.admin.get(f"/admin/users/{me}/confirm/disable")
        self.assertEqual(r.status_code, 302)
        self.assertIn(b"can&#39;t disable your own account", self.admin.get("/admin/users").data)

    def test_remove_bed_confirm(self):
        bed = self.ids["MED-02"]
        page = self.admin.get(f"/admin/beds/{bed}/confirm/delete").get_data(as_text=True)
        self.assertIn("Remove bed MED-02 for good?", page)
        self.assertIn(f'action="/admin/beds/{bed}/delete"', page)
        self.assertIsNotNone(bedapp.fetch_bed(bed))
        self.form(self.admin, f"/admin/beds/{bed}/delete")
        self.assertIsNone(bedapp.fetch_bed(bed))

    def test_confirm_explains_when_the_action_is_not_possible(self):
        bed = self.ids["ICU-01"]
        self.patch("ICU-01", "Occupied")
        delete = self.admin.get(f"/admin/beds/{bed}/confirm/delete").get_data(as_text=True)
        self.assertIn("can only be retired", delete)
        self.assertNotIn(f'action="/admin/beds/{bed}/delete"', delete)
        retire = self.admin.get(f"/admin/beds/{bed}/confirm/retire").get_data(as_text=True)
        self.assertIn("Only a Free bed can be retired", retire)
        self.assertNotIn('type="submit" class="btn btn-danger"', retire)

    def test_delete_ward_confirm(self):
        self.form(self.admin, "/admin/wards", name="Oncology")
        with bedapp.db() as conn:
            ward = conn.execute("SELECT id FROM wards WHERE name = 'Oncology'").fetchone()["id"]
        beds_page = self.admin.get("/admin/beds").get_data(as_text=True)
        self.assertIn("No beds in this ward yet", beds_page)
        self.assertIn(f"/admin/wards/{ward}/confirm/delete", beds_page)
        page = self.admin.get(f"/admin/wards/{ward}/confirm/delete").get_data(as_text=True)
        self.assertIn(f'action="/admin/wards/{ward}/delete"', page)

    def test_admin_pages_have_no_one_click_destructive_buttons(self):
        page = self.admin.get("/admin/beds").get_data(as_text=True)
        self.assertNotRegex(page, r'action="/admin/beds/\d+/(delete|retire)"')
        self.assertNotRegex(page, r'action="/admin/wards/\d+/delete"')

    def test_confirm_pages_are_admin_only(self):
        staff = self.user_id("staff")
        for path in (f"/admin/users/{staff}/confirm/disable", f"/admin/beds/{self.ids['ICU-01']}/confirm/delete"):
            with self.subTest(path=path):
                self.assertEqual(self.web.get(path).status_code, 403)
                self.assertEqual(self.viewer.get(path).status_code, 403)
                self.assertIn("/login", self.anon.get(path).headers["Location"])

    def test_unknown_targets_and_actions(self):
        self.assertEqual(self.admin.get("/admin/users/999999/confirm/disable").status_code, 404)
        self.assertEqual(self.admin.get(f"/admin/users/{self.user_id('staff')}/confirm/explode").status_code, 404)
        self.assertEqual(self.admin.get("/admin/beds/999999/confirm/delete").status_code, 404)
        self.assertEqual(self.admin.get("/admin/wards/999999/confirm/delete").status_code, 404)

    def test_confirm_page_escapes_names(self):
        self.form(self.admin, "/admin/wards", name="Ward <b>")
        # The name rules refuse < and >, so nothing reaches the page; check the refusal instead.
        self.assertIn(b"ward name must be", self.admin.get("/admin/beds").data)


if __name__ == "__main__":
    unittest.main()

"""Tests for the demo features (image 1.9): ward screen, change highlights and full-ward alerts
(the page hooks they need), and times shown in the hospital's time zone.

Same rules as test_bedboard.py: needs a PostgreSQL database whose name ends in _test (WIPED).
"""
import unittest
from datetime import datetime, timezone

from test_stage4 import Stage4, INLINE_HANDLER, INLINE_SCRIPT, INLINE_STYLE, bedapp  # noqa: F401


class WardScreen(Stage4):
    def test_needs_login(self):
        r = self.anon.get("/screen")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

    def test_every_role_sees_every_active_bed_as_a_tile(self):
        for client in (self.viewer, self.web, self.admin):
            page = client.get("/screen").get_data(as_text=True)
            for label, bed_id in self.ids.items():
                self.assertIn(f'data-bed="{bed_id}"', page)
                self.assertIn(f'data-name="{label}"', page)
            self.assertIn('data-ward="ICU" data-free="3"', page)
            self.assertNotIn("Mark ", page)                      # read-only for everyone

    def test_retired_beds_are_left_out(self):
        self.form(self.admin, f"/admin/beds/{self.ids['MED-02']}/retire")
        page = self.web.get("/screen").get_data(as_text=True)
        self.assertNotIn(f'data-bed="{self.ids["MED-02"]}"', page)

    def test_full_ward_and_late_cleaning_are_marked(self):
        for label in ("ICU-01", "ICU-02", "ICU-03"):
            self.force_status(label, "Occupied")
        self.force_status("MED-01", "Cleaning")
        self.age("MED-01", bedapp.CLEAN_WARN_MINUTES + 3)
        page = self.web.get("/screen").get_data(as_text=True)
        self.assertIn('class="screen-ward level-full" data-ward="ICU" data-free="0"', page)
        self.assertIn("tile tile-cleaning tile-late", page)

    def test_updates_itself_and_has_no_inline_code(self):
        page = self.web.get("/screen").get_data(as_text=True)
        self.assertIn('data-poll="/api/board/version"', page)
        self.assertIn("data-fullscreen", page)
        self.assertIn("data-alerts", page)
        self.assertNotIn('class="topbar"', page)                 # its own slim bar instead
        self.assertIsNone(INLINE_SCRIPT.search(page))
        self.assertIsNone(INLINE_HANDLER.search(page))
        self.assertIsNone(INLINE_STYLE.search(page))

    def test_linked_from_navigation_for_every_role(self):
        for client in (self.viewer, self.web, self.admin):
            self.assertIn('href="/screen"', client.get("/").get_data(as_text=True))

    def test_empty_board(self):
        with bedapp.db() as conn:
            conn.execute("DELETE FROM beds")
        self.assertIn(b"No beds on the board yet", self.web.get("/screen").data)


class ChangeHooks(Stage4):
    def test_board_rows_and_wards_carry_what_the_script_compares(self):
        self.patch("ICU-01", "Occupied")
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn(f'data-bed="{self.ids["ICU-01"]}" data-v="2" data-name="ICU-01" data-status="Occupied"', page)
        self.assertIn('data-ward="ICU" data-free="2"', page)

    def test_overdue_row_markup_is_unchanged(self):
        self.force_status("MED-01", "Cleaning")
        self.age("MED-01", bedapp.CLEAN_WARN_MINUTES + 3)
        self.assertIn('<tr class="overdue">', self.web.get("/").get_data(as_text=True))

    def test_alerts_button_and_toast_area(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("data-alerts hidden", page)                # shown by the script only
        self.assertIn('class="toasts" data-toasts aria-live="polite"', page)

    def test_script_builds_toasts_as_text_only(self):
        r = self.anon.get("/static/js/app.js")
        js = r.get_data(as_text=True)
        r.close()
        self.assertIn("t.textContent = text", js)                  # toasts: text only
        # innerHTML is used once: to swap in our own server-rendered (escaped) page content.
        self.assertEqual(js.count("innerHTML"), 2)
        self.assertIn("el.innerHTML = other.innerHTML", js)
        self.assertIn("DOMParser", js)
        self.assertIn("Notification", js)
        self.assertIn("sessionStorage", js)


class StayInPlace(Stage4):
    """Clicking "Mark ..." or an incoming change must not send the user back to the top."""

    def test_no_js_redirect_comes_back_to_the_changed_bed(self):
        bed = self.ids["MED-01"]
        r = self.form(self.web, f"/beds/{bed}/status", status="Occupied", version="1", q="MED")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith(f"#bed-{bed}"), r.headers["Location"])
        self.assertIn("q=MED", r.headers["Location"])
        page = self.web.get("/?q=MED").get_data(as_text=True)
        self.assertIn(f'id="bed-{bed}"', page)

    def test_pages_mark_the_parts_the_script_swaps(self):
        for path in ("/", f"/beds/{self.ids['ICU-01']}", "/screen"):
            page = self.web.get(path).get_data(as_text=True)
            self.assertIn('data-swap="main"', page)
        self.assertIn('data-swap="total"', self.web.get("/screen").get_data(as_text=True))

    def test_script_saves_status_changes_in_place(self):
        r = self.anon.get("/static/js/app.js")
        js = r.get_data(as_text=True)
        r.close()
        self.assertIn("e.preventDefault()", js)
        self.assertIn("/^\\/beds\\/\\d+\\/status$/", js)       # only the status forms
        self.assertIn("history.replaceState", js)
        self.assertNotIn("location.reload(); }, wait", js)            # no timed full reloads


    def test_background_requests_never_trigger_the_browser_login_dialog(self):
        r = self.anon.get("/api/board/version", headers={"X-Requested-With": "fetch"})
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("WWW-Authenticate", r.headers)
        self.assertIn("Basic", self.anon.get("/api/board/version").headers["WWW-Authenticate"])  # curl still asked
        r = self.anon.get("/static/js/app.js")
        js = r.get_data(as_text=True)
        r.close()
        self.assertEqual(js.count('"X-Requested-With": "fetch"'), 3)

    def test_polls_every_five_seconds_and_survives_a_sign_out(self):
        self.assertEqual(bedapp.POLL_SECONDS, 5)
        self.assertIn('data-poll-seconds="5"', self.web.get("/").get_data(as_text=True))
        r = self.anon.get("/static/js/app.js")
        js = r.get_data(as_text=True)
        r.close()
        self.assertIn("signedOut = true; delay = 10000;", js)        # keeps checking after a 401
        self.assertIn("if (signedOut && (r.ok || r.status === 304))", js)


class LocalTime(Stage4):
    def test_format_uses_the_hospital_time_zone(self):
        utc = datetime(2026, 12, 17, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(bedapp.format_when(utc), "18 Dec 2026, 00:30")       # Cairo is UTC+2 in winter
        self.assertEqual(bedapp.format_stamp(utc), "2026-12-18 00:30:00")
        self.assertEqual(bedapp.format_when(datetime(2026, 12, 17, 22, 30)), "18 Dec 2026, 00:30")  # naive = UTC
        self.assertEqual(bedapp.format_when(None), "")

    def test_history_shows_local_times(self):
        with bedapp.db() as conn:
            conn.execute("INSERT INTO bed_events (bed_id, old_status, new_status, changed_at, changed_by) "
                         "VALUES (%s, 'Free', 'Occupied', '2026-12-17 22:30:00+00', 'staff')",
                         (self.ids["ICU-01"],))
        page = self.web.get("/history").get_data(as_text=True)
        self.assertIn("2026-12-18 00:30:00", page)
        self.assertNotIn("2026-12-17 22:30:00", page)

    def test_footer_says_which_clock(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("Times in Cairo time (UTC+", page)


if __name__ == "__main__":
    unittest.main()

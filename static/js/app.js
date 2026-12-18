/* Bed Board 1.9: small progressive enhancements. Every page works without this file;
   the server still checks every action, role and security token.
   Updates replace the page content in place (no full reload), so the scroll position,
   open menus and anything being typed stay where they are. */
(function () {
  "use strict";

  var root = document.documentElement;
  var body = document.body;
  function $(sel, scope) { return (scope || document).querySelector(sel); }
  function $$(sel, scope) { return Array.prototype.slice.call((scope || document).querySelectorAll(sel)); }
  function store(area, key, value) {   // storage can be off or full: never let that break the page
    try {
      if (value === undefined) return window[area].getItem(key);
      window[area].setItem(key, value);
    } catch (e) { /* ignore */ }
    return null;
  }

  /* ---------- Theme toggle: light <-> dark, remembered in a cookie the server reads ---------- */
  function darkNow() {
    var t = root.getAttribute("data-theme");
    if (t === "dark") return true;
    if (t === "light") return false;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  var toggle = document.getElementById("theme-toggle");
  if (toggle) {
    toggle.hidden = false;
    toggle.addEventListener("click", function () {
      var next = darkNow() ? "light" : "dark";
      root.setAttribute("data-theme", next);
      var secure = location.protocol === "https:" ? "; Secure" : "";
      document.cookie = "bb_theme=" + next + "; Path=/; Max-Age=31536000; SameSite=Lax" + secure;
    });
  }

  /* ---------- Durations keep counting between updates ---------- */
  // Same wording as the server's format_duration().
  function duration(seconds) {
    var minutes = Math.floor(Math.max(0, seconds) / 60);
    if (minutes < 1) return "just now";
    if (minutes < 60) return minutes + " min";
    var hours = Math.floor(minutes / 60);
    minutes = minutes % 60;
    if (hours < 24) return hours + " h " + (minutes < 10 ? "0" : "") + minutes + " min";
    return Math.floor(hours / 24) + " d " + (hours % 24) + " h";
  }
  var skew = 0;  // server clock minus ours
  function readServerClock(fromBody) {
    var serverNow = parseInt(fromBody.getAttribute("data-now"), 10);
    if (!isNaN(serverNow)) skew = serverNow - Date.now() / 1000;
  }
  readServerClock(body);
  function tickDurations() {
    var now = Date.now() / 1000 + skew;
    $$("[data-since]").forEach(function (el) {
      var since = parseInt(el.getAttribute("data-since"), 10);
      if (!isNaN(since)) el.textContent = duration(now - since);
    });
  }
  setInterval(tickDurations, 30000);

  /* ---------- Toasts (text only, never HTML) ---------- */
  function toast(text, kind) {
    var box = $("[data-toasts]");
    if (!box) return;
    var t = document.createElement("div");
    t.className = "toast" + (kind ? " toast-" + kind : "");
    t.setAttribute("role", kind === "danger" ? "alert" : "status");
    t.textContent = text;
    box.appendChild(t);
    var stay = kind === "danger" ? 9000 : 6000;
    setTimeout(function () { t.classList.add("toast-out"); }, stay);
    setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, stay + 600);
  }

  /* ---------- Full-ward alerts: sound + browser notification, switched on by the user ---------- */
  var ALERT_KEY = "bb:alerts";
  function alertsOn() { return store("localStorage", ALERT_KEY) === "on"; }
  function beep() {
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      var ctx = new Ctx(), t0 = ctx.currentTime;
      [880, 660].forEach(function (f, i) {
        var o = ctx.createOscillator(), g = ctx.createGain();
        o.frequency.value = f; o.type = "sine";
        g.gain.setValueAtTime(0.0001, t0 + i * 0.28);
        g.gain.exponentialRampToValueAtTime(0.25, t0 + i * 0.28 + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + i * 0.28 + 0.25);
        o.connect(g); g.connect(ctx.destination); o.start(t0 + i * 0.28); o.stop(t0 + i * 0.28 + 0.26);
      });
    } catch (e) { /* sound is a bonus: the toast still shows */ }
  }
  function wardFull(name) {
    toast(name + " is now full: no free beds left.", "danger");
    if (!alertsOn()) return;
    beep();
    if (window.Notification && Notification.permission === "granted") {
      try { new Notification("Bed Board: " + name + " is full", { body: "No free beds left in " + name + ".", tag: "bb-full-" + name }); } catch (e) { /* ignore */ }
    }
  }
  function showAlertState() {
    $$("[data-alerts]").forEach(function (btn) {
      btn.hidden = false;
      btn.setAttribute("aria-pressed", alertsOn() ? "true" : "false");
      btn.title = alertsOn() ? "Full-ward alerts are on (click to turn off)" : "Turn on full-ward alerts";
    });
  }

  /* ---------- What changed since this page was last shown: highlight + toast ---------- */
  function snapshot() {
    var snap = { t: Date.now(), beds: {}, wards: {} };
    $$("[data-bed]").forEach(function (el) {
      snap.beds[el.getAttribute("data-bed")] = [el.getAttribute("data-v"), el.getAttribute("data-name"), el.getAttribute("data-status")];
    });
    $$("[data-ward]").forEach(function (el) {
      snap.wards[el.getAttribute("data-ward")] = parseInt(el.getAttribute("data-free"), 10);
    });
    return snap;
  }
  function compareWithLast() {
    if (!$("[data-bed], [data-ward]")) return;
    var key = "bb:snap:" + location.pathname, prev = null, cur = snapshot();
    try { prev = JSON.parse(store("sessionStorage", key) || "null"); } catch (e) { prev = null; }
    store("sessionStorage", key, JSON.stringify(cur));
    if (!prev || Date.now() - prev.t > 30 * 60 * 1000) return;  // first visit, or too long ago
    var changes = [];
    Object.keys(cur.beds).forEach(function (id) {
      var was = prev.beds[id], now = cur.beds[id];
      if (was && was[0] !== now[0]) {
        changes.push(now[1] + " is now " + now[2]);
        var cell = $('[data-bed="' + id + '"]');
        var row = cell && (cell.closest("tr") || cell);
        if (row) row.classList.add("just-changed");
      }
    });
    if (changes.length) {
      toast(changes.slice(0, 3).join(" \u00b7 ") + (changes.length > 3 ? " \u00b7 +" + (changes.length - 3) + " more" : ""));
    }
    Object.keys(cur.wards).forEach(function (w) {
      if (prev.wards[w] > 0 && cur.wards[w] === 0) wardFull(w);
    });
  }

  /* ---------- Live chip ---------- */
  function setLive(state, text) {
    var live = $(".live");
    if (!live) return;
    live.classList.remove("is-on", "is-stale", "is-off");
    live.classList.add(state);
    var label = $("[data-live-text]");
    if (label && text) label.textContent = text;
  }
  function clock(d) {
    d = d || new Date();
    function two(n) { return (n < 10 ? "0" : "") + n; }
    return two(d.getHours()) + ":" + two(d.getMinutes()) + ":" + two(d.getSeconds());
  }

  /* Things to (re)do whenever the page content is new: first load and every in-place update. */
  function afterContent() {
    tickDurations();
    compareWithLast();
    showAlertState();
  }

  /* ---------- In-place update: fetch the same page and swap its content ---------- */
  var pageVersion = body.getAttribute("data-version");
  // The HTML comes from our own server, already escaped by Jinja; CSP stops any inline script.
  function swapFrom(html) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    if (!$("[data-swap='main']", doc)) return false;
    $$("[data-swap]").forEach(function (el) {
      var other = $("[data-swap='" + el.getAttribute("data-swap") + "']", doc);
      if (other) el.innerHTML = other.innerHTML;
    });
    var v = doc.body.getAttribute("data-version");
    if (v) { pageVersion = v; body.setAttribute("data-version", v); }
    readServerClock(doc.body);
    if (doc.title) document.title = doc.title;
    afterContent();
    return true;
  }
  function softRefresh() {
    return fetch(location.href, { credentials: "same-origin", cache: "no-store",
                                  headers: { "Accept": "text/html", "X-Requested-With": "fetch" } })
      .then(function (r) {
        if (r.url.indexOf("/login") !== -1) throw new Error("logged out");
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.text();
      })
      .then(function (html) { if (!swapFrom(html)) throw new Error("no content"); });
  }
  // The address after a status change, minus the one-off ?notice=, so later updates don't repeat it.
  function quietAddress(url) {
    var u = new URL(url);
    u.searchParams.delete("notice");
    return u.pathname + (u.searchParams.toString() ? "?" + u.searchParams.toString() : "");
  }

  /* ---------- Status changes ("Mark ...") without leaving the page ---------- */
  document.addEventListener("submit", function (e) {
    var form = e.target;
    var action = form.getAttribute("action") || "";
    if (form.method.toLowerCase() !== "post" || !/^\/beds\/\d+\/status$/.test(action) || !window.fetch) return;
    e.preventDefault();
    if (form.classList.contains("is-busy")) return;
    form.classList.add("is-busy");
    fetch(action, { method: "POST", body: new FormData(form), credentials: "same-origin",
                    headers: { "Accept": "text/html", "X-Requested-With": "fetch" } })
      .then(function (r) {
        if (!r.ok || r.url.indexOf("/login") !== -1) {
          // Refused (403, 400, database down...): nothing was saved, so let the browser send it
          // the normal way and show the server's own page.
          form.classList.remove("is-busy");
          HTMLFormElement.prototype.submit.call(form);
          return null;
        }
        return r.text().then(function (html) {
          var target = new URL(r.url);
          if (target.pathname === location.pathname && swapFrom(html)) {
            history.replaceState(null, "", quietAddress(r.url));
          } else {
            window.location.href = r.url;   // saved; the answer is on another page
          }
        });
      })
      .catch(function () { form.classList.remove("is-busy"); HTMLFormElement.prototype.submit.call(form); });
  });

  /* ---------- Ward screen: clock and full screen ---------- */
  var clockEl = $("[data-clock]");
  if (clockEl) {
    var tickClock = function () {
      var d = new Date();
      clockEl.textContent = (d.getHours() < 10 ? "0" : "") + d.getHours() + ":" + (d.getMinutes() < 10 ? "0" : "") + d.getMinutes();
    };
    tickClock(); setInterval(tickClock, 15000);
  }
  var fsBtn = $("[data-fullscreen]");
  if (fsBtn && root.requestFullscreen) {
    fsBtn.hidden = false;
    fsBtn.addEventListener("click", function () {
      if (document.fullscreenElement) { document.exitFullscreen(); } else { root.requestFullscreen(); }
    });
  }

  /* ---------- Near-live board: poll a tiny version endpoint, update in place on change ---------- */
  var pollUrl = body.getAttribute("data-poll");
  var base = Math.max(3, parseInt(body.getAttribute("data-poll-seconds"), 10) || 5) * 1000;
  var delay = base;
  var etag = null;
  var timer = null;
  var stopped = false;
  var changed = false;   // the board changed while the user was busy
  var failures = 0;      // failed checks in a row
  var downSince = null;  // when the first of them happened
  var signedOut = false; // the session ended, e.g. someone logged in as another user in another tab

  // Someone is typing or choosing, a change is being saved, or a menu is open:
  // don't change the page under them.
  function busy() {
    var a = document.activeElement;
    if (a && (a.tagName === "INPUT" || a.tagName === "SELECT" || a.tagName === "TEXTAREA")) return true;
    if ($("form.is-busy")) return true;
    return !!$("details[open]");
  }
  function update() {
    changed = false;
    var b = $("[data-live-refresh]");
    if (b) b.hidden = true;
    softRefresh().then(function () {
      setLive("is-on", "Live \u00b7 updated " + clock());
    }, function () { stopped = true; location.reload(); });
  }

  // The server or its database can't be reached: say so loudly and grey out the stale board.
  // One failed check can be a pod restarting, so the database case shows at once and the
  // others after two failures in a row (about 30 s).
  function failed(kind) {
    failures += 1;
    if (!downSince) downSince = new Date();
    var dbDown = kind === "db";
    setLive("is-stale", dbDown ? "Database unavailable \u00b7 retrying" : "Connection problem \u00b7 retrying");
    var banner = $("[data-offline]");
    if (!banner || (!dbDown && failures < 2)) return;
    var title = $("[data-offline-title]");
    if (title) {
      title.textContent = (dbDown ? "Can't reach the database" : "Can't reach Bed Board") + " since " + clock(downSince) + ".";
    }
    banner.hidden = false;
    body.classList.add("is-offline");
  }
  function recovered() {
    var wasDown = body.classList.contains("is-offline");
    failures = 0;
    downSince = null;
    if (!wasDown) return false;
    body.classList.remove("is-offline");
    var banner = $("[data-offline]");
    if (banner) banner.hidden = true;
    update();                    // fresh data, same scroll position
    return true;
  }

  function schedule(ms) {
    clearTimeout(timer);
    if (pollUrl && !stopped && !document.hidden) timer = setTimeout(check, ms);
  }

  function check() {
    var headers = { "Accept": "application/json", "X-Requested-With": "fetch" };
    if (etag) headers["If-None-Match"] = etag;
    var ctrl = window.AbortController ? new AbortController() : null;
    var guard = ctrl ? setTimeout(function () { ctrl.abort(); }, 12000) : null;
    fetch(pollUrl, { headers: headers, credentials: "same-origin", cache: "no-store",
                     signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) {
        clearTimeout(guard);
        if (r.status === 304) {
          delay = base;
          if (recovered()) return null;
          if (changed) { if (!busy()) update(); return null; }
          setLive("is-on", "Live \u00b7 checked " + clock());
          return null;
        }
        if (r.status === 401) {
          // Logged out: expired, disabled, or another tab of this browser logged in as someone
          // else (tabs share one login cookie). Keep checking slowly and pick up a new login.
          signedOut = true; delay = 10000;
          setLive("is-off", "Signed out \u00b7 log in again (this tab follows)");
          return null;
        }
        if (signedOut && (r.ok || r.status === 304)) {   // logged in again: possibly as another user
          stopped = true; location.reload(); return null;
        }
        if (r.status === 503 || r.status === 502 || r.status === 504 || r.status === 500 || r.status === 429) {
          var after = parseInt(r.headers.get("Retry-After"), 10);
          // Keep checking at least every 30 s while it is down, so recovery shows quickly.
          delay = Math.min(Math.max(delay * 2, (after || 0) * 1000), 30000);
          var type = r.headers.get("Content-Type") || "";
          if (r.status === 503 && type.indexOf("application/json") !== -1) {
            return r.json().then(function (data) {
              failed(data && data.error === "database unavailable" ? "db" : "server");
              return null;
            }, function () { failed("server"); return null; });
          }
          if (r.status === 429) { setLive("is-stale", "Server busy \u00b7 retrying"); return null; }
          failed("server");
          return null;
        }
        if (!r.ok) throw new Error("HTTP " + r.status);
        etag = r.headers.get("ETag") || etag;
        return r.json();
      })
      .then(function (data) {
        if (!data) return;
        delay = base;
        if (recovered()) return;
        if (data.version && pageVersion && data.version !== pageVersion) {
          if (busy()) {
            changed = true;
            var b = $("[data-live-refresh]");
            if (b) b.hidden = false;
            setLive("is-stale", "New changes");
          } else {
            update();
          }
          return;
        }
        setLive("is-on", "Live \u00b7 checked " + clock());
      })
      .catch(function () {
        clearTimeout(guard);
        delay = Math.min(delay * 2, 30000);
        failed("server");
      })
      .then(function () { schedule(delay); });
  }

  /* ---------- Delegated clicks (buttons inside swapped content keep working) ---------- */
  document.addEventListener("click", function (e) {
    var t = e.target.closest ? e.target.closest("[data-alerts], [data-live-refresh], [data-offline-retry]") : null;
    if (!t) return;
    if (t.hasAttribute("data-alerts")) {
      if (alertsOn()) { store("localStorage", ALERT_KEY, "off"); toast("Full-ward alerts are off."); showAlertState(); return; }
      store("localStorage", ALERT_KEY, "on");
      if (window.Notification && Notification.permission === "default") Notification.requestPermission();
      beep();
      toast("Full-ward alerts are on: you'll hear a sound when a ward has no free beds left.");
      showAlertState();
    } else if (t.hasAttribute("data-live-refresh")) {
      update();
    } else if (pollUrl) {
      clearTimeout(timer); check();
    }
  });

  afterContent();
  if (!pollUrl || !window.fetch) return;

  // Pause while the tab is hidden; check at once when it comes back.
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { clearTimeout(timer); } else if (!stopped) { check(); }
  });
  setLive("is-on", "Live \u00b7 updates every " + Math.round(base / 1000) + " s");
  schedule(base);
})();

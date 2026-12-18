/* Bed Board 1.7: small progressive enhancements. Every page works without this file;
   the server still checks every action, role and security token. */
(function () {
  "use strict";

  var root = document.documentElement;
  var body = document.body;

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

  /* ---------- Durations keep counting between reloads ---------- */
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
  var serverNow = parseInt(body.getAttribute("data-now"), 10);
  var skew = isNaN(serverNow) ? 0 : serverNow - Date.now() / 1000;  // server clock minus ours
  function tickDurations() {
    var now = Date.now() / 1000 + skew;
    var spans = document.querySelectorAll("[data-since]");
    for (var i = 0; i < spans.length; i++) {
      var since = parseInt(spans[i].getAttribute("data-since"), 10);
      if (!isNaN(since)) spans[i].textContent = duration(now - since);
    }
  }
  if (document.querySelector("[data-since]")) setInterval(tickDurations, 30000);

  /* ---------- Near-live board: poll a tiny version endpoint, reload only on change ---------- */
  var pollUrl = body.getAttribute("data-poll");
  if (!pollUrl || !window.fetch) return;

  var pageVersion = body.getAttribute("data-version");
  var base = Math.max(10, parseInt(body.getAttribute("data-poll-seconds"), 10) || 15) * 1000;
  var delay = base;
  var etag = null;
  var timer = null;
  var stopped = false;
  var changed = false;   // the board changed while the user was busy
  var failures = 0;      // failed checks in a row
  var downSince = null;  // when the first of them happened
  var live = document.querySelector(".live");
  var liveText = document.querySelector("[data-live-text]");
  var refreshBtn = document.querySelector("[data-live-refresh]");
  var banner = document.querySelector("[data-offline]");
  var bannerTitle = document.querySelector("[data-offline-title]");
  var retryBtn = document.querySelector("[data-offline-retry]");

  function setLive(state, text) {
    if (!live) return;
    live.classList.remove("is-on", "is-stale", "is-off");
    live.classList.add(state);
    if (liveText && text) liveText.textContent = text;
  }
  function clock(d) {
    d = d || new Date();
    function two(n) { return (n < 10 ? "0" : "") + n; }
    return two(d.getHours()) + ":" + two(d.getMinutes()) + ":" + two(d.getSeconds());
  }
  // Someone is typing, choosing or has a menu open: don't pull the page from under them.
  function busy() {
    var a = document.activeElement;
    if (a && (a.tagName === "INPUT" || a.tagName === "SELECT" || a.tagName === "TEXTAREA")) return true;
    return !!document.querySelector("details[open]");
  }
  function reload() { window.location.reload(); }
  if (refreshBtn) refreshBtn.addEventListener("click", reload);

  // The server or its database can't be reached: say so loudly and grey out the stale board.
  // One failed check can be a pod restarting, so the database case shows at once and the
  // others after two failures in a row (about 30 s).
  function failed(kind) {
    failures += 1;
    if (!downSince) downSince = new Date();
    var dbDown = kind === "db";
    setLive("is-stale", dbDown ? "Database unavailable \u00b7 retrying" : "Connection problem \u00b7 retrying");
    if (!banner || (!dbDown && failures < 2)) return;
    if (bannerTitle) {
      bannerTitle.textContent = (dbDown ? "Can't reach the database" : "Can't reach Bed Board") +
        " since " + clock(downSince) + ".";
    }
    banner.hidden = false;
    body.classList.add("is-offline");
  }
  function recovered() {
    var wasDown = body.classList.contains("is-offline");
    failures = 0;
    downSince = null;
    if (wasDown) { stopped = true; reload(); return true; }  // fresh data, clean page
    return false;
  }
  if (retryBtn) retryBtn.addEventListener("click", function () { clearTimeout(timer); check(); });

  function schedule(ms) {
    clearTimeout(timer);
    if (!stopped && !document.hidden) timer = setTimeout(check, ms);
  }

  function check() {
    var headers = { "Accept": "application/json" };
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
          if (changed) { if (!busy()) { stopped = true; reload(); } return null; }
          setLive("is-on", "Live \u00b7 checked " + clock());
          return null;
        }
        if (r.status === 401) {  // logged out (expired, disabled): stop and say so
          stopped = true; setLive("is-off", "Signed out \u00b7 reload to log in"); return null;
        }
        if (r.status === 503 || r.status === 502 || r.status === 504 || r.status === 500 || r.status === 429) {
          var after = parseInt(r.headers.get("Retry-After"), 10);
          // Keep checking at least every 30 s while it is down, so recovery shows quickly.
          delay = Math.min(Math.max(delay * 2, (after || 0) * 1000), 30000);
          var type = r.headers.get("Content-Type") || "";
          if (r.status === 503 && type.indexOf("application/json") !== -1) {
            return r.json().then(function (body) {
              failed(body && body.error === "database unavailable" ? "db" : "server");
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
            if (refreshBtn) refreshBtn.hidden = false;
            setLive("is-stale", "New changes");
          } else {
            stopped = true;
            reload();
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

  // Pause while the tab is hidden; check at once when it comes back.
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { clearTimeout(timer); } else if (!stopped) { check(); }
  });
  setLive("is-on", "Live \u00b7 updates every " + Math.round(base / 1000) + " s");
  schedule(base);
})();

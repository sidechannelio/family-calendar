// Wall display only: dim the screen at night and blank it while everyone sleeps; a tap
// wakes it for a few minutes. After a while without a touch it switches to the
// screensaver page, and a tap there goes back. Which browser is the wall display is saved in localStorage
// ("wallDisplay"), set by the switch in Settings or by opening any page with ?kiosk=1.
(function () {
  "use strict";
  var root = document.documentElement;

  function store(kind) {
    try { return window[kind]; } catch (e) { return null; }
  }
  var local = store("localStorage");
  var session = store("sessionStorage");

  // ?kiosk=1 / ?kiosk=0 turns wall-display mode on or off for this browser.
  var param = new URLSearchParams(window.location.search).get("kiosk");
  if ((param === "1" || param === "0") && local) {
    try { local.setItem("wallDisplay", param); } catch (e) { /* private mode */ }
  }
  function isWall() {
    try { return !!local && local.getItem("wallDisplay") === "1"; } catch (e) { return false; }
  }
  root.classList.toggle("wall", isWall());

  // The Settings switch.
  var toggle = document.getElementById("wall-display-switch");
  function showToggle() {
    if (!toggle) return;
    toggle.classList.toggle("on", isWall());
    toggle.setAttribute("aria-pressed", isWall() ? "true" : "false");
  }
  if (toggle) {
    showToggle();
    toggle.addEventListener("click", function () {
      try { local.setItem("wallDisplay", isWall() ? "0" : "1"); } catch (e) { return; }
      root.classList.toggle("wall", isWall());
      showToggle();
      update();
    });
  }

  var cfg = {};
  try { cfg = JSON.parse(document.body.dataset.screen || "{}"); } catch (e) { /* defaults */ }
  var wakeMs = (cfg.wakeMinutes || 5) * 60 * 1000;
  var clockFmt = new Intl.DateTimeFormat("en-GB", {
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    timeZone: document.body.dataset.timezone || undefined,
  });

  function minutes(hhmm) {
    var parts = hhmm.split(":");
    return Number(parts[0]) * 60 + Number(parts[1]);
  }
  // Windows may cross midnight (21:00-06:30). Equal start and end means never.
  function inWindow(win, now) {
    var start = minutes(win[0]), end = minutes(win[1]);
    if (start === end) return false;
    return start < end ? now >= start && now < end : now >= start || now < end;
  }

  // Last touch, kept across the page's periodic reloads so a reload doesn't wake it.
  function lastActivity() {
    try { return Number(session && session.getItem("lastActivity")) || 0; } catch (e) { return 0; }
  }
  var lastSaved = 0;
  function noteActivity() {
    var now = Date.now();
    if (now - lastSaved < 5000) return;
    lastSaved = now;
    try { session.setItem("lastActivity", String(now)); } catch (e) { /* ignore */ }
  }

  // A new session (the kiosk just started) counts as activity, so the screen starts out
  // awake instead of going straight to sleep or the screensaver.
  if (!lastActivity()) noteActivity();

  var sleepLayer = document.getElementById("screen-sleep");

  function state() {
    if (!isWall()) return "";
    var now = minutes(clockFmt.format(new Date()));
    if (cfg.sleep && inWindow(cfg.sleep, now) && Date.now() - lastActivity() > wakeMs) {
      return "sleeping";
    }
    if (cfg.dim && inWindow(cfg.dim, now)) return "dimmed";
    return "";
  }

  function update() {
    var st = state();
    var wasAsleep = root.classList.contains("sleeping");
    root.classList.toggle("sleeping", st === "sleeping");
    root.classList.toggle("dimmed", st === "dimmed");
    if (cfg.dim) root.style.setProperty("--dim", String(1 - cfg.dim[2] / 100));
    try { session.setItem("screenState", st); } catch (e) { /* ignore */ }
    if (st !== "sleeping") maybeScreensaver();
    if (st === "sleeping" && !wasAsleep) {
      // Nobody's looking: put away open sheets and the keyboard.
      Array.prototype.forEach.call(document.querySelectorAll("dialog[open]"), function (d) { d.close(); });
      if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    }
  }

  function maybeScreensaver() {
    if (!isWall() || !cfg.saver || window.location.pathname === "/screensaver") return;
    if (Date.now() - lastActivity() < cfg.saver * 60 * 1000) return;
    // Not in the middle of something: an open sheet or a field being typed in.
    if (document.querySelector("dialog[open]")) return;
    var active = document.activeElement;
    if (active && active.matches("input, select, textarea")) return;
    window.location.href = "/screensaver?back=" +
      encodeURIComponent(window.location.pathname + window.location.search);
  }

  // Any touch counts as activity (capture: before other handlers can stop it).
  document.addEventListener("pointerdown", noteActivity, true);
  document.addEventListener("keydown", noteActivity, true);

  // Waking takes the whole tap, so it doesn't also press whatever is underneath.
  if (sleepLayer) {
    sleepLayer.addEventListener("click", function (e) {
      e.stopPropagation();
      lastSaved = 0;
      noteActivity();
      update();
    });
  }

  update();
  setInterval(update, 15 * 1000);
  window.screenAsleep = function () { return root.classList.contains("sleeping"); };
})();

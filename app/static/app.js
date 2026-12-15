// Keep the clock current and the page fresh without a framework.
(function () {
  "use strict";
  var tz = document.body.dataset.timezone || undefined;
  var clock = document.getElementById("clock");
  var timeFmt = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: tz });
  var dayFmt = new Intl.DateTimeFormat("en-CA", { timeZone: tz }); // YYYY-MM-DD
  var loadedDay = dayFmt.format(new Date());
  var loadedAt = Date.now();
  var RELOAD_MS = 10 * 60 * 1000;

  function tick() {
    var now = new Date();
    if (clock) clock.textContent = timeFmt.format(now);
    // Reload when the day rolls over (moves "today") or periodically for new data.
    if (dayFmt.format(now) !== loadedDay || Date.now() - loadedAt > RELOAD_MS) {
      window.location.reload();
    }
  }

  tick();
  setInterval(tick, 15 * 1000);
})();

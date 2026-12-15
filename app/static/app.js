// Keep the clock current, the page fresh, and handle homework actions without a framework.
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
    // Reload when the day rolls over (moves "today") or periodically for new data,
    // but not while someone is filling in a form.
    var busy = document.querySelector("dialog[open]");
    if (!busy && (dayFmt.format(now) !== loadedDay || Date.now() - loadedAt > RELOAD_MS)) {
      window.location.reload();
    }
  }

  tick();
  setInterval(tick, 15 * 1000);

  // Request a fragment and swap each top-level element in it for the element with the same id.
  function swap(url, init) {
    return fetch(url, init).then(function (resp) {
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      return resp.text();
    }).then(function (html) {
      var tpl = document.createElement("template");
      tpl.innerHTML = html.trim();
      Array.prototype.slice.call(tpl.content.children).forEach(function (fresh) {
        var old = fresh.id && document.getElementById(fresh.id);
        if (!old) return;
        // Keep every scrolled list where the finger left it.
        var oldScrollers = [old].concat(Array.prototype.slice.call(old.querySelectorAll(".hw-section, .completed")));
        var tops = oldScrollers.map(function (el) { return el.scrollTop; });
        old.replaceWith(fresh);
        var freshScrollers = [fresh].concat(Array.prototype.slice.call(fresh.querySelectorAll(".hw-section, .completed")));
        freshScrollers.forEach(function (el, i) { if (tops[i]) el.scrollTop = tops[i]; });
      });
    });
  }

  function postAndSwap(url, body) {
    return swap(url, { method: "POST", body: body });
  }

  document.addEventListener("click", function (e) {
    var el = e.target.closest("[data-post], [data-open], [data-close]");
    if (!el) return;
    if (el.dataset.open) {
      var dlg = document.getElementById(el.dataset.open);
      var form = dlg.querySelector("form");
      if (form) {
        form.reset();
        form.classList.remove("failed");
      }
      if (el.dataset.load) swap(el.dataset.load);
      dlg.showModal();
      return;
    }
    if (el.hasAttribute("data-close")) {
      el.closest("dialog").close();
      return;
    }
    if (el.dataset.confirm && !window.confirm(el.dataset.confirm)) return;
    el.disabled = true;
    postAndSwap(el.dataset.post).catch(function () {
      el.disabled = false;
      el.classList.add("failed");
    });
  });

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.dataset.swap) return;
    e.preventDefault();
    postAndSwap(form.action, new FormData(form)).then(function () {
      form.closest("dialog").close();
    }).catch(function () {
      form.classList.add("failed");
    });
  });
})();

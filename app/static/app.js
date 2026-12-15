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

  // POST and swap the returned fragment in place of the element with the same id.
  function postAndSwap(url, body) {
    return fetch(url, { method: "POST", body: body }).then(function (resp) {
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      return resp.text();
    }).then(function (html) {
      var tpl = document.createElement("template");
      tpl.innerHTML = html.trim();
      var fresh = tpl.content.firstElementChild;
      var old = fresh && document.getElementById(fresh.id);
      if (!old) return;
      var scroll = old.scrollTop; // keep the list where the finger was
      old.replaceWith(fresh);
      fresh.scrollTop = scroll;
    });
  }

  document.addEventListener("click", function (e) {
    var el = e.target.closest("[data-post], [data-open], [data-close]");
    if (!el) return;
    if (el.dataset.open) {
      var dlg = document.getElementById(el.dataset.open);
      var form = dlg.querySelector("form");
      form.reset();
      form.classList.remove("failed");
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

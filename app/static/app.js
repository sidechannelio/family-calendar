// Keep the clock current, the page fresh, and handle sheets and actions without a framework.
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
    var busy = document.querySelector("dialog[open]") ||
      (document.activeElement && document.activeElement.matches("input, select, textarea"));
    if (!busy && (dayFmt.format(now) !== loadedDay || Date.now() - loadedAt > RELOAD_MS)) {
      window.location.reload();
    }
  }

  tick();
  setInterval(tick, 15 * 1000);

  // Request a fragment and swap each top-level element in it for the element with the same id.
  function swap(url, init) {
    init = init || {};
    // Lets the server answer "parent PIN needed" with a reload instead of a redirect.
    init.headers = { "X-Requested-With": "fetch" };
    return fetch(url, init).then(function (resp) {
      // A change that affects the whole page (e.g. a calendar event saved, parent mode
      // unlocked or needed): redraw it.
      if (resp.headers.get("X-Location")) {
        window.location.href = resp.headers.get("X-Location");
        return "";
      }
      if (resp.headers.get("X-Reload")) {
        window.location.reload();
        return "";
      }
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      return resp.text();
    }).then(function (html) {
      var tpl = document.createElement("template");
      tpl.innerHTML = html.trim();
      Array.prototype.slice.call(tpl.content.children).forEach(function (fresh) {
        var old = fresh.id && document.getElementById(fresh.id);
        if (!old) return;
        // Keep every scrolled list where the finger left it.
        var oldScrollers = [old].concat(Array.prototype.slice.call(old.querySelectorAll(".hw-section, .completed, .hh-scroll, .chore-grid")));
        var tops = oldScrollers.map(function (el) { return el.scrollTop; });
        old.replaceWith(fresh);
        var freshScrollers = [fresh].concat(Array.prototype.slice.call(fresh.querySelectorAll(".hw-section, .completed, .hh-scroll, .chore-grid")));
        freshScrollers.forEach(function (el, i) { if (tops[i]) el.scrollTop = tops[i]; });
      });
    });
  }

  function postAndSwap(url, body) {
    return swap(url, { method: "POST", body: body });
  }

  // Parent PIN pad: digits append, the back key deletes, OK submits the form.
  document.addEventListener("click", function (e) {
    var key = e.target.closest("[data-pin-key]");
    if (!key) return;
    var input = key.closest("form").querySelector("input[name=pin]");
    if (key.dataset.pinKey === "back") input.value = input.value.slice(0, -1);
    else if (input.value.length < 8) input.value += key.dataset.pinKey;
  });

  document.addEventListener("click", function (e) {
    var el = e.target.closest("[data-post], [data-get], [data-open], [data-close]");
    if (!el) return;
    if (el.dataset.open) {
      var dlg = document.getElementById(el.dataset.open);
      var form = dlg.querySelector("form");
      if (form) {
        form.reset();
        form.classList.remove("failed");
      }
      if (el.dataset.load) {
        var body = dlg.querySelector("[data-body]");
        if (body) body.innerHTML = '<p class="hint">Loading…</p>';
        swap(el.dataset.load);
      }
      dlg.showModal();
      return;
    }
    if (el.dataset.get) {
      swap(el.dataset.get);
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

  // A select that loads a fragment for the chosen value (e.g. fill the meal from a recipe).
  document.addEventListener("change", function (e) {
    var el = e.target.closest("[data-load-value]");
    if (!el || !el.value) return;
    el.classList.remove("failed");
    swap(el.dataset.loadValue + encodeURIComponent(el.value)).catch(function () {
      el.classList.add("failed");
    });
  });

  document.addEventListener("submit", function (e) {
    var form = e.target;
    // The question is plain text in an attribute, never script, so any name is safe in it.
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      e.preventDefault();
      return;
    }
    if (!form.dataset.swap) return;
    e.preventDefault();
    var dlg = form.closest("dialog");
    var submit = form.querySelector("[type=submit]");
    var body = new FormData(form);
    // Quick-add forms empty right away and stay usable, so the next item can be typed
    // while this one is saved; on failure the text comes back if nothing else was typed.
    var quick = form.hasAttribute("data-quick-add");
    var field = quick && form.querySelector("input");
    var sent = field && field.value;
    if (quick) form.reset();
    else if (submit) submit.disabled = true;
    postAndSwap(form.action, body).then(function () {
      // If the form itself was swapped out, the server sent it back (e.g. with an error
      // message), so keep the sheet open; otherwise the action is done.
      if (document.body.contains(form) && dlg) dlg.close();
      if (submit) submit.disabled = false;
    }).catch(function () {
      form.classList.add("failed");
      if (field && !field.value) field.value = sent;
      if (submit) submit.disabled = false;
    });
  });
})();

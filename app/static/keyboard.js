// On-screen keyboard for the wall display (no physical keyboard, no OS keyboard). It opens
// when a text field gets focus and types into that field. Other screens (phones, laptops)
// keep their own keyboards: it only runs when <html> has the "wall" class (see screen.js).
(function () {
  "use strict";
  var root = document.documentElement;
  var TEXT_TYPES = ["text", "search", "url", "email", "password", "number", "tel"];

  var LETTERS = [
    ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "{back}"],
    ["a", "s", "d", "f", "g", "h", "j", "k", "l", "'", "{enter}"],
    ["{shift}", "z", "x", "c", "v", "b", "n", "m", ",", ".", "-"],
  ];
  var SYMBOLS = [
    ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "{back}"],
    ["@", "#", "$", "&", "*", "(", ")", "\"", "_", "{enter}"],
    ["%", "+", "=", "/", ";", ":", "!", "?", "~"],
  ];
  var DIGITS = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"], ["{back}", "0", "{enter}"]];
  var LABELS = { "{back}": "⌫", "{enter}": "Enter", "{shift}": "⇧", "{space}": " ",
                 "{symbols}": "?123", "{letters}": "ABC", "{hide}": "⌨ ▾" };

  var kb = document.createElement("div");
  kb.id = "osk";
  kb.setAttribute("role", "group");
  kb.setAttribute("aria-label", "On-screen keyboard");
  var target = null;
  var mode = "letters"; // letters | symbols | digits
  var shift = false;

  function eligible(el) {
    if (!el || el.readOnly || el.disabled) return false;
    if (el.tagName === "TEXTAREA") return true;
    if (el.tagName !== "INPUT") return false;
    if (el.classList.contains("pin-display")) return false; // has its own number pad
    return TEXT_TYPES.indexOf(el.type) !== -1;
  }

  function numeric(el) {
    return el.type === "number" || el.inputMode === "numeric" || el.dataset.oskMode === "numeric";
  }

  function rows() {
    if (mode === "digits") return DIGITS.concat([["{hide}"]]);
    var base = mode === "symbols" ? SYMBOLS : LETTERS;
    var extras = [];
    if (target && target.type === "url") extras = ["/", ".com"];
    else if (target && target.type === "email") extras = ["@", ".com"];
    return base.concat([[mode === "symbols" ? "{letters}" : "{symbols}"]
      .concat(extras, ["{space}", "{hide}"])]);
  }

  function render() {
    kb.className = "osk-" + mode + (shift ? " osk-shift" : "") + (target ? " open" : "");
    kb.innerHTML = "";
    rows().forEach(function (keys) {
      var row = document.createElement("div");
      row.className = "osk-row";
      keys.forEach(function (key) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "osk-key";
        b.dataset.key = key;
        if (key.charAt(0) === "{") {
          b.className += " osk-" + key.slice(1, -1);
          b.textContent = LABELS[key];
          if (key === "{back}") b.setAttribute("aria-label", "Delete");
          if (key === "{hide}") b.setAttribute("aria-label", "Hide keyboard");
          if (key === "{shift}") b.setAttribute("aria-pressed", shift ? "true" : "false");
        } else {
          b.textContent = shift ? key.toUpperCase() : key;
        }
        row.appendChild(b);
      });
      kb.appendChild(row);
    });
  }

  function changed() {
    target.dispatchEvent(new Event("input", { bubbles: true }));
  }

  // Number and email fields have no caret API: type at the end there.
  function caret() {
    try {
      if (typeof target.selectionStart === "number") return [target.selectionStart, target.selectionEnd];
    } catch (e) { /* not supported for this type */ }
    return null;
  }

  function insert(text) {
    var sel = caret();
    var full = target.maxLength > 0 && target.value.length >= target.maxLength;
    if (full && (!sel || sel[0] === sel[1])) return;
    if (sel) target.setRangeText(text, sel[0], sel[1], "end");
    else target.value += text;
    changed();
  }

  function backspace() {
    var sel = caret();
    if (!sel) {
      target.value = target.value.slice(0, -1);
    } else if (sel[0] !== sel[1]) {
      target.setRangeText("", sel[0], sel[1], "end");
    } else if (sel[0] > 0) {
      target.setRangeText("", sel[0] - 1, sel[0], "end");
    } else {
      return;
    }
    changed();
  }

  // Start a sentence-like field with a capital letter, as phone keyboards do.
  function autoShift() {
    shift = mode === "letters" && target.type === "text" && target.value === "";
  }

  function press(key) {
    if (!target) return;
    switch (key) {
      case "{back}": backspace(); break;
      case "{shift}": shift = !shift; render(); return;
      case "{symbols}": mode = "symbols"; shift = false; render(); return;
      case "{letters}": mode = "letters"; render(); return;
      case "{hide}": target.blur(); return;
      case "{space}": insert(" "); break;
      case "{enter}": {
        if (target.tagName === "TEXTAREA") { insert("\n"); return; }
        var form = target.form;
        // Quick add: submit and stay in the field for the next item.
        if (form && form.hasAttribute("data-quick-add")) { form.requestSubmit(); return; }
        var field = target;
        field.blur();
        if (form) form.requestSubmit();
        return;
      }
      default:
        insert(shift ? key.toUpperCase() : key);
        if (shift) { shift = false; render(); }
        return;
    }
  }

  // pointerdown + preventDefault keeps focus (and the caret) in the field.
  var repeat = null;
  function stopRepeat() { clearTimeout(repeat); clearInterval(repeat); repeat = null; }
  kb.addEventListener("pointerdown", function (e) {
    var b = e.target.closest(".osk-key");
    e.preventDefault();
    if (!b) return;
    press(b.dataset.key);
    if (b.dataset.key === "{back}") {
      repeat = setTimeout(function () { repeat = setInterval(function () { press("{back}"); }, 80); }, 450);
    }
  });
  ["pointerup", "pointercancel", "pointerleave"].forEach(function (t) { kb.addEventListener(t, stopRepeat); });
  // The mouse/tap events that follow would still move focus out of the field.
  kb.addEventListener("mousedown", function (e) { e.preventDefault(); });
  kb.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); });

  function show(el) {
    target = el;
    mode = numeric(el) ? "digits" : "letters";
    autoShift();
    render();
    // An open sheet makes the rest of the page untouchable, so the keyboard lives inside it.
    var host = el.closest("dialog") || document.body;
    if (kb.parentNode !== host) host.appendChild(kb);
    kb.classList.add("open");
    root.classList.add("kb-open");
    setTimeout(function () { el.scrollIntoView({ block: "center" }); }, 0);
  }

  function hide() {
    stopRepeat();
    target = null;
    kb.classList.remove("open");
    root.classList.remove("kb-open");
  }

  function attach(el) {
    if (!root.classList.contains("wall") || !eligible(el) || el === target) return;
    // No OS keyboard on top of ours.
    if (!el.hasAttribute("data-osk-inputmode")) {
      el.setAttribute("data-osk-inputmode", el.getAttribute("inputmode") || "");
      if (el.inputMode === "numeric") el.dataset.oskMode = "numeric";
      el.setAttribute("inputmode", "none");
    }
    show(el);
  }

  document.addEventListener("focusin", function (e) { attach(e.target); });
  // A tap on a field that already has focus (no focusin) still brings the keyboard back.
  document.addEventListener("click", function (e) { attach(e.target); });

  document.addEventListener("focusout", function () {
    setTimeout(function () {
      if (!eligible(document.activeElement) || !root.classList.contains("wall")) hide();
    }, 0);
  });

  // Fields swapped out by app.js (e.g. a form re-rendered with an error).
  setInterval(function () { if (target && !document.body.contains(target)) hide(); }, 1000);
})();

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
  // Held keys offer these. The key's own character is typed right away; picking one of
  // these replaces it.
  var ACCENTS = {
    a: "àáâäãåæ", c: "çćč", e: "èéêëē", i: "ìíîï", n: "ñń", o: "òóôöõøœ", s: "ßśš", u: "ùúûü",
    y: "ýÿ", z: "žźż", "?": "¿", "!": "¡", "$": "€£¥¢", "-": "–—", "'": "’‘", "\"": "“”",
  };
  // One screenful each (10 + 10 + 11, beside Delete and Enter). Nothing newer than 2018, so
  // the Pi's font has them all.
  var EMOJI = [
    ["Smileys", "😀 😂 😊 😍 🥰 😘 😎 🤩 🥳 😇 🙂 😉 😋 😜 🤔 😴 😢 😭 😡 😱 🤒 🤗 🙄 😬 🤯 🥺 🤠 👻 💩 🤖 👽"],
    ["Hearts and hands", "❤️ 🧡 💛 💚 💙 💜 💕 💯 ⭐ ✨ 👍 👎 👏 🙌 🙏 👋 ✌️ 🤞 💪 👀 🔥 🎉 ✅ ❌ ❗ ❓ ⏰ 💤 💡 📌 🚫"],
    ["Food", "🍎 🍌 🍓 🍇 🍉 🥑 🥕 🌽 🥦 🥔 🍞 🧀 🥚 🥓 🍗 🍔 🍟 🍕 🌮 🌯 🍝 🍜 🍣 🥗 🍿 🍪 🎂 🍦 🍩 ☕ 🥛"],
    ["Activities", "⚽ 🏀 🏈 ⚾ 🎾 🏐 🏊 🚴 🏃 ⛳ 🎮 🎲 🎨 🎵 🎸 🎹 🎤 🎬 📚 🎁 🎈 🎃 🎄 🏆 🎟️ 💃 🧩 🏕️ 🎣 ⛸️ 🎳"],
    ["Home and places", "🏠 🏫 🏥 🏖️ ⛪ 🚗 🚌 ✈️ 🚲 🚂 🛒 🧹 🧺 🧼 🗑️ 🛏️ 🛁 🔧 🔑 💻 📱 📷 📅 ✏️ 🎒 📝 📦 💵 💊 🦷 ✂️"],
    ["Animals and weather", "🐶 🐱 🐭 🐰 🐻 🐼 🐷 🐮 🐔 🐴 🦄 🐢 🐟 🐬 🦋 🐝 🐞 🌸 🌻 🌳 🍁 ☀️ 🌤️ ☁️ 🌧️ ⛈️ ❄️ ⛄ 🌈 🌙 🌊"],
  ].map(function (c) { return { name: c[0], keys: c[1].split(" ") }; });
  var LABELS = { "{back}": "⌫", "{enter}": "Enter", "{shift}": "⇧", "{space}": " ",
                 "{symbols}": "?123", "{letters}": "ABC", "{hide}": "⌨ ▾",
                 "{emoji}": "😊" };
  var NAMES = { "{back}": "Delete", "{hide}": "Hide keyboard", "{shift}": "Shift", "{space}": "Space",
                "{emoji}": "Emoji", "{letters}": "Letters", "{symbols}": "Numbers and symbols" };

  var kb = document.createElement("div");
  kb.id = "osk";
  kb.setAttribute("role", "group");
  kb.setAttribute("aria-label", "On-screen keyboard");
  var target = null;
  var mode = "letters"; // letters | symbols | digits | emoji
  var shift = false;
  var category = 0;     // the emoji page showing
  var popup = null;     // the open accent bar
  var popupBase = "";   // the character it replaces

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
    if (mode === "emoji") {
      var e = EMOJI[category].keys;
      return [e.slice(0, 10).concat("{back}"), e.slice(10, 20).concat("{enter}"), e.slice(20),
              ["{letters}"].concat(EMOJI.map(function (_, i) { return "{cat" + i + "}"; }),
                                   ["{space}", "{hide}"])];
    }
    var base = mode === "symbols" ? SYMBOLS : LETTERS;
    var extras = [];
    if (target && target.type === "url") extras = ["/", ".com"];
    else if (target && target.type === "email") extras = ["@", ".com"];
    return base.concat([[mode === "symbols" ? "{letters}" : "{symbols}"]
      .concat(words() ? ["{emoji}"] : [], extras, ["{space}", "{hide}"])]);
  }

  // Fields for ordinary words, where accents and emoji make sense (not links or passwords).
  function words() {
    return !!target && (target.tagName === "TEXTAREA" || target.type === "text" || target.type === "search");
  }

  function upper(ch) { return ch === "ß" ? "ẞ" : ch.toUpperCase(); }

  function render() {
    popup = null; // it's inside, so it goes too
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
        var cat = /^\{cat(\d)\}$/.exec(key);
        if (cat) {
          var c = EMOJI[+cat[1]];
          b.className += " osk-cat";
          b.textContent = c.keys[0];
          b.setAttribute("aria-label", c.name);
          b.setAttribute("aria-pressed", +cat[1] === category ? "true" : "false");
        } else if (key.charAt(0) === "{") {
          b.className += " osk-" + key.slice(1, -1);
          b.textContent = LABELS[key];
          if (NAMES[key]) b.setAttribute("aria-label", NAMES[key]);
          if (key === "{shift}") b.setAttribute("aria-pressed", shift ? "true" : "false");
        } else {
          if (mode === "emoji") b.className += " osk-glyph";
          b.textContent = shift ? upper(key) : key;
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

  // Types over the selection, if any. False when the field has no room.
  function insert(text) {
    var sel = caret();
    var after = target.value.length + text.length - (sel ? sel[1] - sel[0] : 0);
    if (target.maxLength > 0 && after > target.maxLength) return false;
    if (sel) target.setRangeText(text, sel[0], sel[1], "end");
    else target.value += text;
    changed();
    return true;
  }

  // The last thing in `text` that reads as one character: an emoji can be several code units.
  function lastChar(text) {
    if (window.Intl && Intl.Segmenter) {
      // Enough of the end for any emoji, without going through a long note on every press.
      var parts = Array.from(new Intl.Segmenter().segment(text.slice(-64)));
      return parts.length ? parts[parts.length - 1].segment : "";
    }
    return Array.from(text).pop() || "";
  }

  function backspace() {
    var sel = caret();
    if (!sel) {
      target.value = target.value.slice(0, target.value.length - lastChar(target.value).length);
    } else if (sel[0] !== sel[1]) {
      target.setRangeText("", sel[0], sel[1], "end");
    } else if (sel[0] > 0) {
      target.setRangeText("", sel[0] - lastChar(target.value.slice(0, sel[0])).length, sel[0], "end");
    } else {
      return;
    }
    changed();
  }

  // Start a sentence-like field with a capital letter, as phone keyboards do.
  function autoShift() {
    shift = mode === "letters" && target.type === "text" && target.value === "";
  }

  // Returns the character typed, if the key was one and there was room for it.
  function press(key) {
    if (!target) return;
    var cat = /^\{cat(\d)\}$/.exec(key);
    if (cat) { category = +cat[1]; render(); return; }
    switch (key) {
      case "{back}": backspace(); break;
      case "{shift}": shift = !shift; render(); return;
      case "{symbols}": mode = "symbols"; shift = false; render(); return;
      case "{letters}": mode = "letters"; render(); return;
      case "{emoji}": mode = "emoji"; shift = false; render(); return;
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
      default: {
        var text = shift ? upper(key) : key;
        var typed = insert(text);
        if (shift) { shift = false; render(); }
        return typed ? text : undefined;
      }
    }
  }

  // ---------- accents ----------

  function closeAccents() {
    if (popup) popup.remove();
    popup = null;
  }

  // `at` is where the held key was: typing a capital redraws the keys.
  function openAccents(typed, list, at) {
    closeAccents();
    popupBase = typed;
    popup = document.createElement("div");
    popup.className = "osk-accents";
    popup.setAttribute("role", "group");
    popup.setAttribute("aria-label", "Accents for " + typed);
    Array.from(list).forEach(function (ch) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "osk-key osk-accent";
      b.textContent = b.dataset.accent = ch;
      popup.appendChild(b);
    });
    kb.appendChild(popup);
    var box = kb.getBoundingClientRect();
    var left = at.left + at.width / 2 - box.left - popup.offsetWidth / 2;
    popup.style.left = Math.max(8, Math.min(left, box.width - popup.offsetWidth - 8)) + "px";
    popup.style.bottom = (box.bottom - at.top + 6) + "px";
  }

  function pickAccent(ch) {
    closeAccents();
    if (!target) return;
    var sel = caret();
    var end = sel ? sel[0] : 0;
    // Take the plain letter's place, unless the caret has moved away from it.
    if (sel && sel[0] === sel[1] && target.value.slice(0, end).endsWith(popupBase)) {
      target.setRangeText(ch, end - popupBase.length, end, "end");
      changed();
    } else {
      insert(ch);
    }
  }

  function accentAt(e) {
    var el = popup && document.elementFromPoint(e.clientX, e.clientY);
    return el && el.closest(".osk-accent");
  }

  // pointerdown + preventDefault keeps focus (and the caret) in the field.
  var repeat = null;
  var hold = null;
  function stopRepeat() {
    clearTimeout(repeat);
    clearInterval(repeat);
    clearTimeout(hold);
    repeat = hold = null;
  }
  kb.addEventListener("pointerdown", function (e) {
    var b = e.target.closest(".osk-key");
    e.preventDefault();
    stopRepeat();
    if (b && b.dataset.accent) { pickAccent(b.dataset.accent); return; }
    closeAccents();
    if (!b) return;
    // Typing can redraw the keys; follow the finger anyway.
    try { kb.setPointerCapture(e.pointerId); } catch (err) { /* already lifted */ }
    var key = b.dataset.key;
    var at = b.getBoundingClientRect();
    var typed = press(key);
    if (typed && ACCENTS[key] && words()) {
      var list = typed === key ? ACCENTS[key] : Array.from(ACCENTS[key]).map(upper).join("");
      hold = setTimeout(function () { if (target) openAccents(typed, list, at); }, 450);
    }
    if (key === "{back}") {
      repeat = setTimeout(function () { repeat = setInterval(function () { press("{back}"); }, 80); }, 450);
    }
  });
  // Slide from the held key to an accent and let go, or let go first and then tap one.
  kb.addEventListener("pointermove", function (e) {
    if (!popup) return;
    var over = accentAt(e);
    popup.querySelectorAll(".osk-accent").forEach(function (b) { b.classList.toggle("on", b === over); });
  });
  kb.addEventListener("pointerup", function (e) {
    var over = accentAt(e);
    if (over) pickAccent(over.dataset.accent);
  });
  ["pointerup", "pointercancel", "pointerleave"].forEach(function (t) { kb.addEventListener(t, stopRepeat); });
  // Holding a key isn't a right-click.
  kb.addEventListener("contextmenu", function (e) { e.preventDefault(); });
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
    closeAccents();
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

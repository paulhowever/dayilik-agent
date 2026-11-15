(function () {
  "use strict";
  var tg = window.Telegram && window.Telegram.WebApp;
  var initData = (tg && tg.initData) || new URLSearchParams(location.hash.slice(1)).get("tgWebAppData") || "";
  var app = document.getElementById("app");
  var toast = document.getElementById("toast");
  var state = { me: null, fields: [], values: {}, access: null };
  var toastTimer = null;

  var TIME = {
    morning_time: ["Утро", "утренний план в «бот»"],
    deadlines_time: ["Сроки", "напоминания о сроках, сразу после утра"],
    evening_time: ["Вечер", "вечерняя проверка плана"],
    weekly_time: ["Неделя", "итог недели"],
    monthly_time: ["Месяц", "итог месяца 1-го числа"],
    quiet_hours: ["Тихие часы", "в них бот молчит, сообщения придут после"],
    push_limit: ["Пингов в день", ""]
  };
  var SUMMARIES = ["morning_time", "deadlines_time", "evening_time", "weekly_time", "monthly_time"];
  var SILENCE = ["quiet_hours", "push_limit"];
  var DAYS = [["mon", "пн"], ["tue", "вт"], ["wed", "ср"], ["thu", "чт"], ["fri", "пт"], ["sat", "сб"], ["sun", "вс"]];
  var OFFSETS = [14, 7, 3, 1, 0];
  var SOON = [
    ["📚", "…", false],
    ["🏋️", "…", false],
    ["🧠", "…", false],
    ["👥", "…", true]
  ];

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function add(parent) {
    for (var i = 1; i < arguments.length; i++) if (arguments[i]) parent.appendChild(arguments[i]);
    return parent;
  }

  function api(path, body) {
    var opts = { headers: { Authorization: "tma " + initData } };
    if (body !== undefined) {
      opts.method = "POST";
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (r.status === 401) fatal(data.error || "Открой заново из меню бота");
        return { ok: r.ok, status: r.status, data: data };
      });
    });
  }

  function fatal(text) {
    app.replaceChildren(el("p", "note", text));
    toast.hidden = true;
    if (tg) tg.BackButton.hide();
    throw new Error("stop");
  }

  function row(title, sub, right, cls) {
    var label = add(el("div", "label"), el("div", "title", title), sub ? el("div", "sub", sub) : null);
    return add(el("div", "row" + (cls ? " " + cls : "")), label, right);
  }

  function hours(v) { return String(v || "").replace("-", "–"); }

  function shown(key, v) {
    if (Array.isArray(v)) return v.map(function (d) { return d === 0 ? "в день" : d; }).join(", ");
    if (key === "quiet_hours") return hours(v).replace("–", " – ");
    return String(v);
  }


  function main() {
    if (tg) tg.BackButton.hide();
    var me = state.me, v = state.values;
    var page = [el("p", "note", "…")];
    if (me.intro) page.push(intro());
    var time = row("⏰ Время", null, add(el("div", "value"), el("span", null,
      "утро " + v.morning_time + " · …" + hours(v.quiet_hours)), el("span", "arrow", " ›")), "go");
    time.addEventListener("click", timeScreen);
    var a = state.access;
    var access = row("🔑 …", null, add(el("div", "value"), el("span", null, a.kind === "owner" ?
      "сегодня " + a.calls_today + " из " + a.calls_limit + " вызовов" : "…" + a.today_pct + "%"),
      el("span", "arrow", " ›")), "go");
    access.addEventListener("click", accessScreen);
    page.push(el("div", "head", "Основное"), add(el("div", "section"), time, access));
    if (me.owner) {
      page.push(el("div", "head", "…"),
        add(el("div", "section"), row("⚙️ Все настройки", null, el("div", "value", state.fields.length +
          " " + plural(state.fields.length) + ", …"), "soon")));
    }
    var soon = el("div", "section");
    SOON.forEach(function (s) {
      var parts = s[1].split(" — ");
      if (!s[2] || me.owner) add(soon, row(s[0] + " " + parts[0] + " —", parts[1], el("span", "badge", "…"), "soon"));
    });
    page.push(el("div", "head", "…"), soon,
      el("p", "under", "…"));
    app.replaceChildren.apply(app, page);
  }

  function plural(n) {
    var d = n % 10, h = n % 100;
    if (d === 1 && h !== 11) return "настройка";
    if (d >= 2 && d <= 4 && (h < 12 || h > 14)) return "…";
    return "…";
  }

  function intro() {
    var ok = el("button", null, "Понятно");
    var card = add(el("div", "card"), el("div", "title", "Как это работает"),
      el("p", null, "📝 Пиши в «бот» как другу — бот кладёт новое в план и показывает квитанцию"),
      el("p", null, "⏰ Здесь — когда бот пишет утром и когда молчит"),
      el("p", null, "↩️ Что-то не то — «Отменить» под сохранением или /undo в чате"), ok);
    ok.addEventListener("click", function () {
      api("/api/intro", {}).then(function (res) {
        if (res.ok) { state.me.intro = false; card.remove(); }
      });
    });
    return card;
  }


  function amount(n) {  // 182000 → «182 тыс.», 2100000 → «2,1 млн»
    if (n >= 1000000) return (n / 1000000).toFixed(1).replace(".", ",").replace(",0", "") + " млн";
    return n >= 1000 ? Math.round(n / 1000) + " тыс." : String(n);
  }

  function meter(title, value, pct) {  // a row with its bar under it; the width is set by CSSOM (the CSP allows it)
    var fill = el("i");
    fill.style.width = Math.max(0, Math.min(100, pct)) + "%";
    var r = row(title, null, el("div", "value", value), "meter");
    return add(r, add(el("div", "bar"), fill));
  }

  function accessScreen() {
    if (tg) tg.BackButton.show();
    var a = state.access, page = [el("h1", null, "…")];
    if (a.kind === "owner") {
      var sec = function (head, rows) { page.push(el("div", "head", head), add.apply(null, [el("div", "section")].concat(rows))); };
      page.push(add(el("div", "card"), el("div", "title", "👑 …")));
      sec("Модель", [row("Основная", null, el("div", "value", a.model || "нет")),
        row("…", null, el("div", "value", a.fallbacks.length ? a.fallbacks.join(", ") : "нет"))]);
      sec("Сегодня", [meter("…", a.calls_today + " из " + a.calls_limit, 100 * a.calls_today / a.calls_limit),
        row("Токены", null, el("div", "value", amount(a.tokens_today)))]);
      sec("…", [row("Токены", null, el("div", "value", amount(a.tokens_month)))]);
      var ofLimit = a.guests_tokens_limit >= 1000 && a.guests_tokens_limit < 1000000 && a.guests_tokens_today < 1000000 ?
        Math.round(a.guests_tokens_today / 1000) + " из " + amount(a.guests_tokens_limit) :
        amount(a.guests_tokens_today) + " из " + amount(a.guests_tokens_limit);
      sec("…", [row("Мест занято", null, el("div", "value", a.places_used + " из " + a.places)),
        meter("…", ofLimit, 100 * a.guests_tokens_today / a.guests_tokens_limit)]);
      page.push(el("p", "under", "…"));
    } else {
      page.push(add(el("div", "card"), el("div", "title", "🎟 …")),
        el("div", "head", "Модель"), add(el("div", "section"), row(a.model || "нет", null, null)),
        el("div", "head", "…"), add(el("div", "section"), meter("Сегодня", a.today_pct + "%", a.today_pct),
          meter("…", a.month_pct + "%", a.month_pct)),
        el("p", "under", "Кончился лимит — бот работает без модели: план, напоминания, утро и команды остаются, " +
          "новость сохраняется пунктом как есть."));
    }
    app.replaceChildren.apply(app, page);
    window.scrollTo(0, 0);
  }

  // --- «Время» ----------------------------------------------------------------------------------------------------

  function timeScreen() {
    if (tg) tg.BackButton.show();
    var mine = {};
    state.fields.forEach(function (f) { if (f.screen === "time") mine[f.key] = f; });
    var page = [el("h1", null, "Время"),
      add(el("div", "section"), row("Часовой пояс", null, el("div", "value", "Москва, UTC+3"))),
      el("p", "under", "пока у всех по Москве")];
    [["Сводки", SUMMARIES], ["Тишина", SILENCE]].forEach(function (part) {
      var keys = part[1].filter(function (k) { return mine[k]; });
      if (!keys.length) return;
      var section = el("div", "section");
      keys.forEach(function (k) { add(section, field(mine[k])); });
      page.push(el("div", "head", part[0]), section);
    });
    if (mine.deadline_offsets) page.push(el("div", "head", "СРОКИ: НАПОМИНАТЬ ЗА"), offsets());
    Object.keys(mine).forEach(function (k) {  // a time key the copy does not name yet: its registry title
      if (!TIME[k] && k !== "deadline_offsets") page.push(add(el("div", "section"), field(mine[k])));
    });
    app.replaceChildren.apply(app, page);
    window.scrollTo(0, 0);
  }

  function field(f) {
    var words = TIME[f.key] || [f.title, ""];
    var value = state.values[f.key];
    var err = el("div", "err");
    var control = controlOf(f, value, function (v, input) { save(f.key, v, input, err); });
    var r = row(words[0], words[1], control);
    r.querySelector(".label").appendChild(err);
    return r;
  }

  function input(type, value, onChange) {
    var i = el("input");
    i.type = type;
    i.value = value;
    i.addEventListener("change", function () { onChange(i.value, i); });
    return i;
  }

  function controlOf(f, value, save) {
    var m;
    if (f.kind === "time") return input("time", value, save);
    if (f.kind === "hours" && (m = /^(\d{1,2}:\d{2})-(\d{1,2}:\d{2})$/.exec(value || ""))) {
      var a = input("time", m[1], both), b = input("time", m[2], both);
      function both(_, from) { save(a.value + "-" + b.value, from); }
      return add(el("div"), a, el("span", "dash", "–"), b);
    }
    if (f.kind === "schedule" && (m = /^([a-z]{3}) (\d{1,2}:\d{2})$/.exec(value || ""))) {
      var day = el("select");
      DAYS.forEach(function (d) { var o = el("option", null, d[1]); o.value = d[0]; add(day, o); });
      day.value = m[1];
      var at = input("time", m[2], whole);
      day.addEventListener("change", function () { whole(null, day); });
      function whole(_, from) { save(day.value + " " + at.value, from); }
      return add(el("div"), day, el("span", null, " "), at);
    }
    if (f.kind === "int") {
      var n = el("span", null, value);
      var step = function (d) { return function () { save(Number(value) + d, null); }; };
      var minus = el("button", null, "−"), plus = el("button", null, "+");
      minus.addEventListener("click", step(-1));
      plus.addEventListener("click", step(1));
      return add(el("div", "stepper"), minus, n, plus);
    }
    return input("text", Array.isArray(value) ? value.join(", ") : value, save);
  }

  function offsets() {
    var on = state.values.deadline_offsets || [];
    var all = OFFSETS.concat(on.filter(function (d) { return OFFSETS.indexOf(d) < 0; }));
    all.sort(function (a, b) { return b - a; });
    var box = el("div", "chips");
    all.forEach(function (d) {
      var chip = el("button", "chip" + (on.indexOf(d) >= 0 ? " on" : ""), d === 0 ? "в день" : d);
      chip.addEventListener("click", function () {
        var next = on.indexOf(d) >= 0 ? on.filter(function (x) { return x !== d; }) : on.concat([d]);
        next.sort(function (a, b) { return b - a; });
        save("deadline_offsets", next.length ? next : "off", null, null);
      });
      add(box, chip);
    });
    return add(el("div", "section"), box);
  }

  // --- saving, the toast and «Отменить» ---------------------------------------------------------------------------

  function save(key, value, inputEl, err) {
    api("/api/settings", { key: key, value: value }).then(function (res) {
      if (!res.ok) {
        if (err) err.textContent = res.data.error || "…";
        if (inputEl) inputEl.classList.add("bad");
        if (!err) say(res.data.error || "…");
        return;
      }
      state.values[key] = res.data.value;
      timeScreen();
      var words = TIME[key] || [key];
      say(words[0] + " → " + shown(key, res.data.value) + ", сохранено", undo, res.data.notes);
    }).catch(function () {});
  }

  function undo() {
    api("/api/undo", {}).then(function (res) {
      if (!res.ok) return;
      return reload().then(function () {
        timeScreen();
        var stale = res.data.stale || [];
        say(stale.length ? "Не откатил: ключ уже поменяли" : "Отменено");
      });
    }).catch(function () {});
  }

  function say(text, onUndo, notes) {
    var parts = [el("span", null, [text].concat(notes || []).join(" · "))];
    if (onUndo) {
      var b = el("button", null, "Отменить");
      b.addEventListener("click", function () { toast.hidden = true; onUndo(); });
      parts.push(b);
    }
    toast.replaceChildren.apply(toast, parts);
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.hidden = true; }, 6000);
  }

  function reload() {
    return Promise.all([api("/api/schema"), api("/api/settings"), api("/api/access")]).then(function (r) {
      state.fields = r[0].data.fields || [];
      state.values = r[1].data.values || {};
      state.access = r[2].data;
    });
  }

  if (tg) {
    tg.ready();
    tg.expand();
    tg.BackButton.onClick(main);
  }
  api("/api/me").then(function (res) {
    if (!res.ok) fatal(res.data.error || "нет доступа");
    state.me = res.data;
    return reload();
  }).then(main).catch(function (e) {
    if (e && e.message !== "stop") app.replaceChildren(el("p", "note", "сервер не ответил"));
  });
})();

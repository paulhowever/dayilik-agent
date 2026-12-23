// The Mini App: the main screen, «Время», «Память»,
// «Рутины», «Учёба», «Рынки», «Спорт», «Админка».
// Server data only through textContent; each field saves itself on change, the server decides.
(function () {
  "use strict";
  var tg = window.Telegram && window.Telegram.WebApp;
  var initData = (tg && tg.initData) || new URLSearchParams(location.hash.slice(1)).get("tgWebAppData") || "";
  var app = document.getElementById("app");
  var toast = document.getElementById("toast");
  var state = { me: null, fields: [], values: {}, access: null, screen: "main", query: "", notes: {}, focus: null, point: null };
  var toastTimer = null;

  var TIME = {  // «Время»: the row and the line under it
    morning_time: ["Утро", "утренний план в «бот»", "утренний план"],  // [2]: a guest has no «бот» topic
    call_name: ["Как звать", "имя в первой строке утра; пусто — без имени"],  // a guest's
    deadlines_time: ["Сроки", "напоминания о сроках, сразу после утра"],
    evening_time: ["Вечер", "вечерняя проверка плана"],
    weekly_time: ["Неделя", "итог недели"],
    monthly_time: ["Месяц", "итог месяца 1-го числа"],
    quiet_hours: ["Тихие часы", "в них бот молчит, сообщения придут после"],
    push_limit: ["Пингов в день", ""],
    important_offsets: ["Напоминать за", "дни до срока важного дела"],
    important_kinds: ["Важные сами", "без слова «важно»: экзамен, зачёт, защита, кр, собес"],
    bot_pins: ["Закреплять план", "бот закрепит сообщение плана сам; выкл — открепит, в личке уберёт"],
    plan_pin_days: ["Дней в окне", "сегодня и дальше, в сообщении плана в личке"],
    phrase_on: ["Фраза дня", "последним блоком утра, под дела дня"],
    phrase_themes: ["Темы", "через запятую; пусто — все"],
    tone_swear: ["Можно мат", "только при «свой» и «дерзкий»"]
  };
  // the bot's tone: its three levels and one sample answer to «что завтра?» in each — drawn
  // here, no model call, so the preview is instant and free; the facts are the same in all three
  var TONES = ["спокойный", "свой", "дерзкий"];
  var TONE_SAMPLE = {
    "спокойный": "Завтра два дела: лаба по стате до 23:59 и созвон в 15:00.",
    "свой": "Завтра два дела: лаба по стате до 23:59 и созвон в 15:00. Норм, успеешь.",
    "дерзкий": "Завтра два дела: лаба по стате до 23:59 и созвон в 15:00. Лабу ты уже раз переносил, не тяни."
  };
  var PLAN = ["bot_pins", "plan_pin_days"];  // the plan message: a guest's; the owner's in «Все»
  var PHRASE = ["phrase_on", "phrase_themes"];
  var LEVEL = ["important_offsets", "important_kinds"];
  var SUMMARIES = ["morning_time", "call_name", "deadlines_time", "evening_time", "weekly_time", "monthly_time"];
  var SILENCE = ["quiet_hours", "push_limit"];
  var DAYS = [["mon", "пн"], ["tue", "вт"], ["wed", "ср"], ["thu", "чт"], ["fri", "пт"], ["sat", "сб"], ["sun", "вс"]];
  var DAY_OF = {};
  DAYS.forEach(function (d) { DAY_OF[d[0]] = d[1]; });
  var OFFSETS = [14, 7, 3, 1, 0];
  var STUDY = {  // «Учёба»: the row and the line under it; the sections are its keys in this order
    myitmo_hide: ["Скрыть пары my.itmo", "все слова в названии, день недели"],
    class_links: ["Ссылки на пары", "пара (вид) → ссылка"],
    study_hide: ["Скрыть по слову", "как /hide"]
  };
  var FROM_FILE = "Не хочешь вбивать руками — кинь боту фото или PDF расписания, ссылок на пары или страницы курса: " +
    "разложу сам и спрошу «Да»";
  // a guest: the subjects he does not take, no links
  var NO_PAIRS = "Пар пока нет. Кинь боту фото или PDF расписания — поставлю сам и спрошу „Да“.";
  var STUDY_ROW = { group: "пары группы", own: "свои пары", empty: "пар пока нет" };  // a guest's row, by /api/access
  var FROM_FILE_GUEST = "Не хочешь вбивать руками — кинь боту фото или PDF расписания: разложу сам и спрошу «Да»";
  var FILE = "/api/study/file", MB = 1048576, PDF = "application/pdf", FILE_TYPES = ["image/jpeg", "image/png", PDF];
  var FILE_SAYS = {  // «Учёба — файл»: the line of a failure and its action — 1 «Выбрать другой», 2 «Повторить»
    type: ["Формат не читаю: нужно фото, PNG, JPEG или PDF", 1],
    too_big: ["Картинка больше 5 МБ: сделай скрин или сохрани в PDF", 1],
    pdf_big: ["Файл больше 10 МБ: сохрани нужные страницы отдельно", 1],
    pdf_guest: ["PDF больше 5 МБ: сохрани нужные страницы отдельно", 1],
    files: ["На сегодня файлов хватит, завтра прочитаю", 0],
    unreadable: ["Не прочитал файл", 1],
    failed: ["Модель сейчас недоступна, попробуй позже", 2],
    budget: ["На сегодня лимит чтения кончился, завтра прочитаю", 0],
    busy: ["Сейчас читаю много файлов, попробуй через пару минут", 2],
    often: ["Слишком часто, подожди немного", 2],
    empty: ["В файле не нашёл ни пар, ни ссылок", 1],
    gone: ["Не дождался ответа, загрузи ещё раз", 1],
    lost: ["Не загрузилось", 2]
  };
  // the server's answer about his file (null: this instance reads none, a 404), the file this tab holds to send
  // again, the word of a refusal the server does not keep, the request on its way, the next question's timer
  // the found rows taken out by ✕, by their numbers
  var file = { got: null, sent: null, error: "", sending: false, guest: false, timer: null, dropped: [] };
  var STUDY_SECTIONS = [["my.itmo", ["myitmo_hide"]], ["Ссылки", ["class_links"]], ["Своё", ["study_hide", "lab_day"]]];
  var SPORT = {  // «Спорт» and «Рынки»: the row and the line under it; [2] is the toast's word when it differs
    gym_days: ["Дни", "по каким дням тренировки", "Зал"],
    training_time: ["Время тренировки", "для тренировок без времени"],
    gym_goal_date: ["К дате", "цель, дата"],
    sport: ["Матчи в сводке", "футбол в утре и сводках"],
    sport_ucl: ["Лига чемпионов", "её матчи тоже"],
    sport_teams: ["Команды", "Арсенал или Имя: id"],
    sport_days: ["Горизонт, дней", "на сколько дней вперёд"],
    sport_time: ["Время сводки матчей", "когда бот пишет про матчи"],
    markets_on: ["Рынки", "котировки, утро и алерт"],  // a guest's switch: his lists and thresholds show once it is on
    market_morning: ["Рынки в утре", "курсы строкой в утреннем плане"],
    market_crypto: ["Крипта", "что показывать"],
    market_currencies: ["Валюты", "что показывать"],
    market_shares: ["Акции", "тикеры"],
    market_alert_pct: ["Порог, %", "пинг, если акция сдвинулась на столько"],
    market_alert_crypto_pct: ["Порог крипты, %", "то же для крипты"],
    dividends: ["Дивиденды", "ближайшие по твоим акциям"]
  };
  var SPORT_SECTIONS = [["Зал", ["gym_days", "training_time", "gym_goal_date"]],
    ["Футбол", ["sport", "sport_ucl", "sport_teams", "sport_days", "sport_time"]]];
  var MARKET_SECTIONS = [["", ["markets_on", "market_morning", "market_crypto", "market_currencies", "market_shares",
    "market_alert_pct", "market_alert_crypto_pct", "dividends"]]];
  var FOOTBALL = ["sport_ucl", "sport_teams", "sport_days", "sport_time"];  // grey while «Матчи в сводке» is off
  var PEOPLE = { in: "в планере", agreeing: "ещё не согласился", pending: "ждёт решения" };  // as /users says them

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

  function api(path, body, type) {  // type: the body is a file sent as it is, under its own type
    var opts = { headers: { Authorization: "tma " + initData } };
    if (body !== undefined) {
      opts.method = "POST";
      opts.headers["Content-Type"] = type || "application/json";
      opts.body = type ? body : JSON.stringify(body);
    }
    return fetch(path, opts).catch(function () { throw new Error("net"); }).then(function (r) {  // no answer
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

  function hours(v) { return String(v || "").replace("-", "–"); }  // «23:30–08:00», no spaces at the dash

  function grouped(n) { return String(n).replace(/\B(?=(\d{3})+$)/g, "\u00a0"); }  // «40 000»

  function pct(n) { return n + "\u00a0%"; }  // «67 %», a no-break space, the same everywhere

  // A row of the main screen: its emoji is a column of 28 px, the word starts on one line with the others;
  // the value and «›» end on the right edge, the whole row opens the screen
  function goRow(words, value, open) {
    var cut = words.indexOf(" ");
    var r = row(words.slice(cut + 1), null, add(el("div", "value more"), el("span", null, value), el("span", "arrow", " ›")), "go");
    r.insertBefore(el("div", "icon", words.slice(0, cut)), r.firstChild);
    r.addEventListener("click", open);
    return r;
  }

  function shown(key, v) {
    if (typeof v === "boolean") return v ? "вкл" : "выкл";
    if (v !== null && typeof v === "object" && !(Array.isArray(v) && typeof v[0] !== "object")) return "обновлено";
    var day = {};
    DAYS.forEach(function (d) { day[d[0]] = d[1]; });
    if (Array.isArray(v)) return v.map(function (d) { return d === 0 ? "в день" : day[d] || d; }).join(", ") || "нет";
    if (key === "quiet_hours") return hours(v);
    if (typeof v === "number") return grouped(v);
    if (v === null || v === "") return key === "call_name" ? "без имени" : "не задан";
    return day[v] || String(v);
  }

  // --- a screen's states: the title at once over three still grey rows, the answer takes their
  // place; a lost answer is «Не загрузилось» there with «Повторить», and «Назад» works all along -----------------------

  function opened(name, title, load, draw) {
    var again = state.screen === name;  // a redraw after a save: what he sees stays until the new answer
    state.screen = name;
    if (tg) tg.BackButton.show();
    if (!again) {
      app.replaceChildren(el("h1", null, title),
        add(el("div", "section"), el("div", "row skel"), el("div", "row skel"), el("div", "row skel")));
      window.scrollTo(0, 0);
    }
    var lost = function () {
      if (state.screen !== name) return;
      var retry = el("button", null, "Повторить");
      retry.addEventListener("click", function () { state.screen = ""; opened(name, title, load, draw); });
      app.replaceChildren(el("h1", null, title), el("p", "note", "Не загрузилось"),
        add(el("div", "section"), add(el("div", "row"), retry)));
    };
    return load().then(function (all) {
      if (state.screen !== name) return;
      if ([].concat(all).some(function (res) { return !res.ok; })) return lost();
      draw(all);
    }, function (e) { if (!e || e.message !== "stop") lost(); });  // «stop» is a 401: the whole page says so
  }

  // --- main: the sections answer «когда пишу», «что знаю», «откуда беру», «кто здесь»; a row he lacks is not drawn

  var GUEST_LINE = "План и дела — в чате. Здесь — когда пишу, что помню и откуда беру.";

  function main() {
    state.screen = "main";
    if (tg) tg.BackButton.hide();
    var me = state.me, page = me.intro ? [intro()] : [];
    if (!me.owner) page.unshift(el("p", "note", GUEST_LINE));  // where the plan lives
    if (state.today) page.unshift(todayCard());
    var part = function (head, rows) {
      rows = rows.filter(Boolean);
      if (rows.length) page.push(el("div", "head", head), add.apply(null, [el("div", "section")].concat(rows)));
    };
    part("Когда пишу", [timeRow(), toneRow()]);
    part("Что знаю", [memoryRow(), routinesRow()]);
    part("Откуда беру", [studyRow(), calendarRow(), gymRow(), marketsRow(), sportRow()]);
    if (me.owner) {
      part("Кто здесь", [peopleRow()]);  // «Модель и лимиты» lives in «Админка»
      part("Служебное", [allRow()]);
    } else {
      page.push.apply(page, limit());
    }
    page.push(el("p", "under", "Сохраняется сразу. Отменить — кнопкой под сохранением."));
    app.replaceChildren.apply(app, page);
  }

  // --- «Сегодня»: the owner's main screen starts with his day, in the screen's
  // one brand block — the nearest deed large, the rest of today behind one button; no other day, nothing undated.
  // GET /api/today counts it as /day does, when the app opens. A guest has the same card from his own day:
  // none while his day is empty (his own start block stays), and no link to the owner's summary.
  // «Главная — карточка „Сегодня“»

  function telegrams(url) {  // the plan's post is a t.me link; anything else is no line at all
    try { return new URL(url).host === "t.me"; } catch (e) { return false; }
  }

  function todayCard() {
    var t = state.today, rest = (t.rest || []).slice(), head = t.next;
    var ahead = rest.filter(function (x) { return !x.past; });
    if (!head && ahead.length) rest.splice(rest.indexOf(head = ahead[0]), 1);  // no time is ahead, an all-day deed is
    var title = head ? head.title : rest.length ? "Сегодня больше ничего" : "На сегодня ничего с датой";
    var sub = head ? [head.kind, head.time ? "" : "весь день"].filter(Boolean).join(" · ") :
      rest.length ? "" : "Кинь дело в чат — запишу";
    var card = add(el("div", "today"), el("div", "day", ["Сегодня", t.label].filter(Boolean).join(" · ")),  // text/dates' words (t3b-3)
      add(el("div", "next"), head && head.time ? el("div", "time", head.time) : null,
        add(el("div", "what"), el("div", "title", title), sub ? el("div", "kind", sub) : null)));
    var all = state.me.owner && telegrams(t.post) ? el("a", "all", "Весь план — в summary ›") : null;
    if (all) {
      all.href = t.post;
      all.target = "_blank";
      all.rel = "noopener";
      all.addEventListener("click", function (e) {  // in Telegram the client opens its own link
        if (!tg || !tg.openTelegramLink) return;
        e.preventDefault();
        tg.openTelegramLink(t.post);
      });
    }
    if (rest.length) {  // what he sees until he asks is one deed: the day and the plan's line unfold together
      var more = el("button", "fold", head ? "ещё " + rest.length + " сегодня" : "уже было: " + rest.length);
      var list = el("ul", "rest");
      rest.forEach(function (x) {
        add(list, add(el("li", x.past ? "past" : ""), el("span", "t", x.time || "день"), el("span", "n", x.title)));
      });
      var turn = function () {
        list.hidden = !list.hidden;
        if (all) all.hidden = list.hidden;
        more.setAttribute("aria-expanded", String(!list.hidden));
      };
      more.addEventListener("click", turn);
      turn();  // folded at first
      add(card, more, list);
    }
    return add(card, lateFold(t), all);
  }

  // «просрочено: 2» opens to the deeds themselves (day, time, title): what the summary marks ⚠️ (services/days)
  function lateFold(t) {
    if (!t.overdue) return null;
    var late = t.late || [];
    if (!late.length) return el("div", "late", "просрочено: " + t.overdue);  // an older server: the count only
    var more = el("button", "late open", "просрочено: " + t.overdue);
    var list = el("ul", "rest gone");
    late.forEach(function (x) {
      add(list, add(el("li"), el("span", "t", [x.day, x.time].filter(Boolean).join(", ")),
        el("span", "n", [x.kind, x.title].filter(Boolean).join(" · "))));
    });
    var turn = function () {
      list.hidden = !list.hidden;
      more.setAttribute("aria-expanded", String(!list.hidden));
    };
    more.addEventListener("click", turn);
    turn();  // folded at first
    return add(el("div"), more, list);
  }

  function has(screen) { return state.fields.some(function (f) { return f.screen === screen; }); }

  function fit(words, sep) {  // a main row's value is 22 signs at most — the words that fit, whole
    var out = "";
    words.some(function (w) {
      var next = out ? out + sep + w : String(w);
      if (next.length > 22) return true;
      out = next;
      return false;
    });
    return out;
  }

  function timeRow() {  // «утро 10:00 · тихо до 08»: the end of the quiet hours, its minutes only when it has some
    var v = state.values, end = /-(\d{1,2}):(\d{2})$/.exec(String(v.quiet_hours || ""));
    var words = [v.morning_time ? "утро " + v.morning_time : "", end ? "тихо до " + end[1] + (end[2] === "00" ? "" : ":" + end[2]) : ""];
    return goRow("⏰ Время", words.filter(Boolean).join(" · "), timeScreen);
  }

  function toneRow() {  // «🗣 Тон · спокойный»: only where his schema has the key (an old server has not)
    var has = state.fields.some(function (f) { return f.key === "tone"; });
    return has ? goRow("🗣 Тон", String(state.values.tone || TONES[0]), toneScreen) : null;
  }

  function toneScreen() {  // three chips, the swearing switch, and the sample answer in the chosen tone
    state.screen = "tone";
    if (tg) tg.BackButton.show();
    var now = TONES.indexOf(state.values.tone) >= 0 ? state.values.tone : TONES[0];
    var err = el("div", "err");
    var chips = el("div", "chips");
    TONES.forEach(function (t) {
      var chip = el("button", "chip" + (t === now ? " on" : ""), t);
      chip.addEventListener("click", function () { if (t !== now) save("tone", t, null, err); });
      add(chips, chip);
    });
    var page = [el("h1", null, "Тон"), add(el("div", "section"), add(el("div", "row"), chips), err),
      el("p", "under", "как я пишу ответы; факты, даты и список дел те же"),
      el("div", "head", "Так я отвечу на «что завтра?»"),
      el("p", "under sample", TONE_SAMPLE[now])];
    var swear = state.fields.filter(function (f) { return f.key === "tone_swear"; })[0];
    if (swear) page.push(add(el("div", "section"), field(swear)));
    app.replaceChildren.apply(app, page);
    window.scrollTo(0, 0);
  }

  // --- «Учёба»: the keys of ?screen=study — the owner's four, a guest's study_hide; a guest without pairs
  // has the screen too, with what to do -----------------------------------------------------------------------------

  // --- a schedule file: the row opens the system's picker, the file goes raw
  // to POST /api/study/file, the server reads it as a task and GET says where it is — so a closed and opened app
  // shows the same. The block redraws in its place; ✕ takes a found row out, «Добавить N» sends the numbers left.
  // At rest the block is «Свои пары»: his weekly pairs, each with ✕, and «Загрузить расписание» under them.

  function fileState() {
    return api(FILE).then(function (res) {
      file.got = res.ok ? res.data : null;
      return { ok: res.ok || res.status === 404 };  // 404: no block, the screen itself is in order
    });
  }

  function weight(n) {  // «340 КБ», «1,2 МБ»: the file's size stands for its name, which goes nowhere
    return n < MB ? Math.max(1, Math.round(n / 1024)) + "\u00a0КБ" : (n / MB).toFixed(1).replace(".", ",") + "\u00a0МБ";
  }

  function dated(n, tail) { return el("p", "under", "Ещё в файле " + n + " " + many(n, ["срок", "срока", "сроков"]) + tail); }

  function fileBlock() {
    var box = app.querySelector(".file"), got = file.got || {}, parts, section = el("div", "section");
    clearTimeout(file.timer);
    if (!box || state.screen !== "study") return;
    var pick = el("input");
    pick.type = "file";
    pick.accept = FILE_TYPES.join(",");
    pick.hidden = true;
    pick.addEventListener("change", function () { if (pick.files[0]) send(pick.files[0]); });
    var choose = function () { pick.click(); };
    var word = file.error || (got.state === "failed" ? got.error || "lost" : "");
    if (file.sending || (!file.error && got.state === "reading")) {
      add(section, row("Читаю файл", null, file.sent ? el("div", "value", weight(file.sent.size)) : null),
        el("div", "row skel"), el("div", "row skel"));
      parts = [el("div", "head", "Из файла"), section,
        el("p", "under", "Обычно до минуты. Можно закрыть — результат будет здесь")];
      if (!file.sending) file.timer = setTimeout(poll, 2000);
    } else if (word) {
      var says = FILE_SAYS[word] || FILE_SAYS.lost, again = says[1] === 2 && file.sent;
      var act = says[1] ? el("button", null, again ? "Повторить" : "Выбрать другой") : null;
      if (act) act.addEventListener("click", again ? function () { send(file.sent); } : choose);
      add(section, add(el("div", "row"), el("div", "label", says[0])), act ? add(el("div", "row"), act) : null);
      parts = [el("div", "head", "Из файла"), section,
        !file.error && word === "empty" && got.dated ? dated(got.dated, " — кинь его в чат") : null];
    } else if (got.state === "ready" && got.add) {
      var keep = [];
      got.lines.forEach(function (l, i) {
        if (file.dropped.indexOf(i) >= 0) return;
        keep.push(i);
        add(section, row(l.head, l.text, cross(function () { file.dropped.push(i); fileBlock(); }), "found"));
      });
      var yes = el("button", "strong", keep.length ? "Добавить " + keep.length : "Ничего не добавлять");
      yes.addEventListener("click", function () { yes.disabled = true; settle(keep, got.lines); });
      add(section, add(el("div", "row"), yes));
      parts = [el("div", "head", "Нашёл в файле"), section];
    } else {
      var go = row("Загрузить расписание", file.guest ? "фото или PDF расписания" : "фото, скрин или PDF",
        add(el("div", "value more"), el("span", "arrow", "›")), "go pick"), pairs = ownPairs();
      go.addEventListener("click", choose);
      (pairs || []).forEach(function (c, i) {
        add(section, row((DAY_OF[c.day] || c.day) + " " + c.start + "–" + c.end, c.title,
          cross(function () { dropPair(pairs, i); }), "own"));
      });
      parts = [el("div", "head", pairs ? "Свои пары" : "Из файла"), add(section, go),
        el("p", "under", "Прочитаю, проверю каждую строку и спрошу. Сам файл не храню"),
        el("p", "under", file.guest ? "Удобнее в чате — кинь файл боту: разложу так же" :
          "Удобнее в чате — кинь файл боту: там возьму и сроки со страницы курса")];
    }
    if (!word && got.state === "ready") {  // what the code says of the file besides its rows
      (got.notes || []).forEach(function (n) { parts.push(el("p", "under em", n)); });
      if (got.dated) parts.push(dated(got.dated, " — их кинь в чат, там они уйдут в план"));
    }
    box.replaceChildren.apply(box, [pick].concat(parts.filter(Boolean)));
  }

  function cross(drop) {  // «✕» of a row, its zone 44×44 on the right edge
    var b = el("button", "x", "✕");
    b.setAttribute("aria-label", "убрать");
    b.addEventListener("click", drop);
    return b;
  }

  // his own weekly pairs (the setting classes); null: not his key, or a groupmate whose pairs are the group's
  function ownPairs() {
    var v = state.values.classes;
    return Array.isArray(v) && !(!state.me.owner && state.access.study === "group") ? v : null;
  }

  function dropPair(pairs, i) {  // ✕ of a pair: classes saved without it, one change «Отменить» takes back
    var gone = pairs[i];
    // «was»: the list this ✕ was pressed on; a change since (the chat, another tab) is 409, not overwritten
    var rest = pairs.filter(function (_, j) { return j !== i; });
    api("/api/settings", { key: "classes", value: rest, was: pairs }).then(function (res) {
      if (res.ok || res.status === 409) {
        state.values.classes = res.data.value;
        fileBlock();
      }
      if (res.ok) say("Убрал «" + short(String(gone.title)) + "»", undo);
      else say(res.data.error || "Не сохранил");
    }, function (e) { if (!e || e.message !== "stop") say("Нет связи, не сохранил"); });
  }

  function send(f) {  // the size and the type are checked here first: a file the server would refuse stays on the phone
    file.error = FILE_TYPES.indexOf(f.type) < 0 ? "type" : f.size > (f.type === PDF ? 10 : 5) * MB ?
      (f.type === PDF ? "pdf_big" : "too_big") : "";
    file.sent = file.error ? null : f;
    file.sending = !file.error;
    file.dropped = [];
    fileBlock();
    if (file.error) return;
    api(FILE, f, f.type).then(function (res) {
      file.sending = false;
      if (res.status === 404) file.got = null;
      if (res.status === 404) return studyScreen();
      if (res.status === 409) { file.sent = null; say("Уже читаю файл"); }
      if (res.status === 202 || res.status === 409) file.got = { state: "reading" };
      else file.error = { 413: f.type === PDF ? "pdf_big" : "too_big", 415: "type", 429: "often" }[res.status] || "lost";
      fileBlock();
    }, function (e) {
      if (e && e.message === "stop") return;
      file.sending = false;
      file.error = "lost";
      fileBlock();
    });
  }

  function poll() {  // one question in 2 s, only while the screen is open; no answer — the same question again
    if (state.screen !== "study") return;
    api(FILE).then(function (res) {
      if (!res.ok || state.screen !== "study") return;
      if (res.data.state === "none") file.error = "gone";  // the server restarted: it holds no reading of his
      file.got = res.data;
    }).then(fileBlock, function (e) { if (!e || e.message !== "stop") fileBlock(); });
  }

  // «Добавить N» or «Ничего не добавлять»: the server holds the offer, the screen sends the numbers of the rows kept
  function settle(keep, lines) {
    file.sent = null;  // decided: the tab lets the file go
    api(FILE + "/apply", { keep: keep }).then(function (res) {
      if (!res.ok && res.status !== 409) { say("Не получилось, попробуй ещё раз"); return fileBlock(); }
      file.dropped = [];
      return reload().then(studyScreen).then(function () {
        var pairs = keep.some(function (i) { return lines[i].kind === "class"; });
        if (!res.ok) say("Это уже решено");
        // one journal group for the batch: «Отменить» takes all of it back
        else if (keep.length) say("Добавил " + keep.length + (pairs ? " — пары в плане по неделям" : ""), undo);
      });
    }).catch(function (e) { if (!e || e.message !== "stop") { say("Нет связи"); fileBlock(); } });
  }

  function studyOpen() {  // from the main screen: a refusal the server does not keep is not shown again
    file.error = "";
    return studyScreen();
  }

  function studyRow() {  // the owner: no key of the screen among his (the instance has no study feature) — no row
    if (!state.me.owner) return state.access.study ? goRow("📚 Учёба", STUDY_ROW[state.access.study], studyOpen) : null;
    if (!state.fields.some(function (f) { return f.screen === "study"; })) return null;
    return goRow("📚 Учёба", "пары, ссылки, скрытое", studyOpen);
  }

  function studyScreen() {
    var load = function () { return Promise.all([api("/api/schema?screen=study"), fileState()]); };
    return opened("study", "Учёба", load, function (all) {
      var mine = {}, page = [el("h1", null, "Учёба")], empty = !state.me.owner && state.access.study === "empty";
      (all[0].data.fields || []).forEach(function (f) { mine[f.key] = f; });
      file.guest = !mine.class_links;
      if (file.got) page.push(empty ? el("p", "note", "Пар пока нет") : null, el("div", "file"));  // the file's block
      else if (empty) page.push(el("p", "note", NO_PAIRS));
      else if (mine.class_links) page.push(el("p", "note", FROM_FILE));
      else if (mine.study_hide || !state.me.owner) page.push(el("p", "note", FROM_FILE_GUEST));
      STUDY_SECTIONS.forEach(function (part) {
        var keys = part[1].filter(function (k) { return mine[k]; });
        if (!keys.length) return;
        var section = el("div", "section");
        keys.forEach(function (k) { add(section, field(mine[k])); });
        page.push(el("div", "head", part[0]), section);
      });
      page.push.apply(page, askBlock("study"));  // the group's pairs, his request to the owner
      app.replaceChildren.apply(app, page.filter(Boolean));
      fileBlock();
      window.scrollTo(0, 0);
    });
  }

  // --- a guest asks the owner for a layer only the owner turns on — the
  // gym plan (the «Тренировки» screen) and the group's pairs (on «Учёба»). The request as it is: its day and «Отменить
  // запрос», no promise for the owner. Who has the layer sees nothing of it. «Запрос владельцу» ---------------------

  var ASKS = {
    gym: { button: "Попросить план", head: "Плана пока нет",
           text: "{owner} составит его или внесёт твой, если он у тебя уже есть.",
           terms: "{owner} будет видеть план и отметки тренировок. Остальные дела и разговор с ботом — нет. " +
             "Условия придут в чат: без «Принимаю» ничего не начнётся." },
    study: { button: "Попросить пары группы", head: "Пары группы",
             text: "Учишься в одной группе с {owner} — пары и дедлайны группы придут в утро и в /pairs. Включает {owner}." }
  };
  var GYM_ABOUT = "План по дням недели. Блок дня — в утре и по вопросу «что сегодня в зале?». Отметка — одним " +
    "сообщением: «сделал» или «присед 3×5 80».";
  var ASKED = "{owner} ответит — пришлю в чат. Сам никого не тороплю.";

  function host(text) { return text.split("{owner}").join(state.me.host || "владелец"); }

  function asked(key) {  // his request for that layer: none, asked (with its day) or on; no field — not here
    var got = (state.access.asks || {})[key];
    return got && got.state !== "on" ? got : null;
  }

  function askBlock(key) {  // the button, or the request's day with «Отменить запрос»
    var got = asked(key), words = ASKS[key];
    if (!got) return [];
    var open = got.state === "asked";
    var go = el("button", open ? null : "strong", open ? "Отменить запрос" : words.button);
    go.addEventListener("click", function () {
      go.disabled = true;
      api("/api/" + key + "/" + (open ? "cancel" : "ask"), {}).then(function (res) {
        if (res.ok) return res.data;
        return api("/api/access").then(function (r) { return r.ok ? (r.data.asks || {})[key] : got; });
      }).then(function (now) {
        state.access.asks[key] = now;
        rerender();
      }, function () { go.disabled = false; say("Не получилось, попробуй ещё раз"); });
    });
    return [el("div", "head", words.head),
      el("p", "note", open ? "Запрос отправлен " + got.at + ". " + host(ASKED) : host(words.text)),
      add(el("div", "section"), add(el("div", "row"), go))];
  }

  function gymRow() {  // a guest who may ask for the gym plan; the row says where his request is
    if (state.me.owner || !asked("gym")) return null;
    var got = asked("gym");
    return goRow("🏋️ Тренировки", got.state === "asked" ? "запрос от " + got.at : "попросить план", gymScreen);
  }

  function gymScreen() {
    state.screen = "gym";
    if (tg) tg.BackButton.show();
    if (!asked("gym")) return main();  // the owner turned it on meanwhile: the conditions are in the chat
    var page = [el("h1", null, "Тренировки"), el("p", "note", GYM_ABOUT)].concat(askBlock("gym"));
    page.push(el("p", "under", host(ASKS.gym.terms)));
    app.replaceChildren.apply(app, page);
    window.scrollTo(0, 0);
  }

  // --- «Рынки» and «Спорт»: the keys of ?screen=money — a guest's too — and the owner's
  // gym and football of ?screen=sport --------------------------------------------------------------------------------

  function marketsRow() {  // «крипта, USD, SBER»: the codes as he typed them (a coin's id is not a word)
    if (!has("money")) return null;
    var v = state.values, list = function (x) { return Array.isArray(x) ? x : []; };
    if (v.markets_on === false) return goRow("📈 Рынки", "выкл", marketsScreen);
    var codes = (list(v.market_crypto).length ? ["крипта"] : []).concat(list(v.market_currencies), list(v.market_shares));
    return goRow("📈 Рынки", fit(codes, ", ") || "вкл", marketsScreen);
  }

  function sportRow() {  // «зал вт чт · матчи»; a guest has no gym and no football: no row
    if (!has("sport")) return null;
    var v = state.values, days = Array.isArray(v.gym_days) ? v.gym_days : [], name = {}, words = [];
    DAYS.forEach(function (d) { name[d[0]] = d[1]; });
    if (days.length > 3) words.push("зал " + days.length + " " + many(days.length, ["день", "дня", "дней"]));
    else if (days.length) words.push("зал " + days.map(function (d) { return name[d] || d; }).join(" "));
    if (v.sport) words.push("матчи");
    return goRow("🏋️ Спорт", words.join(" · ") || "выкл", sportScreen);
  }

  function marketsScreen() { return keysScreen("markets", "Рынки", "/api/schema?screen=money", MARKET_SECTIONS); }

  function sportScreen() { return keysScreen("sport", "Спорт", "/api/schema?screen=sport", SPORT_SECTIONS); }

  function keysScreen(name, title, path, sections) {
    // his values again too: «Рынки» on opens a guest's market keys, whose values the first load did not have
    return opened(name, title, function () { return Promise.all([api(path), api("/api/settings")]); }, function (all) {
      var fresh = all[1].data.values || {};
      Object.keys(fresh).forEach(function (k) { state.values[k] = fresh[k]; });
      var mine = {}, page = [el("h1", null, title)];
      if (name === "markets" && state.values.markets_on === false) page.push(el("p", "note", "Курс и крипта строкой в утре"));
      (all[0].data.fields || []).forEach(function (f) { mine[f.key] = f; });
      sections.forEach(function (part) {
        var keys = part[1].filter(function (k) { return mine[k]; });
        if (!keys.length) return;
        var section = el("div", "section");
        keys.forEach(function (k) {
          var r = field(mine[k]);
          if (state.values.sport === false && FOOTBALL.indexOf(k) >= 0) {  // football is off: its rows say so
            r.classList.add("off");
            r.querySelector(".sub").textContent = "футбол выключен";
          }
          add(section, r);
        });
        page.push(part[0] ? el("div", "head", part[0]) : null, section);
      });
      app.replaceChildren.apply(app, page.filter(Boolean));
      window.scrollTo(0, 0);
    });
  }

  // --- «Люди»: the owner's people, «Пустить» / «Отклонить» under a request; the rest stays in /users ------

  function peopleRow() {  // «4 из 5 · ждёт 1»
    var a = state.access;
    var wait = a.pending > 0 ? " · " + many(a.pending, ["ждёт", "ждут", "ждут"]) + " " + a.pending : "";
    return goRow("🛠 Админка", a.places_used + " из " + a.places + wait, peopleScreen);
  }

  function peopleScreen() {
    return opened("people", "Админка", function () { return api("/api/people"); }, function (res) {
      state.people = res.data;
      drawPeople();
    });
  }

  function guestTokens(a) {  // «12 тыс. из 120 тыс.»: the guests' tokens today of their shared limit, the unit at both
    return amount(a.guests_tokens_today) + " из " + amount(a.guests_tokens_limit);
  }

  function drawPeople() {
    var hub = githubOf(state.people), waits = (state.people.waits || []).slice();
    if (hub && hub.ready) waits.push({ kind: "prs", n: hub.ready });
    var p = state.people, page = [el("h1", null, "Админка"), waitsCard(waits)];
    if (!p.loaded) page.push(el("p", "note", "таблица доступа не загрузилась: перезапусти бота"));
    if (p.tasks) page.push.apply(page, tasksParts(p.tasks));
    if (p.usage) page.push.apply(page, usageParts(p.usage));
    page.push.apply(page, modelParts(state.access));
    if (p.tasks) page.push.apply(page, prodParts(p.tasks));
    page.push(el("div", "head", "Места"), add(el("div", "section"),
      row("Мест занято", null, el("div", "value", p.places_used + " из " + p.places)),
      meter("Токены сегодня", guestTokens(p), 100 * p.guests_tokens_today / p.guests_tokens_limit)));
    var list = el("div", "section");
    p.people.forEach(function (one) {
      var sub = [PEOPLE[one.status] || one.status];
      if (one.since) sub.push("с " + one.since);
      if (one.tokens_month !== null && one.tokens_month !== undefined) sub.push(amount(one.tokens_month) + " токенов за месяц");
      if (one.days_14 !== undefined) sub.push("дней с делом " + one.days_14 + " из 14", money(one.cost_month_usd));
      var acts = null;
      if (one.status === "pending") {
        var yes = el("button", null, "Пустить"), no = el("button", "danger", "Отклонить");
        yes.addEventListener("click", function () { decide(one, "ok"); });
        no.addEventListener("click", function () { decide(one, "no"); });
        acts = add(el("div", "acts"), yes, no);
      } else if (one.status === "in" || one.status === "agreeing") {
        acts = personActs(one);
      }
      add(list, row(one.name, sub.join(" · "), acts, acts ? "wrap name" : "name"));  // CSS cuts a long name
    });
    [["Отозваны: ", p.revoked], ["Заблокированы: ", p.blocked]].forEach(function (c) {
      if (c[1]) add(list, row(c[0] + c[1] + " — /users", null, null));
    });
    if (list.childNodes.length) page.push(el("div", "head", "Люди"), list);
    else page.push(el("p", "note", "Кроме тебя в планере никого. Заявка придёт карточкой в личку."));
    page.push(el("p", "under", "заблокировать и вернуть — /users"));
    app.replaceChildren.apply(app, page);
    window.scrollTo(0, 0);
  }

  // --- «Админка»: over the people, the screen's one brand block «Ждёт тебя» — the first
  // thing that waits large, a request with its buttons, the rest counted under it — then «Как пользуются» in numbers

  var WAITS = {
    pending: function (w) { return w.name + " просится в планер"; },
    refused: function (w) { return w.name + ": " + w.n + " " + many(w.n, ["отказ", "отказа", "отказов"]) + " модели за день"; },
    limit: function (w) { return w.name + " упёрся в лимит сегодня"; },
    prs: function (w) { return "PR ждут слияния: " + w.n; }
  };

  function githubOf(p) { return p.tasks && p.tasks.github && !p.tasks.github.error ? p.tasks.github : null; }

  // «Задачи»: the board of «План daylik» in four numbers — merged within the week, PRs being worked on, PRs
  // that wait for a merge, open issues — the open PRs by name, then the night's queue; GitHub's refusal is one line
  var BOARD = [["merged_week", "влито за неделю", "b-done"], ["drafts", "в работе", "b-work"],
    ["ready", "ждут слияния", "b-wait"], ["issues", "бэклог", "b-back"]];

  function tasksParts(t) {
    var gh = t.github, parts = [el("div", "head", "Задачи")], box = el("div", "section");
    if (gh && !gh.error) {
      var bar = el("div", "board"), legend = el("div", "legend");
      BOARD.forEach(function (b) {
        if (!gh[b[0]]) return;
        var part = el("i", b[2]);  // no text on the colour: the legend says the numbers
        part.style.flexGrow = gh[b[0]];
        add(bar, part);
        add(legend, add(el("span"), el("b", b[2]), document.createTextNode(b[1] + " " + gh[b[0]])));
      });
      bar.setAttribute("aria-hidden", "true");
      add(box, add(el("div", "boardbox"), bar, legend));
      gh.prs.forEach(function (pr) {
        add(box, row("PR " + pr.number + " · " + pr.title, pr.draft ? "в работе" : "ждёт слияния", null, "name"));
      });
    } else {
      add(box, row(gh ? gh.error : "GitHub не подключён: GITHUB_CI_TOKEN и GITHUB_REPO в .env сервера", null, null));
    }
    parts.push(box);
    return parts;
  }

  function waitsCard(waits) {
    var first = waits[0], card = add(el("div", "waits"), el("div", "day", "Ждёт тебя"),
      el("div", "title", first ? WAITS[first.kind](first) : "Всё спокойно"));
    if (!first) return add(card, el("div", "kind", "Заявок нет, отказов и лимитов сегодня не было"));
    if (waits.length > 1) {
      add(card, el("div", "kind", "Ещё: " + waits.slice(1).map(function (w) { return WAITS[w.kind](w); }).join("; ")));
    }
    if (first.kind === "pending") {
      var yes = el("button", "yes", "Пустить"), no = el("button", null, "Отклонить");
      yes.addEventListener("click", function () { decide(first, "ok"); });
      no.addEventListener("click", function () { decide(first, "no"); });
      add(card, add(el("div", "acts"), yes, no));
    }
    return card;
  }

  function usageParts(u) {
    var money = u.cost_month_usd.toFixed(2).replace(".", ",") + " $";
    var tile = function (n, words) { return add(el("div", "tile"), el("div", "n", n), el("div", "t", words)); };
    var parts = [el("div", "head", "Как пользуются"), add(el("div", "tiles"),
      tile(u.active_week + " из " + u.people, "активны за неделю"), tile(money, "модель за месяц"),
      tile(amount(u.tokens_month), "токенов за месяц"), tile(String(u.errors_week), "ошибок за неделю"))];
    if (u.funnel) {  // a total of three people or more only (the server sends none below)
      var f = u.funnel;
      parts.push(add(el("div", "section funnel"), row("Согласились → первая запись → живы на 7-й день", null,
        el("div", "value", f.agreed + " → " + f.recorded + " → " + f.alive_d7 + " из " + f.week_old))));
    }
    var names = Object.keys(u.features);
    if (names.length) {
      var list = el("div", "section");
      names.forEach(function (name) {
        add(list, row(name.replace(/^command:/, "/").replace(/^button:/, "кнопка "), null,
          el("div", "value", u.features[name] + " из " + u.people)));
      });
      parts.push(el("div", "head", "Чем пользуются · 30 дней"), list);
    }
    return parts;
  }

  // «Отозвать» keeps his data 30 days (/users brings him back), «Стереть» takes it at once: a second tap on the
  // same button, which says so, as /users asks «Да, стереть» once more; after 5 s the ask falls back to «Стереть»
  function personActs(one) {
    var off = el("button", null, "Отозвать"), wipe = el("button", "danger", "Стереть");
    off.addEventListener("click", function () { decide(one, "revoke"); });
    wipe.addEventListener("click", function () {
      if (wipe.dataset.sure) return decide(one, "wipe");
      wipe.dataset.sure = "1";
      wipe.textContent = "Точно стереть сразу?";
      setTimeout(function () { delete wipe.dataset.sure; wipe.textContent = "Стереть"; }, 5000);
    });
    return add(el("div", "acts"), off, one.status === "in" ? wipe : null);  // not agreed yet: he has no data
  }

  function money(usd) { return usd.toFixed(2).replace(".", ",") + " $"; }

  // «Модель»: «Модель и лимиты» moved here from the main screen, the same /api/access numbers
  function modelParts(a) {
    if (!a || a.kind !== "owner") return [];
    return [el("div", "head", "Модель"), add(el("div", "section"),
      row("Основная", a.fallbacks.length ? "запасные: " + a.fallbacks.join(", ") : null, el("div", "value", a.model || "нет")),
      meter("Вызовы сегодня", a.calls_today + " из " + a.calls_limit, 100 * a.calls_today / a.calls_limit),
      row("Токены сегодня", amount(a.tokens_month) + " за месяц", el("div", "value", amount(a.tokens_today)))),
      el("p", "under", "Ключи моделей — в .env сервера")];
  }

  // «Прод»: the server's week from devpulse — the build, the night's queue, silence and errors by count
  function prodParts(t) {
    var night = t.waiting ? "в очереди на ночь есть" : "очередь на ночь пуста";
    var box = add(el("div", "section"),
      row("Выкат", [t.version, night, "выкатов за неделю " + t.deploys_week].filter(Boolean).join(" · "), null),
      row("Бот молчал за неделю", null, el("div", "value", t.down_minutes ? t.down_minutes + " мин" : "ни разу")),
      row("Ошибок за неделю", null, el("div", "value", String(t.errors_week))));
    if (t.failed_week) add(box, row("Выкат не прошёл", null, el("div", "value", String(t.failed_week))));
    if (t.p1 !== null && t.p1 !== undefined) add(box, row("Долг", "P1 " + t.p1 + " · P2 " + t.p2, null));
    return [el("div", "head", "Прод"), box];
  }

  function decide(p, action) {  // the card's own decide on the server: a second tap anywhere is «заявки уже нет»
    api("/api/people", { uid: p.uid, action: action }).then(function (res) {
      return reload().then(peopleScreen).then(function () {
        var said = { ok: "Пустил: ", no: "Отклонил: ", revoke: "Отозвал: ", wipe: "Стёр: " }[action];
        say(res.ok ? (action === "ok" || action === "no" ? said + p.name : said + p.name + " — " + res.data.done) :
          res.data.error || "Не вышло");
      });
    }).catch(function () { say("Нет связи"); });
  }

  // --- «Память»: a guide of one line, the map (graph.js), the points of
  // the theme in focus under it («Забыть это» on a fact, «Отменить» is /undo), «Забыть всё» last ----------------------

  var MAP_EMPTY = "Здесь будет карта того, что я о тебе знаю. Пока знаю мало: напиши «запомни: …»";

  function memoryRow() {  // «3 факта»: the count is /api/access's, and the screen's own once he opened it
    var n = state.access.facts;
    return goRow("🧠 Память", n ? n + " " + many(n, ["факт", "факта", "фактов"]) : "пока пусто",
      function () { focusOn(null); state.point = null; memoryScreen(); });  // anew: the whole map
  }

  // A theme in focus, or null: the whole map. Telegram's «Назад» follows it:
  // from a theme it is the whole map, from the whole map the main screen, which the start code gave it
  var toTheme = null;  // the drawn map's own move to a theme: drawMemory sets it

  function focusOn(id) {
    state.focus = id;
    if (!tg) return;
    tg.BackButton.offClick(main);
    tg.BackButton.offClick(wholeMap);
    tg.BackButton.onClick(id ? wholeMap : main);
  }

  function wholeMap() {  // no map on the screen (it did not load, or too little is left for one): the main screen
    if (state.screen === "memory" && app.querySelector("svg.graph")) return toTheme(null);
    focusOn(null);
    main();
  }

  window.addEventListener("resize", function () {  // the phone turned: the map is drawn for its card's width, so anew
    var drawn = app.querySelector("svg.graph");
    if (state.screen === "memory" && drawn && drawn.width.baseVal.value !== drawn.parentNode.clientWidth) drawMemory();
  });

  function memoryScreen() {
    return opened("memory", "Память", function () { return api("/api/memory/graph"); }, function (res) {
      state.memory = res.data;
      state.access.facts = kept(res.data);
      drawMemory();
    });
  }

  function kept(m) {  // the facts he asked to keep and the ones the bot noticed: what «Забыть всё» takes
    return (m.themes || []).reduce(function (n, t) { return n + (t.id === "facts" || t.id === "noticed" ? t.count : 0); }, 0);
  }

  function drawMemory() {
    var m = state.memory, themes = m.themes || [], page = [el("h1", null, "Память")];
    var leaves = themes.reduce(function (n, t) { return n + t.points.length; }, 0);
    if (state.focus && !themes.some(function (t) { return t.id === state.focus; })) focusOn(null);
    var map = el("div", "section map"), list = el("div", "points");
    if (leaves < 3) {  // too little for a map; what there is stays a list, a fact can be forgotten
      page.push(add(map, el("p", null, MAP_EMPTY)));
      themes.forEach(function (t) { page.push.apply(page, pointsOf(t)); });
    } else {
      page.push(add(map, el("p", "guide", m.guide)), list);
    }
    if (m.looked) {  // another person's only: who of the owner's side looked into his data, newest first
      var looked = el("div", "section");
      (m.looked.lines.length ? m.looked.lines : ["Никто"]).forEach(function (l) { add(looked, row(l)); });
      page.push(el("div", "head", m.looked.title), looked);
    }
    if (kept(m)) page.push(wipe());
    app.replaceChildren.apply(app, page);
    if (leaves >= 3) {
      var view = window.MemoryMap.draw(map, m, state.focus, function (id) { toTheme(state.focus === id ? null : id); });
      var whole = el("button", "strong", "Вся карта");  // the way back he can see: the card's last row under a theme
      var back = add(el("div", "row"), whole);
      whole.addEventListener("click", wholeMap);
      toTheme = function (id) {
        focusOn(id);
        state.point = null;
        view.focus(id);
        if (id) map.appendChild(back); else back.remove();
        drawPoints(list);
      };
      if (state.focus) map.appendChild(back);
      drawPoints(list);
    }
  }

  function drawPoints(list) {  // under the map: the theme in focus, else the hint to tap one
    var t = (state.memory.themes || []).filter(function (x) { return x.id === state.focus; })[0];
    list.replaceChildren.apply(list, t ? pointsOf(t) : [el("p", "under", "Нажми на тему — покажу, что в ней")]);
  }

  function pointsOf(t) {  // the head, a row a point (up to four, by code), «ещё N» when the theme holds more
    var box = el("div", "section");
    t.points.forEach(function (p) {
      var r = row(p.text, null, null, "point");
      if (p.forget) {  // a fact: a tap opens «Забыть это» on its row (it takes the place of «✕»)
        r.setAttribute("role", "button");
        r.tabIndex = 0;
        var open = function () { state.point = state.point === p.id ? null : p.id; drawMemory(); };
        r.setAttribute("aria-expanded", state.point === p.id ? "true" : "false");
        r.addEventListener("click", open);
        r.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
        });
      }
      add(box, r);
      if (p.forget && state.point === p.id) {  // its own row under it: no button inside a button
        var drop = el("button", "danger", "Забыть это");
        drop.addEventListener("click", function () { forgetPoint(p); });
        add(box, add(el("div", "row"), drop));
      }
    });
    var more = t.id === "notes" ? 0 : t.count - t.points.length;  // a note's point is a theme of several notes
    return [el("div", "head", t.title), box, more > 0 ? el("p", "under", "ещё " + more) : null].filter(Boolean);
  }

  function wipe() {  // «Забыть всё» is two steps: the question, then the deed
    var ask = el("button", "danger", "Забыть всё");
    var box = add(el("div", "section gap"), add(el("div", "row"), ask));
    ask.addEventListener("click", function () {
      var yes = el("button", "danger", "Да, забыть"), no = el("button", null, "Не надо");
      yes.addEventListener("click", forgetAll);
      no.addEventListener("click", drawMemory);
      box.replaceChildren(add(el("div", "row wrap"), el("div", "label", "Забыть всё, что просил запомнить?"),
        add(el("div", "acts"), yes, no)));
    });
    return box;
  }

  function short(text) { return text.length > 40 ? text.slice(0, 40) + "…" : text; }

  function forgetPoint(p) {  // by the point's id: a fact gone since (the chat, another tab) is a 409, the map redrawn
    api("/api/memory", { point: p.id }).then(function (res) {
      if (res.status === 409) return memoryScreen().then(function () { say(res.data.error); });
      if (!res.ok) return say(res.data.error || "Не забыл");
      state.point = null;
      return memoryScreen().then(function () { say("Забыл: «" + short(p.text) + "»", undo); });
    }).catch(function () { say("Нет связи, не забыл"); });
  }

  function forgetAll() {
    api("/api/memory", { forget: "all" }).then(function (res) {
      if (!res.ok) return say(res.data.error || "Не забыл");
      focusOn(null);
      return memoryScreen().then(function () { say("Забыл всё", undo); });
    }).catch(function () { say("Нет связи, не забыл"); });
  }

  // --- «Рутины»: his series from /api/routines, a row each with ✕; a phrase adds one,
  // read by the same rules as a line of the plan. The chips under the field write «по сб» into the phrase: a hint, not
  // a form, so there is one reading. «Сделано» is not here: it is the evening's ----------------------------------------

  var ROUTINES = "/api/routines", ROUTINE_HINT = "каждую сб купить воду";
  var DAY_TAIL = /\s+по\s+((?:пн|вт|ср|чт|пт|сб|вс)(?:(?:\s*,\s*|\s+и\s+)(?:пн|вт|ср|чт|пт|сб|вс))*)\s*$/;

  function ago(day) {  // «9 дн. назад», «сегодня»: the phone's today against the day the server keeps
    var now = new Date(), n = Math.round((Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) - Date.parse(day)) / 864e5);
    return n > 0 ? n + " дн. назад" : "сегодня";
  }

  function routinesRow() {  // «3 · стрижка 9 дн.»: the count and the one done last as far as 22 signs let, else «3 рутины»
    var list = state.routines;
    if (!list) return null;
    var n = list.length, last = list.filter(function (r) { return r.last_done; }).sort(function (a, b) {
      return a.last_done < b.last_done ? 1 : -1; })[0];
    var full = last ? n + " · " + last.title + " " + ago(last.last_done) : "", brief = full.replace(/ назад$/, "");
    var value = !n ? "пока нет" : [full, brief].filter(function (v) { return v && v.length <= 22; })[0] ||
      n + " " + many(n, ["рутина", "рутины", "рутин"]);
    return goRow("🔁 Рутины", value, routinesScreen);
  }

  // --- «Календарь»: a guest's own calendar by its secret iCal link — its state, a field that
  // never shows the link, «Отключить»; the server never sends the link back ---------------------------------------

  var CALENDAR = "/api/calendar";
  var CALENDAR_HOW = "Закрытая ссылка iCal: в Google — настройки календаря, «Интеграция календаря», «Закрытый адрес " +
    "в формате iCal»; в Яндексе — «Экспорт»; в iCloud — публичный календарь. Бот только читает встречи.";

  function calendarRow() {  // «4 события», «не открывается», «нет»; the owner's calendar is his iCloud: no row
    var c = state.calendar;
    if (!c || state.me.owner) return null;
    var value = !c.connected ? "нет" : c.failing ? "не открывается" :
      c.events + " " + many(c.events, ["событие", "события", "событий"]);
    return goRow("📅 Календарь", value, calendarScreen);
  }

  function calendarScreen() {
    return opened("calendar", "Календарь", function () { return api(CALENDAR); }, function (res) {
      state.calendar = res.data;
      drawCalendar();
    });
  }

  function drawCalendar() {
    var c = state.calendar, page = [el("h1", null, "Календарь")];
    if (c.connected) {
      var off = el("button", "danger", "Отключить");
      off.addEventListener("click", function () { calendarSend({ off: true }, null, null); });
      page.push(el("p", "under", "Встречи видны в утре, /day и ответах бота"),
        add(el("div", "section"), row("Подключён", c.failing ? "не открывается: пришли ссылку заново" :
          c.events + " " + many(c.events, ["событие", "события", "событий"]) + " на две недели"),
        add(el("div", "row"), off)));
    } else {
      page.push(el("p", "under", CALENDAR_HOW));
    }
    var link = el("input");  // a password field: the link is a secret, nobody behind him reads it off the screen
    link.type = "password";
    link.autocomplete = "off";
    link.placeholder = c.connected ? "новая ссылка" : "вставь ссылку";
    link.setAttribute("aria-label", "закрытая ссылка iCal");
    var err = el("div", "err"), go = el("button", "strong", c.connected ? "Заменить" : "Подключить");
    var send = function () {
      if (!link.value.trim()) { link.focus(); return; }
      calendarSend({ link: link.value.trim() }, link, err);
    };
    link.addEventListener("input", function () { err.textContent = ""; link.classList.remove("bad"); });
    link.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); send(); } });
    go.addEventListener("click", send);
    page.push(el("div", "head", c.connected ? "Другая ссылка" : "Подключить"),
      add(el("div", "section"), add(el("div", "row wrap phrase"), add(el("div", "full rows"),
        add(el("div", "entry add"), link, go)), err)));
    app.replaceChildren.apply(app, page);
  }

  function calendarSend(body, link, err) {  // a refusal says why under the field and keeps nothing of the link
    api(CALENDAR, body).then(function (res) {
      if (res.ok) {
        state.calendar = { connected: res.data.connected, events: res.data.events, failing: res.data.failing };
        if (state.screen === "calendar") drawCalendar();  // he went back meanwhile: the toast says it, no redraw
        return say(res.data.text);
      }
      if (link) { link.value = ""; refusedPhrase(link, err, res.data.error); } else say(res.data.error || "Не вышло");
    }).catch(function (e) { if (!e || e.message !== "stop") say("Нет связи, не сохранил"); });
  }

  function routinesScreen() {
    return opened("routines", "Рутины", function () { return api(ROUTINES); }, function (res) {
      state.routines = res.data.routines || [];
      drawRoutines();
    });
  }

  function routineSub(r) {  // «раз в 2 нед.: пн · 1/3 за 4 нед. · 9 дн. назад», as /routines says it
    return [r.rule_text, r.planned ? r.done + "/" + r.planned + " за 4 нед." : "",
      r.last_done ? ago(r.last_done) : "ещё не было"].filter(Boolean).join(" · ");
  }

  function drawRoutines() {
    var list = el("div", "section");
    state.routines.forEach(function (r) {
      add(list, row(r.title, routineSub(r), cross(function () { dropRoutine(r); }), "routine"));
    });
    if (!state.routines.length) add(list, row("Рутин пока нет", "повтор и дело одной строкой: «раз в 2 недели стрижка»"));
    app.replaceChildren(el("h1", null, "Рутины"),
      el("p", "under", state.me.owner ? "«Сделано» — вечером в боте" : "Видны в утреннем плане"),
      list, el("div", "head", "Добавить"), routineField());
  }

  function routineField() {  // the phrase, «Добавить» beside it, the seven chips under them
    var phrase = el("input");
    phrase.type = "text";
    phrase.placeholder = ROUTINE_HINT;
    phrase.value = state.phrase || "";
    phrase.setAttribute("aria-label", "рутина одной строкой");
    var err = el("div", "err");
    var go = el("button", "strong", "Добавить");
    var chips = el("div", "full chips week");
    var mark = function () {
      var tail = DAY_TAIL.exec(phrase.value), on = tail ? tail[1].split(/\s*,\s*|\s+и\s+/) : [];
      chips.querySelectorAll(".chip").forEach(function (c) { c.classList.toggle("on", on.indexOf(c.textContent) >= 0); });
    };
    phrase.addEventListener("input", function () {
      state.phrase = phrase.value;
      err.textContent = "";
      phrase.classList.remove("bad");
      mark();
    });
    phrase.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); addRoutine(phrase, err); } });
    go.addEventListener("click", function () { addRoutine(phrase, err); });
    DAYS.forEach(function (d) {
      var chip = el("button", "chip", d[1]);
      chip.addEventListener("click", function () {
        phrase.value = withDay(phrase.value, d[1]);
        state.phrase = phrase.value;
        mark();
      });
      add(chips, chip);
    });
    mark();
    return add(el("div", "section"), add(el("div", "row wrap phrase"), add(el("div", "full rows"),
      add(el("div", "entry add"), phrase, go)), err, chips));
  }

  function withDay(text, day) {  // the chip's day in or out of the phrase's «по пн, ср и сб», in the week's order
    var tail = DAY_TAIL.exec(text), body = tail ? text.slice(0, tail.index) : text.replace(/\s+$/, "");
    var on = tail ? tail[1].split(/\s*,\s*|\s+и\s+/) : [];
    on = on.indexOf(day) >= 0 ? on.filter(function (x) { return x !== day; }) : on.concat([day]);
    var days = DAYS.map(function (x) { return x[1]; }).filter(function (x) { return on.indexOf(x) >= 0; });
    if (!days.length) return body;
    var said = days.length === 1 ? days[0] : days.slice(0, -1).join(", ") + " и " + days[days.length - 1];
    return (body ? body + " " : "") + "по " + said;
  }

  function addRoutine(phrase, err) {  // a refusal says why under the field and leaves the phrase as it was
    var text = phrase.value.trim();
    if (!text) { phrase.focus(); return; }
    api(ROUTINES, { add: text }).then(function (res) {
      if (!res.ok) return refusedPhrase(phrase, err, res.data.error);
      state.phrase = "";
      return routinesScreen().then(function () {  // one already there: nothing written, so no «Отменить»
        var what = short(res.data.title) + " · " + res.data.rule_text;
        if (res.data.existing) say("Уже есть: " + what); else say("Записал: " + what, undo);
      });
    }).catch(function (e) { if (!e || e.message !== "stop") say("Нет связи, не записал"); });
  }

  function refusedPhrase(phrase, err, text) {
    err.textContent = text || "Не записал";
    phrase.classList.add("bad");
  }

  function dropRoutine(r) {  // by its id and the title he saw: a list changed since (the chat) is a 409, redrawn
    api(ROUTINES, { remove: r.id, title: r.title }).then(function (res) {
      if (res.status === 409) return routinesScreen().then(function () { say(res.data.error); });
      if (!res.ok) return say(res.data.error || "Не убрал");
      return routinesScreen().then(function () { say("Убрал: «" + short(r.title) + "»", undo); });
    }).catch(function (e) { if (!e || e.message !== "stop") say("Нет связи, не убрал"); });
  }

  function many(n, words) {  // [one, few, many]: 1 настройка, 2 настройки, 5 настроек
    var d = n % 10, h = n % 100;
    if (d === 1 && h !== 11) return words[0];
    if (d >= 2 && d <= 4 && (h < 12 || h > 14)) return words[1];
    return words[2];
  }

  function allRow() {  // the count alone
    return goRow("⚙️ Все настройки", state.fields.length, allScreen);
  }

  function intro() {
    var ok = el("button", null, "Понятно");
    var lines = state.me.owner ? [
      "📝 Пиши в «бот» как другу — бот кладёт новое в план и показывает квитанцию",
      "⏰ Здесь — когда бот пишет утром и когда молчит",
      "↩️ Что-то не то — «Отменить» под сохранением или /undo в чате"] : [
      "📝 Пиши боту в личку как в «Избранное» — дела, фото, дедлайны; он кладёт в план и показывает квитанцию",
      "⏰ Здесь — во сколько приходит утро и когда бот молчит",
      "📈 Рынки — тумблер ниже: курс и крипта строкой в утре",
      "↩️ Не то — «Отменить» под сохранением или /undo в чате"];
    var card = add.apply(null, [el("div", "card"), el("div", "title", "Как это работает")]
      .concat(lines.map(function (line) { return el("p", null, line); }), [ok]));
    ok.addEventListener("click", function () {
      api("/api/intro", {}).then(function (res) {
        if (res.ok) { state.me.intro = false; card.remove(); }
      });
    });
    return card;
  }

  // --- «Модель и лимиты» (the owner's, show only: the keys stay in the server's .env, the people in «Люди») and a
  // guest's limit, a row of the main screen -------------------------------------------------------------------------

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

  function limit() {  // a guest's «Твоё»: the day's limit with its bar; a tap says what happens when it is spent
    var a = state.access, r = meter("Лимит на сегодня", pct(a.today_pct), a.today_pct);
    var spent = el("p", "under", "Кончился лимит — бот работает без модели: план, напоминания, утро и команды остаются, " +
      "новость сохраняется пунктом как есть.");
    var turn = function () { spent.hidden = !spent.hidden; r.setAttribute("aria-expanded", String(!spent.hidden)); };
    spent.hidden = true;
    r.setAttribute("role", "button");
    r.setAttribute("aria-expanded", "false");
    r.tabIndex = 0;
    r.addEventListener("click", turn);
    r.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); turn(); } });
    return [el("div", "head", "Твоё"), add(el("div", "section"), r), spent];
  }

  // --- «Время» ----------------------------------------------------------------------------------------------------

  function timeScreen() {
    state.screen = "time";
    if (tg) tg.BackButton.show();
    var mine = {};
    state.fields.forEach(function (f) { if (f.screen === "time") mine[f.key] = f; });
    delete mine.tone;  // the tone has its own screen from the main page
    delete mine.tone_swear;
    if (state.me.owner) {  // a guest's rows; the owner's keys are in «Все настройки» (he pins in his group himself)
      delete mine.call_name;
      PLAN.forEach(function (k) { delete mine[k]; });
    }
    var page = [el("h1", null, "Время"),
      add(el("div", "section"), row("Часовой пояс", null, el("div", "value", "Москва, UTC+3"))),
      el("p", "under", "пока у всех по Москве")];
    var parts = [["Сводки", SUMMARIES], ["Тишина", SILENCE], ["Сообщение плана", PLAN], ["Фраза дня", PHRASE]];
    parts.forEach(function (part) {
      var keys = part[1].filter(function (k) { return mine[k]; });
      if (!keys.length) return;
      var section = el("div", "section");
      keys.forEach(function (k) { add(section, field(mine[k])); });
      page.push(el("div", "head", part[0]), section);
    });
    if (mine.deadline_offsets) page.push(el("div", "head", "СРОКИ: НАПОМИНАТЬ ЗА"), offsets());
    var level = LEVEL.filter(function (k) { return mine[k]; });
    if (level.length) {  // the level of a deed: a guest has these without deadline_offsets
      var important = el("div", "section");
      level.forEach(function (k) { add(important, field(mine[k])); });
      page.push(el("div", "head", "ВАЖНЫЕ ДЕЛА"), important);
    }
    Object.keys(mine).forEach(function (k) {  // a time key the copy does not name yet: its registry title
      if (!TIME[k] && k !== "deadline_offsets") page.push(add(el("div", "section"), field(mine[k])));
    });
    app.replaceChildren.apply(app, page);
    window.scrollTo(0, 0);
  }

  function field(f) {
    var all = state.screen === "all";
    var lists = state.screen === "sport" || state.screen === "markets";
    var words = all ? [f.title, ""] : state.screen === "study" ? STUDY[f.key] || [f.title, ""] :
      lists ? SPORT[f.key] || [f.title, ""] : TIME[f.key] || [f.title, ""];
    if (state.screen === "time" && !state.me.owner && words[2]) words = [words[0], words[2]];
    var value = state.values[f.key];
    var err = el("div", "err");
    if (state.notes[f.key]) { err.textContent = state.notes[f.key]; err.classList.add("warn"); }  // the key's hook
    var control = controlOf(f, value, function (v, input) { save(f.key, v, input, err); });
    var pair = control.querySelectorAll && control.querySelectorAll('input[type="time"]').length === 2;
    var under = f.kind === "json" || f.kind === "days" || f.kind === "rows" || f.kind === "weekdays" ||
      !!(control.querySelector && control.querySelector(".days .week"));  // a schedule's seven chips + time
    var small = f.kind === "flag" || f.kind === "int" || f.kind === "time" || f.kind === "weekday";  // stays beside
    var roomy = control.tagName === "TEXTAREA" || (control.type === "text" && control.value.length > 12);  // under its title
    var r = row(words[0], all ? null : words[1], control, under ? "wrap" : pair ? "pair" : small ? "ctl" : roomy ? "long" : "");
    var label = r.querySelector(".label");
    if (all && f.title !== f.key) label.appendChild(el("div", "sub key", f.key));
    label.appendChild(err);
    if (f.kind === "days") add(r, el("div", "full", null));
    if (f.kind === "days") r.lastChild.appendChild(chipsOf(f.key, function (v) { save(f.key, v, null, err); }));
    if (f.kind === "rows") add(r, rowsOf(f, value, err));
    if (f.kind === "weekdays") add(r, weekdaysOf(f, value, err));
    if (f.kind === "json") {  // folded: the row's «N пар ›» opens the text
      var box = jsonBox(f, value, err);
      box.hidden = true;
      r.classList.add("go");
      r.addEventListener("click", function (e) { if (!box.contains(e.target)) box.hidden = !box.hidden; });
      add(r, box);
    }
    return r;
  }

  function input(type, value, onChange, hint) {
    var i = el("input");
    i.type = type;
    i.value = value === null || value === undefined ? "" : value;
    if (hint) i.placeholder = hint;
    if (type === "text") {  // as wide as what it holds, 3 to 12 signs; CSS cuts a longer one with «…»
      var fit = function () { i.style.setProperty("--signs", Math.max(3, Math.min(12, (i.value || hint || "").length))); };
      i.addEventListener("input", fit);
      fit();
    }
    i.addEventListener("change", function () { onChange(i.value, i); });
    return i;
  }

  function controlOf(f, value, save) {
    var m;
    if (f.kind === "flag") {
      var box = el("input", "toggle");
      box.type = "checkbox";
      box.checked = !!value;
      box.addEventListener("change", function () { save(box.checked, box); });
      return box;
    }
    if (f.kind === "time") return input("time", value, save);
    if (f.kind === "hours" && (m = /^(\d{1,2}:\d{2})-(\d{1,2}:\d{2})$/.exec(value || ""))) {
      var a = input("time", m[1], both), b = input("time", m[2], both);
      function both(_, from) { save(a.value + "-" + b.value, from); }
      return add(el("div"), a, el("span", "dash", "–"), b);
    }
    if (f.kind === "schedule" && (m = /^([a-z]{3}(?:,[a-z]{3})*) (\d{1,2}:\d{2})$/.exec(value || ""))) {
      var on = m[1].split(","), at = input("time", m[2], whole);
      function whole(_, from) { save(on.join(",") + " " + at.value, from); }
      if (on.length === 1) {
        var day = el("select");
        DAYS.forEach(function (d) { var o = el("option", null, d[1]); o.value = d[0]; add(day, o); });
        day.value = on[0];
        day.addEventListener("change", function () { on = [day.value]; whole(null, day); });
        return add(el("div"), day, el("span", null, " "), at);
      }
      var picks = el("div", "week");  // several days («mon,thu»): a chip each, the week's order
      DAYS.forEach(function (d) {
        var chip = el("button", "chip" + (on.indexOf(d[0]) >= 0 ? " on" : ""), d[1]);
        chip.addEventListener("click", function () {
          var next = DAYS.map(function (x) { return x[0]; }).filter(function (x) {
            return x === d[0] ? on.indexOf(x) < 0 : on.indexOf(x) >= 0;
          });
          if (next.length) { on = next; whole(null, chip); }
        });
        add(picks, chip);
      });
      return add(el("div", "days"), picks, at);
    }
    if (f.kind === "weekday") {  // one day of the week or none (lab_day, itmo_day): never `tue` on the screen
      var pick = el("select"), none = el("option", null, "не задан");
      none.value = "";
      add(pick, none);
      DAYS.forEach(function (d) { var o = el("option", null, d[1]); o.value = d[0]; add(pick, o); });
      pick.value = (DAYS.filter(function (d) { return d[0] === value || d[1] === value; })[0] || [""])[0];
      pick.addEventListener("change", function () { save(pick.value, pick); });
      return pick;
    }
    if (f.kind === "int" && Math.abs(value) > 999) {  // a number over 999 is a field, «40 000», not a stepper
      var big = input("text", grouped(value), function (text, from) {
        var digits = text.replace(/\s/g, "");
        save(/^\d+$/.test(digits) ? Number(digits) : text, from);  // not a number: the key's rule says why
      });
      big.inputMode = "numeric";
      return big;
    }
    if (f.kind === "int") {
      var n = el("span", null, value);
      var step = function (d) { return function () { save(Number(value) + d, null); }; };
      var minus = el("button", null, "−"), plus = el("button", null, "+");
      minus.addEventListener("click", step(-1));
      plus.addEventListener("click", step(1));
      return add(el("div", "stepper"), minus, n, plus);
    }
    if (f.kind === "json") {
      var size = Array.isArray(value) ? value.length : Object.keys(value || {}).length;
      return el("span", "value", size + " " + (f.key === "classes" ? many(size, ["пара", "пары", "пар"]) : "шт.") + " ›");
    }
    if (f.kind === "days" || f.kind === "weekdays") return el("span");  // its chips come under the row (field)
    if (f.kind === "rows") return el("span");  // its entries and «добавить» come under the row (rowsOf)
    if (f.kind === "list" || f.kind === "text") return plain(value, save);
    return plain(value, save);  // a time, hours or schedule he keeps in another form
  }

  function plain(value, save) {
    if (!Array.isArray(value)) return input("text", value, save, "пусто");  // an empty field is seen
    // A list is shown joined and sent back as a list, never as text: a rule that splits a string on «;» (myitmo_hide)
    // would keep «a, b» as one item. Items holding a comma use «;» between them.
    var semi = value.some(function (x) { return String(x).indexOf(",") >= 0; });
    var joined = value.join(semi ? "; " : ", "), box;
    if (joined.length > 12) {  // a long list wraps under its title and is read whole, not cut with «…»
      box = el("textarea", "line full");  // .full: under the row, as the chips and the rows are
      box.value = joined;
      box.rows = 2;  // where the field does not size itself by its text
      box.addEventListener("change", function () { put(box.value, box); });
      return box;
    }
    function put(text, from) {
      if (text.trim().toLowerCase() === "off") return save("off", from);  // «off» clears a list, as in chat; the server maps it to []
      var sep = text.indexOf(";") >= 0 ? ";" : ",";
      save(text.split(sep).map(function (x) { return x.trim(); }).filter(Boolean), from);
    }
    return input("text", joined, put, "пусто");
  }

  function jsonBox(f, value, err) {  // a record list or object, as in /settings: text in, the server's rule decides
    var area = el("textarea", "json");
    area.value = JSON.stringify(value, null, 2);
    area.rows = Math.min(14, area.value.split("\n").length + 1);
    area.spellcheck = false;
    area.addEventListener("change", function () { save(f.key, area.value, area, err); });
    var hint = f.key === "classes" ? "JSON-список: key, title, day, start, end, every" : "JSON";
    return add(el("div", "full"), area, el("div", "sub", hint));
  }

  // A list of records, a row each: ✕ takes one out, «добавить» puts one in; each is one change
  // of the whole key through its rule. text — a string; team — «Имя: id», sent as typed for the rule to parse;
  // link — «пара → ссылка» of an object.
  function rowsOf(f, value, err) {
    var link = f.row === "link";
    var items = link ? Object.keys(value || {}) : (Array.isArray(value) ? value : []);
    var text = function (x) {
      if (link) return x + " → " + value[x];
      if (f.row === "team" && x && typeof x === "object") return x.id == null ? x.name : x.name + ": " + x.id;
      return String(x);
    };
    var box = el("div", "full rows");
    items.forEach(function (x, i) {
      var cross = el("button", "x", "✕");
      cross.setAttribute("aria-label", "убрать");
      cross.addEventListener("click", function () {
        if (link) {
          var rest = {};
          items.forEach(function (k) { if (k !== x) rest[k] = value[k]; });
          return save(f.key, rest, null, err);
        }
        save(f.key, items.filter(function (_, j) { return j !== i; }), null, err);
      });
      add(box, add(el("div", "entry"), el("span", null, text(x)), cross));
    });
    var first = input("text", "", put), second = link ? input("text", "", put) : null;
    first.placeholder = link ? "пара (вид)" : f.row === "team" ? "Арсенал или Имя: id" : "добавить";
    first.dataset.keep = "1";  // refused: what he typed stays (restore)
    if (second) { second.placeholder = "ссылка"; second.dataset.keep = "1"; }
    function put(_, from) {
      var typed = first.value.trim();
      if (!typed || (second && !second.value.trim())) return;
      if (link) {
        var next = {};
        items.forEach(function (k) { next[k] = value[k]; });
        next[typed] = second.value.trim();
        return save(f.key, next, from, err);
      }
      save(f.key, items.concat([typed]), from, err);
    }
    return add(box, add(el("div", "entry add"), first, second));
  }

  function weekdaysOf(f, value, err) {  // gym days: a chip a day, the week's order
    var on = Array.isArray(value) ? value : [];
    var box = el("div", "full chips week");
    DAYS.forEach(function (d) {
      var chip = el("button", "chip" + (on.indexOf(d[0]) >= 0 ? " on" : ""), d[1]);
      chip.addEventListener("click", function () {
        save(f.key, DAYS.map(function (x) { return x[0]; }).filter(function (x) {
          return x === d[0] ? on.indexOf(x) < 0 : on.indexOf(x) >= 0;
        }), null, err);
      });
      add(box, chip);
    });
    return box;
  }

  function chipsOf(key, onPick) {  // days before a deadline: a chip each, on or off
    var on = state.values[key] || [];
    var all = OFFSETS.concat(on.filter(function (d) { return OFFSETS.indexOf(d) < 0; }));
    all.sort(function (a, b) { return b - a; });
    var box = el("div", "chips");
    all.forEach(function (d) {
      var chip = el("button", "chip" + (on.indexOf(d) >= 0 ? " on" : ""), d === 0 ? "в день" : d);
      chip.addEventListener("click", function () {
        var next = on.indexOf(d) >= 0 ? on.filter(function (x) { return x !== d; }) : on.concat([d]);
        next.sort(function (a, b) { return b - a; });
        onPick(next.length ? next : "off");
      });
      add(box, chip);
    });
    return box;
  }

  function offsets() {
    return add(el("div", "section"), chipsOf("deadline_offsets", function (v) { save("deadline_offsets", v, null, null); }));
  }

  // --- «Все настройки» (the owner's): every editable key by its form, grouped by feature -----------------------------

  function allScreen() {
    state.screen = "all";
    if (tg) tg.BackButton.show();
    var search = el("input", "search");
    search.type = "search";
    search.placeholder = "Поиск: ключ или слово";
    search.value = state.query;
    search.addEventListener("input", function () { state.query = search.value; renderList(); });
    app.replaceChildren(el("h1", null, "Все настройки"), search,
      el("p", "under", "Как /settings: проверка та же, /undo отменяет."), el("div", null, null));
    window.scrollTo(0, 0);
    renderList();
  }

  function renderList() {
    var list = app.lastChild, q = state.query.trim().toLowerCase(), groups = {};
    state.fields.forEach(function (f) {
      var hay = [f.key, f.title, f.doc, f.group, (TIME[f.key] || []).join(" ")].join(" ").toLowerCase();
      if (!q || hay.indexOf(q) >= 0) (groups[f.group] = groups[f.group] || []).push(f);
    });
    var names = Object.keys(groups).sort(function (a, b) {
      return (a === "Основное" ? "" : a).localeCompare(b === "Основное" ? "" : b, "ru");
    });
    var parts = [];
    names.forEach(function (name) {
      var section = el("div", "section");
      groups[name].forEach(function (f) { add(section, field(f)); });
      parts.push(el("div", "head", name), section);
    });
    if (!parts.length) parts.push(el("p", "under", "ничего не нашёл"));
    list.replaceChildren.apply(list, parts);
  }

  function rerender() {
    if (state.screen === "all") renderList();
    else if (state.screen === "time") timeScreen();
    else if (state.screen === "memory") memoryScreen();
    else if (state.screen === "routines") routinesScreen();
    else if (state.screen === "study") studyScreen();
    else if (state.screen === "gym") gymScreen();
    else if (state.screen === "sport") sportScreen();
    else if (state.screen === "markets") marketsScreen();
    else if (state.screen === "people") peopleScreen();
    else if (state.screen === "tone") toneScreen();
  }

  // --- saving, the toast and «Отменить» ---------------------------------------------------------------------------

  function save(key, value, inputEl, err) {
    api("/api/settings", { key: key, value: value }).then(function (res) {
      if (!res.ok) {
        if (err) { err.textContent = res.data.error || "Не сохранил"; err.classList.remove("warn"); }
        restore(inputEl, key);
        if (!err) say(res.data.error || "Не сохранил");
        return;
      }
      state.values[key] = res.data.value;
      state.notes[key] = (res.data.notes || []).join(" · ");
      rerender();
      var f = state.fields.filter(function (x) { return x.key === key; })[0];
      var words = ((state.screen === "time" || state.screen === "tone") && TIME[key]) || (state.screen === "study" && STUDY[key]) ||
        ((state.screen === "sport" || state.screen === "markets") && SPORT[key]) || [f ? f.title : key];
      say(((state.screen !== "time" && words[2]) || words[0]) + " → " + shown(key, res.data.value) + ", сохранено", undo);
    }).catch(function () {
      // no answer: the server kept the old value, so the control goes back to it (rerender would wipe the message)
      if (err) { err.textContent = "Нет связи, не сохранил"; err.classList.remove("warn"); } else say("Нет связи, не сохранил");
      restore(inputEl, key);
    });
  }

  // the control goes back to what the server holds; a time pair or a «days time» schedule gets its half
  function restore(inputEl, key) {
    if (!inputEl) return;
    var old = state.values[key];
    inputEl.classList.add("bad");
    if (inputEl.dataset.keep) return;  // a row's «добавить»: what he typed stays, the error under it says why
    if (inputEl.type === "checkbox") { inputEl.checked = !!old; return; }
    var text = Array.isArray(old) ? old.join(", ") : old == null ? "" : typeof old === "number" ? grouped(old) : String(old);
    var times = inputEl.type === "time" && inputEl.parentNode ? inputEl.parentNode.querySelectorAll('input[type="time"]') : [];
    var pair = /^(\d{1,2}:\d{2})-(\d{1,2}:\d{2})$/.exec(text);
    if (times.length === 2 && pair) { times[0].value = pair[1]; times[1].value = pair[2]; return; }
    inputEl.value = inputEl.type === "time" ? text.split(" ").pop() : text;
  }

  function undo() {
    api("/api/undo", {}).then(function (res) {
      if (!res.ok) return;
      state.notes = {};
      return reload().then(function () {
        rerender();
        var stale = res.data.stale || [], kept = res.data.kept || [];
        say(kept.length ? "Не откатил: дело уже поменяли" : stale.length ? "Не откатил: ключ уже поменяли" : "Отменено");
      });
    }).catch(function () { say("Нет связи, не отменил"); });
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
    // no answer at all is no card, not a lost screen (t3b-2)
    var today = api("/api/today").catch(function (e) {
      if (e && e.message === "stop") throw e;  // a 401 is the whole page's
      console.warn("/api/today: no answer");
      return null;
    });
    var calendar = state.me.owner ? Promise.resolve(null) :  // his calendar is iCloud's: no row, no question
      api(CALENDAR).catch(function (e) { if (e && e.message === "stop") throw e; return null; });
    return Promise.all([api("/api/schema"), api("/api/settings"), api("/api/access"), api(ROUTINES), today,
      calendar]).then(function (r) {
      state.fields = r[0].data.fields || [];
      state.values = r[1].data.values || {};
      state.access = r[2].data;
      state.routines = r[3].ok ? r[3].data.routines || [] : null;  // null: this instance has none (a 404), no row
      state.today = r[4] && r[4].ok && r[4].data.day ? r[4].data : null;  // null: no answer, the screen without it
      state.calendar = r[5] && r[5].ok ? r[5].data : null;  // null: no mycal here (a 404) or no answer, no row
      var t = state.today;
      if (t && !state.me.owner && !t.next && !(t.rest || []).length) state.today = null;  // a guest's empty day: no card
      if (r[4] && !r[4].ok) console.warn("/api/today: " + r[4].status);
    });
  }

  // The splash is the page's and CSS shows it after 300 ms; the first screen (or the line of a refusal)
  // takes it away: at once if it has not shown yet, else with a 200 ms fade (none for reduced motion, by CSS)
  function unveil() {
    var splash = document.getElementById("splash");
    unveiled = true;
    header("secondary_bg_color");  // an ordinary screen's header is the theme's
    if (!splash) return;
    if (getComputedStyle(splash).opacity === "0") return splash.remove();
    splash.classList.add("out");
    setTimeout(function () { splash.remove(); }, 200);
  }

  // --- the door: a signed person who is not in yet. /api/me refused
  // him; from here the page asks the status only, and the owner's name is that signed answer's, never the link's.
  // «Вход»: a step's title, the line over its button, the button
  var WELCOME = ["Кидай дела — разложу по дням", "", "Дальше"];
  var DOOR = {
    pending: ["Заявка ушла", "Пустит {owner} — напишу в чат", "Обновить"],
    let_in: ["Тебя пустили", "", "Согласен"],  // with the consent's text, consent()
    none: ["Вход по заявке", "Напиши боту /start, чтобы попросить доступ", "В чат"],  // no request, refused, banned
    closed: ["Вход по заявке", "Сейчас заявки не принимаются", "В чат"],
    lost: ["Не загрузилось", "", "Повторить"]
  };
  var POLL = 30000, POLLS = 10, GAP = 2100;  // a look every 30 s, ten at most; the server takes one call in 2 s
  var door = { got: null, at: 0, polls: 0, timer: null };

  function status() {
    door.at = Date.now();
    return api("/api/status").then(function (res) {
      door.at = Date.now();  // the server counts its 2 s from when the look reached it: no later than this answer
      if (res.ok) door.got = res.data;
      return res;
    });
  }

  // The splash's scene with words: its sign in its place; the title, the line and the button at the bottom, on the
  // page's colour. `turn`: a step his tap took comes in; the open and a look by the clock do not move
  // `text`, `more`: the consent's words over the button and its «Подробнее» under it
  function hero(words, said, act, turn, text, more) {
    var sign = add(el("div", "sign"), el("i"), el("i"), el("i")), button = el("button", null, words[2]);
    var line = [said, words[1]].filter(Boolean).join(". ");
    sign.setAttribute("aria-hidden", "true");
    button.addEventListener("click", act);
    app.replaceChildren(add(el("div", "hero" + (turn ? " turn" : "")), sign,
      add(el("div", "sheet"), el("h1", null, words[0]), line ? el("p", "note", line) : null, text ? (typeof text === "string" ? rich(text) : text) : null,
        button, more)));
  }

  // The chat's text as the chat shows it: its lines, a <b>word</b> as an element; nothing is parsed as markup
  function rich(text) {
    var p = el("p", "consent");
    text.split(/<b>(.*?)<\/b>/).forEach(function (part, i) {
      if (part) p.appendChild(i % 2 ? el("b", null, part) : document.createTextNode(part));
    });
    return p;
  }

  // The short terms as lines — the status's head and points (the chat's CONSENT is glued from the same parts);
  // the chat's intro and tail are not shown: the title says it, the button is under it
  function terms(t) {
    var box = el("div", "consent terms");
    box.appendChild(el("p", "lead", t.head));
    t.points.forEach(function (point) { box.appendChild(el("p", null, point)); });
    return box;
  }

  // The consent in the app — the terms from the signed status (no copy here); «Подробнее» turns the short
  // lines into the chat's full text, «Согласен» stays under either
  function consent(full, said, turn) {
    var more = full ? null : el("button", "quiet", "Подробнее");
    if (more) more.addEventListener("click", function () { consent(true, "", true); });
    hero(DOOR.let_in, said, function () { agree(full); }, turn, full ? door.got.consent_full : terms(door.got.terms), more);
  }

  // The chat's «Согласен» itself (POST /api/consent): both buttons grey until the answer, after the server's 2 s
  function agree(full) {
    app.querySelectorAll(".hero button").forEach(function (b) { b.disabled = true; });
    setTimeout(function () {
      api("/api/consent", { yes: true }).then(function (res) {
        door.at = Date.now();
        if (res.ok && res.data.status === "in") {
          if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
          return start();
        }
        if (res.status === 403) return ask(true);  // no longer let in: whatever the status says now
        consent(full, res.status === 429 ? "Слишком часто, подожди немного" : "Нет связи");
      }).catch(function (e) { if (!e || e.message !== "stop") consent(full, "Нет связи"); });
    }, Math.max(0, GAP - (Date.now() - door.at)));
  }

  function step(said, turn) {
    var got = door.got || { status: "lost" }, words = DOOR[got.status] || DOOR.lost;
    clearTimeout(door.timer);
    if (got.status === "let_in" && got.terms) return consent(false, said, turn);
    var chat = words[2] === "В чат";  // the chat is under the app: closing it is the way there
    hero([words[0], words[1].replace("{owner}", got.owner || "владелец"), words[2]], said,
      chat ? function () { if (tg) tg.close(); } : function () { ask(true); }, turn);
    if (got.status !== "pending" || door.polls >= POLLS) return;
    door.timer = setTimeout(function () { door.polls++; ask(false); }, POLL);
  }

  // «Обновить» greys until the answer and waits out the server's 2 s; the clock's look says nothing
  function ask(byHand) {
    var was = door.got && door.got.status, button = app.querySelector(".hero button");
    clearTimeout(door.timer);
    if (byHand && button) button.disabled = true;
    setTimeout(function () {
      status().then(function (res) {
        if (res.ok && res.data.status === "in") return start();
        var same = res.ok && res.data.status === was;
        var said = res.status === 429 ? "Слишком часто, подожди немного" : !res.ok ? "Нет связи" : "";
        step(byHand ? said || (same ? "Пока без ответа" : "") : "", byHand && res.ok && !same);
      }).catch(function (e) { if (!e || e.message !== "stop") step(byHand ? "Нет связи" : ""); });
    }, byHand ? Math.max(0, GAP - (Date.now() - door.at)) : 0);
  }

  function knock() {
    return status().then(function (res) {
      if (res.ok && res.data.status === "in") return boot();  // agreed a moment ago; door.got keeps it to one knock
      hero(WELCOME, "", function () { return door.got ? step("", true) : ask(true); });  // no answer yet: ask now
    });
  }

  // --- «Твоё утро»: one screen in place of the questions after
  // «Согласен» — an example of his morning and the three things that change it, each seen in the example at once.
  // Nothing is written until «Готово»: POST /api/setup writes all of it and ends the setup.
  var HOURS = ["08:00", "09:00", "10:00"];
  var EXAMPLE = [["Сегодня", "• 12:00 созвон с командой"], ["Дедлайны", "• сдать отчёт — завтра"]];
  // under the example: with the markets on a morning comes every day, even with no deeds; off, it may not come
  var QUIET = "Дела здесь для примера — твои появятся, когда кинешь их в чат. В день без дел и сроков не пишу.";
  var DAILY = "Дела здесь для примера — твои появятся, когда кинешь их в чат. В день без дел пришлю только курсы.";
  var SILENT = "📈 Рынки: доллар, биткоин, эфир";  // the sources gave no block: the same in words
  var tune = { got: null, time: "", name: "", markets: false, busy: false };

  function haptic(kind, how) {
    var h = tg && tg.HapticFeedback;
    if (h && h[kind]) h[kind](how);
  }

  function hhmm(t) { return t.replace(/^0/, ""); }  // «8:00», as the screen says a time

  // A block of the chat's message: its bold word and the lines under it
  function block(title, lines) {
    var p = add(el("p"), el("b", null, title));
    if (lines) p.appendChild(document.createTextNode("\n" + lines));
    return p;
  }

  // The example as it stands now: the time in its caption, the name in its first line, the markets as its last block
  function sample(box, cap) {
    var got = tune.got, name = tune.name.trim().replace(/\s+/g, " ");
    var parts = [block("☀️ " + (name ? name + ", план" : "План") + " на " + got.day)];
    EXAMPLE.forEach(function (b) { parts.push(block(b[0], b[1])); });
    if (tune.markets) parts.push(got.block.length ? block("📈 Рынки", got.block.join("\n")) : el("p", null, SILENT));
    cap.textContent = "завтра в " + hhmm(tune.time);
    box.replaceChildren.apply(box, parts);
  }

  // `turn`: the screen comes in after his tap; the open does not move
  function morning(turn) {
    var got = tune.got, cap = el("div", "head"), box = el("div", "section sample"), chips = el("div", "chips");
    var name = el("input"), lost = el("p", "note"), done = el("button", null, "Готово"), under = el("p", "under");
    function honest() { under.textContent = tune.markets ? DAILY : QUIET; }
    state.screen = "setup";
    tune.busy = false;
    if (tg) tg.BackButton.hide();
    (HOURS.indexOf(tune.time) < 0 ? HOURS.concat(tune.time).sort() : HOURS).forEach(function (t) {
      var chip = el("button", "chip" + (t === tune.time ? " on" : ""), hhmm(t));
      chip.addEventListener("click", function () {
        haptic("selectionChanged");
        tune.time = t;
        chips.querySelectorAll(".chip").forEach(function (c) { c.classList.toggle("on", c === chip); });
        sample(box, cap);
      });
      chips.appendChild(chip);
    });
    name.type = "text";
    name.maxLength = 30;
    name.value = tune.name;
    name.placeholder = "без имени";
    name.addEventListener("input", function () { tune.name = name.value; sample(box, cap); });
    var page = [el("h1", null, "Твоё утро"),
      el("p", "note", "Раз в день пришлю в чат вот такое сообщение. Настрой под себя."), cap, box,
      under,
      el("div", "head", "ВО СКОЛЬКО"), add(el("div", "section"), chips),
      el("p", "under", "По Москве. Другое время — потом, в daylik → Время."),
      el("div", "head", "КАК ТЕБЯ ЗВАТЬ"), add(el("div", "section"), add(el("div", "row"), name)),
      el("p", "under", "Стоит в первой строке. Пусто — без имени.")];
    if (got.markets !== null) {  // null: this instance has no markets, no switch
      var toggle = el("input", "toggle");
      toggle.type = "checkbox";
      toggle.checked = tune.markets;
      toggle.addEventListener("change", function () {
        haptic("selectionChanged");
        tune.markets = toggle.checked;
        honest();
        sample(box, cap);
      });
      page.push(add(el("div", "section gap"), row("Курс доллара и крипты", null, toggle, "ctl")), el("p", "under",
        "Блок в утре: доллар, биткоин, эфир. Резкий скачок за день (крипта от " + pct(8) + ", биржа от " + pct(5) +
        ") — напишу отдельно, раз в день."));
    }
    // «Готово» greys until the answer (a double tap is one); a tap that got lost says so and the button works again
    function fail(text) {
      tune.busy = false;
      done.disabled = false;
      lost.textContent = text;
    }
    done.addEventListener("click", function () {
      if (tune.busy) return;
      tune.busy = true;
      done.disabled = true;
      lost.textContent = "";
      haptic("impactOccurred", "light");
      api("/api/setup", { time: tune.time, name: tune.name, markets: got.markets === null ? null : tune.markets }).then(function (res) {
        if (res.status === 409) return enter();  // ended in the chat meanwhile: the screens
        if (!res.ok) return fail(res.data.error || "Нет связи");
        state.me.wizard = false;
        haptic("notificationOccurred", "success");
        var said = "Утро в " + hhmm(tune.time) + (tune.markets ? ", с курсами" : "") + ". ";
        hero(["Готово", said + "Кинь в чат первое дело — покажу, как записал.", "В чат"], "", function () {
          haptic("impactOccurred", "light");
          return tg ? tg.close() : enter();  // the chat is under the app: closing it is the way there
        }, true);
      }).catch(function (e) { if (!e || e.message !== "stop") fail("Нет связи"); });
    });
    app.replaceChildren(add.apply(null, [el("div", "setup" + (turn ? " turn" : ""))].concat(page, lost, done)));
    honest();
    sample(box, cap);
    window.scrollTo(0, 0);
  }

  // What the screen starts from; no setup (ended in the chat meanwhile) or no answer: the screens, it is not a wall
  function look(turn) {
    return api("/api/setup").then(function (res) {
      if (!res.ok) return enter();
      tune.got = res.data;
      tune.time = res.data.time;
      tune.name = res.data.name;
      tune.markets = !!res.data.markets;
      morning(turn);
    });
  }

  // A link t.me/<bot>/<app>?startapp=admin opens the owner's «Админка» at once; anything else,
  // or a guest, the main screen as before. Telegram hands the word over as start_param.
  var startWord = (tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param) ||
    new URLSearchParams(location.hash.slice(1)).get("tgWebAppStartParam") || "";

  function enter() {
    return reload().then(main).then(function () {
      if (startWord === "admin" && state.me.owner) return peopleScreen();
    });
  }

  // --- the start: everybody's page asks who he is; the one /api/me refuses goes to the door

  function boot() {
    return api("/api/me").then(function (res) {
      if (res.status === 403 && !door.got) return knock();
      if (!res.ok) fatal(res.data.error || "нет доступа");
      state.me = res.data;
      return state.me.wizard ? look(!!door.got) : enter();  // through the door: his «Согласен» brought it
    });
  }

  function broke(e) {  // a page error: the console, and his log line on the server, where his /bug finds it
    console.error(e);
    var text = String(e && e.stack || e).slice(0, 300);
    api("/api/error", { error: text }).catch(function () {});  // nothing more to do if this is lost too
  }

  function start() {
    return boot().catch(function (e) {
      if (!e || e.message === "stop") return;
      var net = e.message === "net";
      if (!net) broke(e);  // the server answered: the page broke, its line must not blame it
      var retry = el("button", null, "Повторить");  // «Любой экран, не загрузился»
      retry.addEventListener("click", function () { retry.disabled = true; start(); });  // a double tap opens once
      var line = net ? "сервер не ответил" : state.me && state.me.owner ? "Не загрузилось. Причина — в журнале бота" :
        "Не загрузилось. Повторится — напиши боту /bug, причину приложу сам";
      app.replaceChildren(el("p", "note", line), add(el("div", "section"), add(el("div", "row"), retry)));
    }).then(unveil);
  }

  // The brand is a step deeper in Telegram's dark scheme (the system's only off Telegram);
  // the header is --brand-a while the splash stands (from its 300 ms), the theme's when a screen or «Не открылось» comes
  function scheme() {
    var dark = tg && tg.colorScheme ? tg.colorScheme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.scheme = dark ? "dark" : "light";
  }

  var branded = false;  // the splash stands and the header is --brand-a: a turned scheme recolours it
  var unveiled = false;  // a screen took the splash away: its late events must not brand the ready header

  function header(colour) {  // a colour of its own needs Bot API 6.9, the theme's key 6.1; "" is Telegram's error
    branded = colour[0] === "#";
    if (colour && tg && tg.isVersionAtLeast && tg.isVersionAtLeast(branded ? "6.9" : "6.1")) tg.setHeaderColor(colour);
  }

  function brand() {
    header(getComputedStyle(document.documentElement).getPropertyValue("--brand-a").trim());
  }

  scheme();
  document.getElementById("splash").addEventListener("animationstart", function (e) {
    if (unveiled) return;
    if (e.animationName === "splash-on") brand();
    if (e.animationName === "splash-off") header("secondary_bg_color");
  });
  if (tg) {
    tg.ready();
    tg.expand();
    tg.BackButton.onClick(main);
    if (tg.onEvent) tg.onEvent("themeChanged", function () { scheme(); if (branded) brand(); });
  }
  start();
})();

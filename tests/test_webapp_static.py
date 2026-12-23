"""The Mini App's page: one external script, server data never as HTML, colours
from the Telegram theme only, no MainButton, the agreed words of the screens."""

from __future__ import annotations

import re

import pytest

from planner.webapp.server import STATIC

PAGE = (STATIC / "index.html").read_text()
SCRIPT = (STATIC / "app.js").read_text()
GRAPH = (STATIC / "graph.js").read_text()  # the map of «Память»
STYLE = (STATIC / "app.css").read_text()


def test_the_only_external_script_is_telegrams():
    sources = re.findall(r"<script[^>]*\bsrc=\"([^\"]+)\"", PAGE)
    assert sources == ["https://telegram.org/js/telegram-web-app.js", "/static/graph.js", "/static/app.js"]
    assert re.findall(r"<link[^>]*\bhref=\"([^\"]+)\"", PAGE) == ["/static/app.css"]
    assert "<script>" not in PAGE and "style=" not in PAGE  # nothing inline: the CSP allows none
    assert "http" not in SCRIPT.replace("https://telegram.org", "") and "@import" not in STYLE
    assert "http" not in GRAPH.replace("http://www.w3.org/2000/svg", "")  # the SVG namespace is a name, not a load


@pytest.mark.parametrize("sink", ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                                  "new Function"])
def test_server_data_never_becomes_html(sink):
    assert sink not in SCRIPT and sink not in GRAPH


def test_no_main_button():
    assert "MainButton" not in SCRIPT  # every field saves itself on change
    assert "BackButton" in SCRIPT


BRAND = ("--brand-a", "--brand-b", "--brand-ink", "--on-brand", "--on-brand-soft")
BRAND_LITERAL = re.compile(rf"({'|'.join(BRAND)}):\s*(#[0-9a-f]{{6}}|rgba\(255, 255, 255, \.\d+\));")


def test_colours_come_from_the_theme_only():
    """No colour literal but the brand's five; each other alias of :root is a
    --tg-theme-* (its fallback a CSS system colour, for the dev server), and every colour property uses an alias or
    none."""
    assert sorted({m[0] for m in BRAND_LITERAL.findall(STYLE)}) == sorted(BRAND)
    style = BRAND_LITERAL.sub("", STYLE)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|\b(rgb|rgba|hsl|hsla)\(", style + SCRIPT + GRAPH)
    aliases = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", style))
    theme = {k: v for k, v in aliases.items() if v.startswith("var(--tg-theme-")}
    base = {*theme, *BRAND}
    assert aliases["--brand-grad"] == "linear-gradient(168deg, var(--brand-a) 0 35%, var(--brand-b) 100%)"
    for name, value in aliases.items():  # the rest are shades mixed from the theme's own, or one of them
        if name not in theme and name != "--brand-grad":
            name_ = r"var\((--[\w-]+)\)"
            shade = re.fullmatch(rf"color-mix\(in srgb, {name_} \d+%, {name_}\)|{name_}", value)
            assert shade and all(n in base for n in shade.groups() if n), (name, value)
    assert len(theme) == 12
    used = re.findall(r"(?:^|[\s;{])(?:color|background(?:-color)?|border(?:-top|-color)?)\s*:\s*([^;]+);", STYLE)
    for value in used:
        names = re.findall(r"var\((--[\w-]+)\)", value)
        assert all(n in aliases or n in BRAND for n in names), value
        assert names or value.strip() in {"transparent", "none", "0"}, value


def test_the_brand_is_the_splash_s_and_the_today_card_s_only():
    """The brand's colours paint the splash and the main
    screen's «Сегодня» card and «Ждёт тебя» of «Админка» — the one brand block a screen may have — and nothing
    else; every other screen a person reads and changes keeps the theme (the hero and the empty states take it in
    their own slices)."""
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", STYLE, flags=re.S))
    assert any(s.strip().startswith(".splash") and "var(--brand-grad)" in b for s, b in rules)
    assert any(s.strip() == ".today" and "var(--brand-grad)" in b for s, b in rules)
    assert any(s.strip() == ".waits" and "var(--brand-grad)" in b for s, b in rules)
    for selector, body in rules:
        if re.search(r":\s*[^;]*var\(--(brand|on-brand)", body):
            assert selector.strip().startswith((".splash", ":root", ".today", ".waits")), selector


@pytest.mark.parametrize("line", [
    "На сегодня ничего с датой", "Кинь дело в чат — запишу", "Сегодня больше ничего", "весь день",
    "Весь план — в summary ›", "просрочено: ", "уже было: ",
])
def test_today_card_texts_are_the_copy_s(line):
    assert line in SCRIPT


def test_the_page_is_called_daylik():
    assert "<title>daylik</title>" in PAGE


@pytest.mark.parametrize("line", [
    "Сохраняется сразу. Отменить — кнопкой под сохранением.",
    "Как это работает",
    "📝 Пиши в «бот» как другу — бот кладёт новое в план и показывает квитанцию",
    "⏰ Здесь — когда бот пишет утром и когда молчит",
    "↩️ Что-то не то — «Отменить» под сохранением или /undo в чате",
    "Понятно",
    "пока у всех по Москве",
    "Москва, UTC+3",
    "утренний план в «бот»",
    "напоминания о сроках, сразу после утра",
    "в них бот молчит, сообщения придут после",
    "СРОКИ: НАПОМИНАТЬ ЗА",
    "Отменить",
])
def test_screen_texts_are_the_mockups(line):
    assert line in SCRIPT


@pytest.mark.parametrize("line", [
    "Ключи моделей — в .env сервера", "Основная", "запасные: ", "Вызовы сегодня", "Токены",
    "Лимит на сегодня",
    "Кончился лимит — бот работает без модели: план, напоминания, утро и команды остаются, новость сохраняется "
    "пунктом как есть.",
])
def test_access_texts_are_the_mockups(line):
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)  # a long line is split over the source lines


def test_every_kind_has_a_control_in_the_page():  # a form field by kind
    from planner.settings import KINDS

    for kind in KINDS:
        assert f'f.kind === "{kind}"' in SCRIPT, kind


@pytest.mark.parametrize("line", [
    "Поиск: ключ или слово", "Как /settings: проверка та же, /undo отменяет.",
    "JSON-список: key, title, day, start, end, every",
])
def test_all_settings_texts_are_the_mockups(line):
    assert line in SCRIPT


def test_a_list_field_is_sent_as_a_list_not_as_text():
    """myitmo_hide splits a string on «;»: «a, b» sent as text would be one rule that hides nothing."""
    body = SCRIPT[SCRIPT.index("function plain("):]
    body = body[:body.index("\n  }\n") + 4]
    assert ".split(" in body and "save(text.split" in body


def test_off_in_a_list_field_clears_it():
    """In chat «off» clears a list setting; the server maps the string "off" to [], not the list ["off"]."""
    body = SCRIPT[SCRIPT.index("function plain("):]
    body = body[:body.index("\n  }\n") + 4]
    assert 'toLowerCase() === "off"' in body and 'save("off"' in body
    assert body.index('save("off"') < body.index("save(text.split")


def test_a_lost_connection_is_told_and_the_field_goes_back():
    """A fetch that fails (tunnel dropped, bot restarting) must not look saved: say so, restore the value."""
    body = SCRIPT[SCRIPT.index("function save("):SCRIPT.index("function say(")]
    assert "catch(function () {})" not in body
    assert '"Нет связи, не сохранил"' in body and '"Нет связи, не отменил"' in body  # a capital, no full stop


def test_a_page_that_never_loads_its_script_says_so_after_five_seconds():
    """The cached HTML with a dead server keeps «…» for ever; the CSP allows no inline script, so the hint is
    in the page and CSS (animation delay) reveals it."""
    assert "Не открылось. Закрой и попробуй ещё раз — или продолжай в чате." in PAGE
    assert re.search(r"animation:[^;]*\b5s\b", STYLE)


def test_a_refused_save_puts_the_control_back_to_the_saved_value():
    """The !res.ok branch and the no-answer branch share one way back (a time pair too, not one half)."""
    assert "function restore(" in SCRIPT
    refused = SCRIPT.split("if (!res.ok) {", 1)[1].split("return;", 1)[0]
    assert "restore(inputEl" in refused
    no_answer = SCRIPT.split(".catch(function () {\n      // no answer", 1)[1].split("function undo", 1)[0]
    assert "restore(inputEl" in no_answer


def test_two_time_fields_wrap_on_a_narrow_screen():
    """The pair of «Тихие часы» goes to a second row instead of squeezing the label (375/320 px);
    every row wraps so: what does not fit beside its title goes under it."""
    rule = re.search(r"\.row \{[^}]*\}", STYLE)
    assert rule and re.search(r"flex-wrap:\s*wrap", rule.group())
    assert '? "pair"' in SCRIPT and 'small ? "ctl"' in SCRIPT  # a pair may go under; a toggle, a stepper, a time stay


# --- rows and weekdays --------------------------------------------------------------------------------------------


def test_every_editable_key_has_a_control_by_its_kind():
    """The registry's kinds of every key, features included, each have a branch in controlOf."""
    from planner.features import load_features
    from planner.settings import REGISTRY, editable_keys, kind_of, register

    for feature in load_features():
        register(*feature.settings(), group=feature.title)
    for kind in {kind_of(REGISTRY[k]) for k in editable_keys()}:
        assert f'f.kind === "{kind}"' in SCRIPT, kind


def function(name: str) -> str:
    body = SCRIPT[SCRIPT.index(f"function {name}("):]
    return body[:body.index("\n  }\n") + 4]


def test_a_rows_field_has_a_cross_per_entry_and_an_add_field():
    body = function("rowsOf")
    assert '"✕"' in body and "save(" in body
    for row in ("link", "team"):  # text is the rest: a string a row
        assert f'f.row === "{row}"' in body, row


def test_a_refused_row_keeps_what_was_typed():
    """«добавить» refused by the rule: the error under the field, the typed text stays (restore knows the add field)."""
    assert "keep" in function("rowsOf")
    assert "keep" in function("restore")


def test_a_team_row_goes_as_its_text_for_the_rule_to_parse():
    """«Арсенал: 101» is sent as it is: the rule of sport_teams parses it and says what is wrong."""
    body = function("rowsOf")
    assert "items.concat([typed])" in body


def test_weekdays_are_chips_of_the_week():
    body = function("weekdaysOf")
    assert "DAYS" in body and "chip" in body


@pytest.mark.parametrize("line", [
    "🧠 Память", "пока пусто", "Память", "Забыть всё", "Забыть всё, что просил запомнить?",
    "Да, забыть", "Не надо", "Забыл: «", "Забыл всё", "Забыть это", "Нажми на тему — покажу, что в ней", "ещё ",
    "Вся карта",
    "Здесь будет карта того, что я о тебе знаю. Пока знаю мало: напиши «запомни: …»",
])
def test_memory_texts_are_the_mockups(line):
    """The agreed words are on the screen (a split source line is joined first)."""
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)


def test_memory_is_a_row_of_the_main_screen_not_a_soon_row():
    assert "Память — что бот о тебе помнит" not in SCRIPT
    assert '"/api/memory/graph"' in function("memoryScreen") and "memoryRow" in SCRIPT


def test_memory_screen_is_the_guide_the_map_and_wipe():
    """A guide, the map, a theme's points, «Забыть всё»; the list of facts with dates, the
    profile, the notes and «Что бот видит каждый раз» are off the screen."""
    body = function("drawMemory")
    assert "m.guide" in body and "MemoryMap.draw(" in body and "wipe()" in body
    for gone in ("sections", "profile", "sees", "fold(", "f.at", "«бот»", "Что бот видит"):
        assert gone not in SCRIPT[SCRIPT.index("// --- «Память»"):SCRIPT.index("function many(")], gone
    assert "m.looked" in body and "Никто" in body  # a guest's «Кто заглядывал», from the graph's answer


def test_a_point_is_forgotten_by_its_id_and_comes_back_by_undo():
    body = function("forgetPoint")
    assert "point: p.id" in body and "say(" in body and "undo" in body and "409" in body
    assert "p.forget" in function("pointsOf")  # only a fact-point has «Забыть это»


def test_the_map_is_svg_with_buttons_for_reading_and_keys():
    """SVG, a theme a real element with role=button and a name for a screen reader, keys work."""
    assert "createElementNS" in GRAPH and '"button"' in GRAPH and "aria-label" in GRAPH and "tabindex" in GRAPH
    assert '"Enter"' in GRAPH and '" "' in GRAPH and "textContent" in GRAPH
    assert "window.MemoryMap" in GRAPH


def test_telegram_s_back_from_a_theme_is_the_whole_map_first():
    """«Назад» from a theme in focus must not leave «Память». The back button's handler
    follows the focus (the start code hands it `main` once); the browser tests tap it."""
    body = function("focusOn")
    assert "BackButton.offClick(main)" in body and "BackButton.offClick(wholeMap)" in body
    assert "BackButton.onClick(id ? wholeMap : main)" in body
    memory = SCRIPT[SCRIPT.index("// --- «Память»"):SCRIPT.index("function many(")]
    assert not re.search(r"state\.focus = (?!id;)", memory)  # the focus changes through focusOn alone


def test_the_map_moves_in_200_ms_and_not_at_all_for_reduced_motion():
    """The motion rule of the map."""
    assert re.search(r"\.graph \.node\s*\{[^}]*transition:[^}]*0\.2s", STYLE)
    reduced = STYLE[STYLE.rindex("@media (prefers-reduced-motion: reduce)"):]
    assert re.search(r"\.graph \.node\s*\{[^}]*transition:\s*none", reduced)


def test_a_fact_is_a_filled_dot_and_a_noticed_one_a_ring():
    """Kinds differ by shape, not colour."""
    assert re.search(r"\.graph \.leaf\.noticed circle\s*\{[^}]*fill:\s*none", STYLE)
    assert re.search(r"\.graph \.leaf\.fact circle\s*\{[^}]*fill:\s*var\(", STYLE)


@pytest.mark.parametrize("line", [
    "📚 Учёба", "пары, ссылки, скрытое", "пары группы", "свои пары", "пар пока нет", "Учёба", "my.itmo", "Ссылки",
    "Своё",
    "Скрыть пары my.itmo", "все слова в названии, день недели", "Ссылки на пары", "пара (вид) → ссылка",
    "Скрыть по слову", "как /hide",
])
def test_study_texts_are_the_mockups(line):
    """The agreed words are on the screen (a split source line is joined first)."""
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)


def test_study_is_a_row_of_the_main_screen_shown_only_when_it_has_keys():
    assert "Учёба — скрыть пары" not in SCRIPT  # no longer a «Скоро» row
    assert '"/api/schema?screen=study"' in SCRIPT and "studyScreen" in SCRIPT
    body = function("studyRow")
    assert 'f.screen === "study"' in body  # an instance without the study feature has no such key: no row


def test_study_tells_the_owner_he_may_send_a_file_instead():
    """Study from files: one line over the forms; a guest (his files are read too)
    gets his own line, without the links he cannot set."""
    body = function("studyScreen")
    script = re.sub(r'"\s*\+\s*"', "", SCRIPT)
    hint = ("Не хочешь вбивать руками — кинь боту фото или PDF расписания, ссылок на пары или страницы курса: "
            "разложу сам и спрошу «Да»")
    guest = "Не хочешь вбивать руками — кинь боту фото или PDF расписания: разложу сам и спрошу «Да»"
    for line in (hint, guest):
        assert line in script
    assert "mine.class_links" in body and "mine.study_hide" in body and "FROM_FILE_GUEST" in body
    assert '"note"' in body


def test_study_sections_are_the_keys_of_the_screen_and_no_source_of_the_schedule():
    body = function("studyScreen")
    for key in ("myitmo_hide", "class_links", "study_hide", "lab_day"):
        assert key in SCRIPT[SCRIPT.index("var STUDY"):SCRIPT.index("function el(")], key
    assert "Источник расписания" not in SCRIPT and "field(" in body


@pytest.mark.parametrize("line", [
    "🏋️ Спорт", "📈 Рынки", "Спорт", "Зал", "Футбол", "Рынки",
    "по каким дням тренировки", "Время тренировки", "для тренировок без времени", "К дате", "цель, дата",
    "Матчи в сводке", "Лига чемпионов", "Команды", "Арсенал или Имя: id", "Горизонт, дней", "Время сводки матчей",
    "Рынки в утре", "Крипта", "Валюты", "Акции", "Порог, %", "Порог крипты, %", "Дивиденды",
    "футбол выключен",
])
def test_sport_and_money_texts_are_the_mockups(line):
    """The agreed words are on the screen (a split source line is joined first)."""
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)


def test_sport_and_money_is_a_row_of_the_main_screen_by_its_keys_not_a_soon_row():
    assert "Спорт и деньги — дни зала" not in SCRIPT  # no longer a «Скоро» row
    assert '"/api/schema?screen=sport"' in SCRIPT and '"/api/schema?screen=money"' in SCRIPT
    assert 'has("sport")' in function("sportRow") and "sportScreen" in function("sportRow")  # a guest has none: no row
    assert 'has("money")' in function("marketsRow") and "marketsScreen" in function("marketsRow")


def test_sport_and_markets_are_two_screens_of_the_keys():
    """«Спорт» is the gym and football, «Рынки» the money keys — a guest's screen too."""
    head = SCRIPT[SCRIPT.index("var SPORT_SECTIONS"):SCRIPT.index("var FOOTBALL")]
    cut = head.index("var MARKET_SECTIONS")
    assert "market" not in head[:cut] and "gym" not in head[cut:]
    assert "Спорт и деньги" not in SCRIPT and "marketsScreen" in function("rerender")
    for key in ("gym_days", "training_time", "gym_goal_date", "sport", "sport_ucl", "sport_teams", "sport_days",
                "sport_time", "markets_on", "market_morning", "market_crypto", "market_currencies", "market_shares",
                "market_alert_pct", "market_alert_crypto_pct", "dividends"):
        assert f'"{key}"' in head, key
    assert "ai_radar" not in SCRIPT  # only in «all settings»
    assert "sportScreen" in SCRIPT[SCRIPT.index("function rerender("):SCRIPT.index("function save(")]


def test_the_sport_screen_reloads_his_values_so_the_market_keys_he_opened_have_theirs():
    """«Рынки» on opens a guest's market keys; the page's first load must have values for them."""
    assert 'api("/api/settings")' in function("keysScreen") and "keysScreen" in function("marketsScreen")


def test_football_rows_are_grey_with_a_hint_while_football_is_off():
    body = function("keysScreen")
    assert "values.sport === false" in body and "off" in body
    assert re.search(r"\.row\.off\b[^{]*\{[^}]*opacity", STYLE)


def test_the_gym_toast_names_the_gym_not_the_days():
    body = function("save")
    assert "words[2]" in body and "SPORT[key]" in body


@pytest.mark.parametrize("line", [
    "🛠 Админка", "Админка", "Мест занято", "Токены сегодня", "в планере", "ещё не согласился",
    "ждёт решения", "токенов за месяц", "Пустить", "Отклонить", "Отозваны: ", "Заблокированы: ", " — /users",
    "Кроме тебя в планере никого. Заявка придёт карточкой в личку.",
    "Пустил: ", "Отклонил: ",
    "таблица доступа не загрузилась: перезапусти бота",
])
def test_people_texts_are_the_mockups(line):
    """The agreed words are on the screen (a split source line is joined first)."""
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)


@pytest.mark.parametrize("line", [
    "Ждёт тебя", " просится в планер", " модели за день", " упёрся в лимит сегодня", "Ещё: ", "Всё спокойно",
    "Заявок нет, отказов и лимитов сегодня не было", "Как пользуются", "активны за неделю", "модель за месяц",
    "токенов за месяц", "ошибок за неделю", "Чем пользуются · 30 дней", "PR ждут слияния: ", "Задачи",
    "влито за неделю", "в работе", "ждут слияния", "бэклог", "Выкат", "в очереди на ночь есть",
    "выкатов за неделю ", "Долг", "GitHub не подключён: GITHUB_CI_TOKEN и GITHUB_REPO в .env сервера",
])
def test_admin_texts_are_the_mockups(line):
    """«Админка»: its own words."""
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)


def test_a_startapp_link_opens_the_owners_admin_and_nothing_else():
    """t.me/<bot>/<app>?startapp=admin from the Mac: the owner lands on «Админка»; a guest stays on his main."""
    body = function("enter")
    assert 'startWord === "admin" && state.me.owner' in body and "peopleScreen()" in body
    assert "start_param" in SCRIPT and "tgWebAppStartParam" in SCRIPT


def test_people_is_the_owners_row_and_no_soon_section_is_left():
    # «Люди» was the last «Скоро» row («попробуй позже» is a file's failure)
    assert "SOON" not in SCRIPT and "позже" not in SCRIPT.replace("попробуй позже", "")
    body = function("main")
    assert "peopleRow()" in body[body.index("if (me.owner)"):]
    assert '"/api/people"' in SCRIPT and "peopleScreen" in function("rerender")


def test_a_decision_goes_by_uid_and_the_uid_is_never_drawn():
    body = function("decide")
    assert "uid: p.uid" in body and "action: action" in body
    assert re.findall(r"\.uid\b", SCRIPT) == [".uid"]  # only in the request's body, never in el(…)


def test_blocked_and_revoked_are_counts_and_the_rest_is_in_users():
    body = function("drawPeople")
    assert "p.revoked" in body and "p.blocked" in body
    for word in ("Отозвать", "Разблокировать", '"ban"', '"revoke"', '"wipe"', '"unblock"'):
        assert word not in body, word


def test_the_people_row_adds_the_waiting_count_only_when_there_is_one():
    body = function("peopleRow")
    assert "a.pending > 0" in body and '"ждёт", "ждут"' in body


@pytest.mark.parametrize("line", [
    "📝 Пиши боту в личку как в «Избранное» — дела, фото, дедлайны; он кладёт в план и показывает квитанцию",
    "⏰ Здесь — во сколько приходит утро и когда бот молчит",
    "📈 Рынки — тумблер ниже: курс и крипта строкой в утре",
    "↩️ Не то — «Отменить» под сохранением или /undo в чате",
    "Лимит на сегодня",
    "утренний план",
    "📈 Рынки",
    "курс и крипта строкой в утре",
])
def test_a_guests_texts_are_in_the_mockups_and_have_no_bot_topic(line):
    """A guest has no «бот» topic and no gym, football or broker screen."""
    assert line in SCRIPT


def test_a_guest_gets_his_own_card_footer_and_markets_row():
    assert "me.owner ? " in SCRIPT or "state.me.owner ?" in SCRIPT  # the texts are chosen by the field of /api/me
    assert "бета" not in SCRIPT.lower()


@pytest.mark.parametrize("line", [
    "Когда пишу", "Что знаю", "Откуда беру", "Кто здесь", "Служебное", "Твоё", "Не загрузилось", "Повторить",
    "Пар пока нет. Кинь боту фото или PDF расписания — поставлю сам и спрошу „Да“.",
])
def test_the_map_and_the_states_are_the_mockups(line):
    """The main screen's sections and a screen's states; its heads are upper-cased by CSS,
    as in the mockups."""
    assert line in SCRIPT


def test_the_model_lives_in_the_admin_screen_and_a_guest_keeps_his_limit():
    """«Модель и лимиты» is a section of «Админка», not of the main screen; a guest's main still
    has his limit, and the section draws nothing for anyone but the owner."""
    body = function("main")
    assert "accessRow" not in SCRIPT and "accessScreen" not in SCRIPT and "limit()" in body
    assert 'a.kind !== "owner"' in function("modelParts") and "modelParts(state.access)" in function("drawPeople")


@pytest.mark.parametrize("line", [
    "Модель", "Прод", "Бот молчал за неделю", "ни разу", "Ошибок за неделю", "Выкат не прошёл",
    "Согласились → первая запись → живы на 7-й день", "дней с делом ", "Отозвать", "Стереть",
    "Точно стереть сразу?", "Отозвал: ", "Стёр: ", "заблокировать и вернуть — /users",
])
def test_admin_slice_two_texts_are_the_copy_s(line):
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)


def test_wipe_asks_once_more_on_the_same_button():
    body = function("personActs")
    assert "wipe.dataset.sure" in body and 'decide(one, "wipe")' in body and 'decide(one, "revoke")' in body


def test_every_loaded_screen_goes_through_the_states():
    """The title and the grey rows at once, «Не загрузилось» with «Повторить» in the screen's place — no toast."""
    for name in ("studyScreen", "keysScreen", "peopleScreen", "memoryScreen"):
        assert "opened(" in function(name) and "say(" not in function(name), name
    assert re.search(r"\.row\.skel::before\s*\{[^}]*background", STYLE)
    assert "animation" not in STYLE[STYLE.index(".row.skel"):]


def test_the_splash_is_in_the_page_and_css_keeps_its_time():
    """The splash: the layer and its three lines are in the HTML, CSS shows them after
    300 ms and drops them at 5 s (no script needed), and stands still for prefers-reduced-motion."""
    assert re.search(r'<div id="splash" class="splash" aria-hidden="true">(<i></i>){3}</div>', PAGE)
    rule = re.search(r"\.splash\s*\{[^}]*\}", STYLE)
    assert rule and re.search(r"animation:[^;]*\b0?\.3s\b[^;]*\b5s\b", rule.group())
    assert "var(--tg-theme-button-color" in STYLE and "var(--tg-theme-bg-color" in STYLE
    still = STYLE.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert ".splash" in still
    assert 'getElementById("splash")' in SCRIPT


def test_the_splash_has_a_background_for_a_webview_without_color_mix():
    """An old WebView drops a `background` it cannot parse (color-mix), and the light lines would
    lie on the bare page. A plain gradient of the same two colours stands before it."""
    rule = re.search(r"\.splash\s*\{[^}]*\}", STYLE)
    assert rule
    backs = re.findall(r"background:\s*([^;]+);", rule.group())
    assert backs == ["var(--brand-grad)"], backs  # the brand's gradient mixes nothing
    grad = re.search(r"--brand-grad:\s*([^;]+);", STYLE)
    assert grad and "color-mix" not in grad.group(1)


def test_the_late_line_is_hidden_from_a_screen_reader_until_it_shows():
    rule = re.search(r"\.boot \.late\s*\{[^}]*\}", STYLE)
    assert rule and "visibility: hidden" in rule.group()
    assert re.search(r"@keyframes boot-on\s*\{[^}]*visibility: visible", STYLE)


# --- what the browser tests cannot reach ---------------------------------------------------------------


def test_a_schedule_of_several_days_is_found_by_the_class_its_chips_have():
    """The row's check asks for the class the chips' box has."""
    box = re.search(r'var picks = el\("div", "(\w+)"\)', SCRIPT)
    assert box and f'querySelector(".days .{box.group(1)}")' in function("field")


def test_a_webview_without_color_mix_keeps_readable_text_and_a_marked_chip():
    """Where color-mix is not understood the shades fall back to the theme's own colours, and the bare
    hint (2.8:1 on white) is not one of them; a chosen chip is filled, not marked by its frame alone."""
    old = STYLE.split("@supports not (color: color-mix(in srgb, red, blue)) {", 1)[1].split("\n}\n", 1)[0]
    fallback = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", old))
    assert fallback["--muted"] == fallback["--faint"] == "var(--text)"
    assert "var(--hint)" not in fallback.values()
    assert fallback["--tint"] == "var(--button)" and fallback["--tint-ink"] == "var(--button-text)"
    chip = re.search(r"\.chip\.on \{([^}]*)\}", STYLE)
    assert chip and "background: var(--tint)" in chip.group(1) and "color: var(--tint-ink)" in chip.group(1)


# --- «Учёба»: a schedule file --------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "Из файла", "Загрузить расписание", "фото, скрин или PDF", "фото или PDF расписания",
    "Прочитаю, проверю каждую строку и спрошу. Сам файл не храню",
    "Удобнее в чате — кинь файл боту: там возьму и сроки со страницы курса",
    "Удобнее в чате — кинь файл боту: разложу так же", "Пар пока нет",
    "Читаю файл", "Обычно до минуты. Можно закрыть — результат будет здесь",
    "Нашёл в файле", "Добавить ", "Ничего не добавлять", "Свои пары", "Убрал «", "Добавил ",
    " — пары в плане по неделям",
    "Ещё в файле ", " — их кинь в чат, там они уйдут в план", " — кинь его в чат",
    "Формат не читаю: нужно фото, PNG, JPEG или PDF", "Картинка больше 5 МБ: сделай скрин или сохрани в PDF",
    "Файл больше 10 МБ: сохрани нужные страницы отдельно", "Не прочитал файл",
    "Модель сейчас недоступна, попробуй позже", "На сегодня лимит чтения кончился, завтра прочитаю",
    "Сейчас читаю много файлов, попробуй через пару минут", "В файле не нашёл ни пар, ни ссылок",
    "Не дождался ответа, загрузи ещё раз", "Слишком часто, подожди немного", "Уже читаю файл", "Это уже решено",
    "Выбрать другой",
])
def test_the_file_s_words_are_the_copy_s(line):
    assert line in re.sub(r'"\s*\+\s*"', "", SCRIPT)


def test_the_file_goes_raw_from_one_plain_input_and_is_never_shown():
    """One file, no `multiple`, no `capture`; the body is the file itself under its own type; no preview — the
    CSP has no `blob:` and no `data:` — and the name goes nowhere."""
    block = SCRIPT[SCRIPT.index("function fileBlock("):SCRIPT.index("function studyRow(")]
    assert '"image/jpeg", "image/png", PDF' in SCRIPT and 'pick.type = "file"' in block
    for word in ("multiple", "capture", "createObjectURL", "FileReader", "FormData", ".name", "<img"):
        assert word not in block, word
    assert "api(FILE, f, f.type)" in block
    assert 'opts.body = type ? body : JSON.stringify(body)' in function("api")


def test_the_file_is_asked_about_gently_and_only_while_its_screen_is_open():
    body = function("poll")
    assert 'state.screen !== "study"' in body
    assert "setTimeout(poll, 2000)" in function("fileBlock") and "setInterval" not in SCRIPT


# --- «Все настройки» -----------------------------------------------------------------------------------------------


def test_a_weekday_and_a_big_number_have_their_controls():
    control = function("controlOf")
    assert 'f.kind === "weekday"' in control and "не задан" in control
    assert "> 999" in control and 'inputMode = "numeric"' in control  # «40 000» is a field, not a stepper
    assert "\\u00a0" in function("grouped")
    assert '"пусто"' in function("plain")  # an empty field is seen


# --- the door of a person who is not in yet --------------------------------------------------------------------

def door() -> str:
    return SCRIPT[SCRIPT.index("// --- the door"):SCRIPT.index("// --- «Твоё утро»")]


def morning() -> str:
    return SCRIPT[SCRIPT.index("// --- «Твоё утро»"):SCRIPT.index("// --- the start")]


def test_your_morning_asks_the_setup_only_and_puts_his_name_as_text():
    """The screen reads and writes /api/setup and nothing else; his name and the markets' lines go into the
    page as text nodes: a «<» in a name is a letter (the script has no HTML sink at all, the test above). The hand
    feels a choice, the button and the end."""
    body = morning()
    assert set(re.findall(r'"(/api/[^"]*)"', body)) == {"/api/setup"} and "fetch(" not in body
    assert "createTextNode" in function("block") and "textContent" in function("sample")
    assert body.count('api("/api/setup", {') == 1  # one write, «Готово»; a tap on a chip or the switch sends nothing
    for feel in ('haptic("selectionChanged")', 'haptic("impactOccurred", "light")',
                 'haptic("notificationOccurred", "success")'):
        assert feel in body, feel
    assert "/api/wizard" not in SCRIPT  # the questions one by one are the chat's now


@pytest.mark.parametrize("line", [
    "Твоё утро", "Раз в день пришлю в чат вот такое сообщение. Настрой под себя.", "завтра в ", "Сегодня",
    "• 12:00 созвон с командой", "Дедлайны", "• сдать отчёт — завтра", "📈 Рынки: доллар, биткоин, эфир",
    "Дела здесь для примера — твои появятся, когда кинешь их в чат. В день без дел и сроков не пишу.", "ВО СКОЛЬКО",
    "По Москве. Другое время — потом, в daylik → Время.", "КАК ТЕБЯ ЗВАТЬ", "без имени",
    "Стоит в первой строке. Пусто — без имени.", "Курс доллара и крипты",
    # with the switch on the morning comes every day; the caption names both jumps
    "В день без дел пришлю только курсы.",
    "Блок в утре: доллар, биткоин, эфир. Резкий скачок за день (крипта от ", "биржа от ",
    ") — напишу отдельно, раз в день.", "Готово",
    "Нет связи", ", с курсами", "Кинь в чат первое дело — покажу, как записал.", "В чат",
])
def test_your_morning_s_words_are_the_copy_s(line):
    assert line in morning()


@pytest.mark.parametrize("line", [
    "Кидай дела — разложу по дням", "Дальше", "Заявка ушла", "Пустит {owner} — напишу в чат", "Обновить",
    "Пока без ответа", "Слишком часто, подожди немного", "Тебя пустили", "Согласен", "Подробнее", "Нет связи",
    "В чат", "Вход по заявке",
    "Напиши боту /start, чтобы попросить доступ", "Сейчас заявки не принимаются", "Не загрузилось", "Повторить",
])
def test_the_door_s_words_are_the_copy_s(line):
    assert line in door()


def test_the_door_asks_the_status_and_nothing_else():
    """Before the consent a person's page reaches /api/status and, with his «Согласен», /api/consent only.
    /api/me is the one question everybody's page starts with; its 403 is how the page learns he is not in, and it
    sends him to the door."""
    assert set(re.findall(r'"(/api/[^"]*)"', door())) == {"/api/status", "/api/consent"}
    assert "fetch(" not in door()  # through api() only: the signed initData and nothing else goes with it
    boot = function("boot")
    assert 'api("/api/me")' in boot and "res.status === 403" in boot and "knock()" in boot
    assert set(re.findall(r'"(/api/[^"]*)"', boot)) == {"/api/me"}


def test_the_consent_is_the_chat_s_text_from_the_signed_status_and_agreeing_sends_yes_only():
    """No copy of the consent in the page — both texts are the status's (services/access CONSENT and
    CONSENT_FULL, as the chat sends them); their <b> becomes an element, nothing is ever parsed as markup. «Согласен»
    waits out the server's 2 s, sends {"yes": true} and answers the hand."""
    body = door()
    assert "got.consent_full" in body and "got.terms" in body
    for word in ("Твои дела", "Сервер", "Claude", "/forget", "innerHTML", "insertAdjacentHTML"):
        assert word not in body, word
    assert 'api("/api/consent", { yes: true })' in body and "GAP - (Date.now() - door.at)" in function("agree")
    assert 'notificationOccurred("success")' in function("agree")
    assert "createTextNode" in function("rich")
    assert re.search(r"\.hero \.consent\s*\{[^}]*white-space: pre-line", STYLE)  # the chat's lines as they are


def test_the_owner_s_name_is_the_signed_answer_s_never_the_link_s():
    assert "got.owner" in door()
    for source in ("location", "URLSearchParams", "initDataUnsafe", "referrer", "tgWebApp"):
        assert source not in door(), source


def test_the_hero_is_the_theme_s_gradient_with_the_splash_s_sign():
    """No colour of its own — the button's colour running into the page's, as the splash; a WebView without
    color-mix keeps the plain one. The sign is the splash's own rules, so it stands where the splash left it."""
    rule = re.search(r"\.hero\s*\{[^}]*\}", STYLE)
    assert rule
    backs = re.findall(r"background:\s*([^;]+);", rule.group())
    assert len(backs) == 2 and "color-mix" not in backs[0] and "color-mix" in backs[1], backs
    assert all("gradient" in b and "var(--button)" in b and "var(--page)" in b for b in backs)
    assert ".splash i, .sign i" in STYLE and re.search(r"\.sign i\s*\{[^}]*animation: none", STYLE)


def test_a_step_of_the_door_comes_in_150_ms_and_not_at_all_for_reduced_motion():
    assert re.search(r"\.hero\.turn[^{]*\{[^}]*animation: hero-in 0\.15s ease-out", STYLE)  # 200 ms at most
    still = STYLE.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert re.search(r"\.hero\.turn[^{]*\{[^}]*animation: none", still[:still.index("\n}\n")])


def test_a_page_error_is_reported_and_names_bug_to_a_guest():
    """A page that breaks (not the network) sends its error to /api/error, where the guest's /bug finds it, and
    tells him so; the network's «сервер не ответил» reports nothing (the server would not hear it either)."""
    start, broke = function("start"), function("broke")
    assert "if (!net) broke(e)" in start
    assert 'api("/api/error", { error: text })' in broke and ".catch(function () {})" in broke
    for line in ("Не загрузилось. Повторится — напиши боту /bug, причину приложу сам",
                 "Не загрузилось. Причина — в журнале бота"):
        assert line in start

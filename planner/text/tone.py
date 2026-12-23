"""The bot's tone: how the model's own texts sound, never what they say.

«спокойный» is the prompt as it was, byte for byte; «свой» and «дерзкий» add one paragraph at the end of the system
prompt (after everything that changes, so the cached prefix stays). Swearing is a separate switch, off by default,
and only with «свой» or «дерзкий». The group chat, parsing and code-drawn lines take no tone.
"""

from __future__ import annotations

from typing import Any

KEY, SWEAR = "tone", "tone_swear"
CALM, OWN, BOLD = "спокойный", "свой", "дерзкий"
LEVELS = (CALM, OWN, BOLD)
# the words he may write for a level → the stored one
_WORDS = {CALM: CALM, "calm": CALM, "нейтральный": CALM, "обычный": CALM,
          OWN: OWN, "own": OWN, "свойский": OWN, "дружеский": OWN,
          BOLD: BOLD, "bold": BOLD, "дерзко": BOLD, "жёсткий": BOLD, "жесткий": BOLD}

_STYLE = {
    OWN: "Тон: свой. Пиши как друг на «ты»: разговорно, коротко, без канцелярита; можно лёгкую шутку.",
    BOLD: "Тон: дерзкий. Пиши на «ты», прямо и с подколкой: можно поддеть за висящие и перенесённые дела, "
          "но без оскорблений и унижения.",
}
_SWEAR = "Мат можно, в меру и не в адрес человека."
# the line every non-calm paragraph ends with: the tone never changes facts, nor the texts of trust
_KEEP = ("Тон меняет только подачу: факты, даты, числа и список дел не меняй; не оскорбляй человека и третьих лиц; "
         "о здоровье, деньгах, доступе, данных и ошибках — спокойно и без шуток.")


def level_of(value: Any) -> str:
    """The stored level, or ValueError with the words he may use."""
    level = _WORDS.get(str(value or "").strip().lower())
    if level is None:
        raise ValueError("спокойный, свой или дерзкий")
    return level


def prompt_part(level: Any, swear: Any = False) -> str:
    """The paragraph to end a system prompt with: empty for «спокойный» (and for anything broken in his base)."""
    style = _STYLE.get(str(level or ""))
    if style is None:
        return ""
    return " ".join([style, *([_SWEAR] if swear is True else []), _KEEP])


async def part_of(kv: Any) -> str:
    """This person's paragraph from his own base."""
    return prompt_part(await kv.get(KEY), await kv.get(SWEAR))


# A few lines the code draws itself, a variant per level; «спокойный» is the old text word for word. Only lines
# with no facts in them: a receipt, a date or a list never changes with the tone
LINES = {
    "undo_none": {CALM: "Нечего откатывать.", OWN: "Откатывать нечего, всё на месте.",
                  BOLD: "Откатывать нечего — ты ещё ничего не натворил."},
    "evening_todo": {CALM: "Задачи на сегодня — отметь, что сделано:", OWN: "Что из сегодняшнего успел? Отметь:",
                     BOLD: "Ну что, что из этого реально сделал? Отметь честно:"},
}


def line(key: str, level: Any) -> str:
    """The code's line in his tone; a broken level is «спокойный»."""
    variants = LINES[key]
    return variants.get(str(level or ""), variants[CALM])


async def said(kv: Any, key: str) -> str:
    return line(key, await kv.get(KEY))


def with_tone(system: str, part: str) -> str:
    return f"{system}\n\n{part}" if part else system

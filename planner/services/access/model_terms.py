"""The consent's words about the model: who reads a guest's texts in this copy of the bot (LLM_ORDER and the keys), and
that provider's terms only where they are known here. {model} is the short sentence, {model_full} the one under
«Подробнее»; the rest of the consent stands in the package itself."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.llm.base import LLM

NAMES = {
    "anthropic": "Claude (Anthropic, США)",
    "gateway": "Claude через сервер, который выбрал {owner}",  # ANTHROPIC_BASE_URL: Anthropic's terms are not all of it
    "gigachat": "GigaChat (Сбер)",
    "openai": "модель на сервере, который выбрал {owner}",
}
NONE = "Языковая модель не подключена."
UNKNOWN = "Сколько их там хранят и учат ли на них модели, бот не знает."


def readers(llm: LLM) -> list[str]:
    """The providers of this copy in their order; Claude behind another address is «gateway»."""
    return ["gateway" if name == "anthropic" and getattr(llm.providers[name], "base_url", None) else name
            for name in llm.paid_order]


def _who(providers: Sequence[str]) -> str:
    return ", а при сбое — ".join(NAMES.get(name, name) for name in providers)


def _terms(providers: Sequence[str]) -> str:
    known = "Anthropic не учит на них модели и хранит до 30 дней. " if "anthropic" in providers else ""
    return f"{known}Про остальных: сколько хранят тексты и учат ли на них модели, бот не знает." if known else UNKNOWN


def short(providers: Sequence[str]) -> str:
    if not providers:
        return NONE
    if list(providers) == ["anthropic"]:
        return f"Тексты и фото разбирает {NAMES['anthropic']}: на них не учат модели, хранят до 30 дней."
    return f"Тексты и фото разбирает {_who(providers)}. {_terms(providers)}"


def full(providers: Sequence[str]) -> str:
    if not providers:
        return NONE
    if list(providers) == ["anthropic"]:
        return (f"Тексты, фото и файлы уходят в {NAMES['anthropic']} по его ключу: Anthropic не учит на них модели и "
                "хранит до 30 дней.")
    return f"Тексты, фото и файлы уходят в {_who(providers)}. {_terms(providers)}"


def fill(text: str, providers: Sequence[str]) -> str:
    return text.replace("{model}", short(providers)).replace("{model_full}", full(providers))

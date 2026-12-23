"""A provider without a model: the answers of `dayilik chat` offline, read from planner/demo/answers.json.

The answers are made up for the demo, in the shape the model gives. They go through the same facade, checks and guards
as a real answer, so what the terminal shows is the pipeline's work, not a script of the replies.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from planner.llm.base import LLMRequest, ProviderUnavailable

ANSWERS = Path(__file__).parent.parent / "demo" / "answers.json"
SAID = "Новое сообщение: "  # the last part of the chat model's request (services/assistant.build_content)
_LINE = re.compile(r"^\[(\d+)\] (.*)$", re.MULTILINE)  # a line of the parser's request (services/parse)
UNKNOWN = "Это демо без модели: понимаю только сообщения из списка в начале. Команды работают все: /help"
NOTHING = {"text": "", "refs": [], "action": "none", "action_arg": "", "tool": "none", "tool_query": "",
           "tool_topic": "", "tool_from": "", "tool_to": "", "capture": "no", "capture_topic": "", "capture_lines": ""}
PLAIN = {"type": "task", "date": None, "start_time": None, "end_date": None, "end_time": None, "topic_guess": "",
         "subject": None, "stage": None, "importance": None, "confidence": 0.9}


def load() -> list[dict[str, Any]]:
    return json.loads(ANSWERS.read_text(encoding="utf-8"))


def _same(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower().replace("ё", "е")))


class RecordedProvider:
    name = "recorded"
    paid = False

    def __init__(self) -> None:
        self.scenes = {_same(s["said"]): s for s in load()}

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        content = str(req.content)
        if req.task == "assistant":
            scene = self.scenes.get(_same(content.rpartition(SAID)[2]))
            return {**NOTHING, **(scene["assistant"] if scene else {"text": UNKNOWN})}
        if req.task == "parse":
            items = [{**PLAIN, "title": text, "segment": int(n), **line} for n, text in _LINE.findall(content)
                     for line in self.scenes.get(_same(text), {}).get("parse", [{}])]
            return {"items": items, "skipped": []}
        raise ProviderUnavailable(f"no recorded answer for {req.task}")

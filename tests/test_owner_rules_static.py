"""The owner's hard rules that the code's shape can keep, checked over the source.

- The bot pins only through the port (planner/tg.py) and only its plan message (features/board, bot_pins): never
  in the owner's group, where he pins his plan messages himself (tests/test_board_private.py keeps the «never his»).
- The sign-up sheets are only read: an HTTP call there is a GET, nothing writes to them.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLANNER = ROOT / "planner"

# aiogram: Message.pin / Chat.pin, Bot.pin_chat_message, the PinChatMessage method object, the Bot API's own name.
# «unpin…» are other names and do not count.
PIN_NAMES = {"pin", "pin_chat_message", "pinChatMessage", "PinChatMessage"}


def _sources(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _pins(tree: ast.AST) -> list[tuple[int, str]]:
    """(line, name) of every way to pin that the syntax shows: any attribute or name `pin`, `pin_chat_message`,
    `PinChatMessage` (a call, an import, a reference), `getattr(x, "pin")`, and the API's own name as a string.
    The old check was a regex over the method names and missed `await message.pin()`. A bare name or string "pin"
    is not a hit by itself: a local variable (services/pinned.py), the plan_source value (the owner's pack)."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in PIN_NAMES:
            found.append((node.lineno, node.attr))
        elif isinstance(node, ast.Name) and node.id in PIN_NAMES - {"pin"}:  # a variable `pin` is not a pinning
            found.append((node.lineno, node.id))
        elif isinstance(node, ast.ImportFrom | ast.Import):
            found += [(node.lineno, a.name) for a in node.names if a.name.split(".")[-1] in PIN_NAMES]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in PIN_NAMES - {"pin"}:
            found.append((node.lineno, node.value))  # a raw API call by name
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
              and len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and node.args[1].value == "pin"):
            found.append((node.lineno, "getattr pin"))
    return found


# The port's pin and the board's two calls of it: nothing else in the bot pins
PINNERS = {"planner/tg.py", "planner/features/board/service.py"}


def test_nothing_but_the_board_pins_a_message():
    found = [f"{p.relative_to(ROOT)}:{line} {name}" for p in _sources(PLANNER)
             if str(p.relative_to(ROOT)) not in PINNERS
             for line, name in _pins(ast.parse(p.read_text(encoding="utf-8")))]
    assert found == [], f"only the board pins, through the port (the owner pins his plan himself): {found}"


@pytest.mark.parametrize("source", [
    "async def f(message):\n    await message.pin()\n",
    "async def f(bot):\n    await bot.pin_chat_message(1, 2)\n",
    "async def f(bot):\n    await bot.pinChatMessage(1, 2)\n",
    "from aiogram.methods import PinChatMessage\n",
    "from aiogram.methods import PinChatMessage as P\n",
    "async def f(bot):\n    await bot(PinChatMessage(chat_id=1, message_id=2))\n",
    "async def f(bot):\n    await getattr(bot, 'pin_chat_message')(1, 2)\n",
    "async def f(m):\n    await getattr(m, 'pin')()\n",
    "async def f(bot):\n    await bot.session.post('pinChatMessage')\n",
    "async def f(m):\n    await m.chat.pin(m)\n",
])
def test_the_pin_check_sees_every_way_to_pin(source):
    assert _pins(ast.parse(source)), source


@pytest.mark.parametrize("source", [
    "async def f(message):\n    await message.unpin()\n",
    "async def f(bot):\n    await bot.unpin_chat_message(1, 2)\n    pinned = 1\n    x = 'the pinned plan'\n",
    "from planner.services.pinned import sync_pinned\n",
    "SETTINGS = {'plan_source': 'pin'}\n",
    "def f(ctx):\n    pin = ctx.tg.get_pinned()\n    return pin.message\n",
])
def test_the_pin_check_leaves_unpinning_and_reading_the_pinned_plan_alone(source):
    assert _pins(ast.parse(source)) == [], source

"""The Mini App is called «daylik» — one name, before and after
consent; no guest-facing text sends him to a «⚙️ Настройки» button."""
from __future__ import annotations

from pathlib import Path

from planner.bot import handlers_core
from planner.services import access
from planner.services.access import wizard
from planner.webapp import menu


def test_the_menu_button_has_one_name_at_the_door_and_after_consent():
    assert menu.TEXT == "daylik"
    assert menu.DOOR == "daylik"


def test_no_guest_facing_text_names_the_old_settings_button():
    texts: list[str] = [access.START, wizard.CHANGE_APP, handlers_core.OPEN_SETTINGS,
                        *(line for lines in (handlers_core.TURN_ON,) for line in lines)]
    for text in texts:
        assert "⚙️ Настройки" not in text and "кнопка ⚙️" not in text and "кнопкой ⚙️" not in text


def test_no_bot_text_anywhere_names_the_old_settings_button():
    """Not only the texts above: no file of the bot says «⚙️ Настройки»."""
    root = Path(menu.__file__).resolve().parents[1]
    found = [str(p.relative_to(root)) for p in root.rglob("*") if p.suffix in {".py", ".js", ".html", ".md"}
             and "⚙️ Настройки" in p.read_text(encoding="utf-8")]
    assert found == []

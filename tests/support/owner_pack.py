"""The values of the owner's pack, the owner's values, in a copy that has no such file: tests/conftest.py
puts it in place, so his context is seeded the way it is in production. Every value is made up: a test that needs one
of its own sets it itself."""

from tests.fakes import GLOSSARY

OWNER_SEED = {
    "classes": [
        {"key": "eng", "title": "английский (обяз.)", "day": "mon", "start": "10:00", "end": "11:30", "every": "week"},
        {"key": "focus", "title": "фокус: лабы", "day": "mon", "start": "11:30", "end": "13:00", "every": "week"},
    ],
    "itmo_day": "thu", "gym_days": ["tue", "thu"], "gym_goal_date": "2026-12-31",
    "history_tools": True, "owner_name": "Хозяин", "vault_out": True,
}
OWNER_GLOSSARY = GLOSSARY

"""A person's tag in the log lines of his update or job; the owner's lines and lines outside stay as before."""

import asyncio
import logging

from planner import logtag
from planner.storage import log_tag


def _format(record_msg: str = "x") -> str:
    record = logging.LogRecord("planner", logging.INFO, __file__, 1, record_msg, None, None)
    logtag.PersonFilter().filter(record)
    return logging.Formatter(logtag.LOG_FORMAT).format(record)


def test_no_tag_leaves_the_old_format():
    line = _format("hello")
    assert line.endswith(" INFO planner: hello")
    assert "[" not in line


def test_a_tag_goes_after_the_logger_name_and_comes_off_after():
    with logtag.tagged(log_tag(501)):
        assert f" planner [{log_tag(501)}]: hi" in _format("hi")
    assert logtag.current() == ""
    with logtag.tagged(None):  # the owner: no tag
        assert "[" not in _format("hi")


async def test_two_updates_at_once_keep_their_own_tags():
    seen: dict[str, str] = {}
    both_set = asyncio.Event()
    ready = 0

    async def update(name: str, tag: str) -> None:
        nonlocal ready
        with logtag.tagged(tag):
            ready += 1
            if ready == 2:
                both_set.set()
            await both_set.wait()  # the other task has set its tag by now
            await asyncio.sleep(0)
            seen[name] = logtag.current()

    await asyncio.gather(update("a", "uaaaa"), update("b", "ubbbb"))
    assert seen == {"a": "uaaaa", "b": "ubbbb"}
    assert logtag.current() == ""


def test_install_puts_the_filter_on_the_root_handlers_once():
    handler = logging.StreamHandler()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        logtag.install()
        logtag.install()
        assert [type(f) for f in handler.filters] == [logtag.PersonFilter]
    finally:
        root.removeHandler(handler)

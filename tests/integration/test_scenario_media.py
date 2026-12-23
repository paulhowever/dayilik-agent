"""A guest's voice, photos and files, beyond what test_guest_edges
`test_guest_media_no_llm_calls` proves (one line per bare media kind, no model call, a caption costs what typing it
does): the line is the matrix's words, nothing is downloaded or recorded for a bare one, and a captioned file gets the
receipt typed text gets, with «Не то», and the item. An album is one message: one reply, the caption's receipt if any
part has one. His photos, PDFs and xlsx are read
(tests/test_guest_media.py): here they are the media he may not
send — voice, records, other files — and albums of videos."""

import asyncio

from planner.bot.handlers_messages import NO_MEDIA
from planner.features import load_features
from planner.services.hints import FIRST_RECEIPT, UNDATED
from tests.integration.harness import buttons, news
from tests.integration.test_guest_edges import UID, _contents, _media, admit, guest_live, say_as

LINE = "Такое пока не разбираю: напиши текстом, запишу. Фото, PDF и xlsx — разбираю."


async def test_bare_media_get_the_line_and_nothing_is_read_or_kept(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    gpt = live.guest_gpt[UID]
    assert NO_MEDIA == LINE

    mark = live.api.mark()
    unread = {k: c for k, c in _contents().items() if k != "photo"}  # voice, video note, audio, video, a zip
    for n, (kind, content) in enumerate(unread.items(), start=200):
        before = live.api.mark()
        await live.feed("message", _media(n, **content))
        assert live.api.texts(chat=UID, since=before) == [LINE], kind
    assert live.api.named("GetFile", since=mark) == []  # not one file fetched: no whisper, no vision, no reading
    assert gpt.llm.calls == [] and live.llm.calls == []
    assert "vision" not in gpt.asked() and "vision" not in live.gpt.asked()
    assert await guest.items.open_items() == []
    assert await guest.db.fetchall("SELECT 1 FROM captures") == []


async def test_a_caption_gets_the_receipt_typed_text_gets(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    gpt = live.guest_gpt[UID]
    gpt.on("assistant", news("купить молоко", topic="private"), news("купить хлеб", topic="private"),
           news("отчёт для работы", topic="private"))

    typed = await receipt_of(live, guest, lambda: say_as(live, UID, "купить молоко", msg_id=300), 300)
    assert typed.text == f"📌 купить молоко\n\n{UNDATED}"
    video = _contents()["video"]
    shot = await receipt_of(live, guest, lambda: live.feed("message", _media(301, caption="купить хлеб", **video)), 301)
    assert shot.text == f"📌 купить хлеб\n\n{FIRST_RECEIPT}"  # «Не то» waited for the next receipt
    file = _contents()["document"]
    doc = await receipt_of(live, guest, lambda: live.feed("message", _media(302, caption="отчёт для работы", **file)),
                           302)
    assert doc.text == "📌 отчёт для работы"
    for receipt in (typed, shot, doc):  # the same buttons as under typed text: «Не то»
        (button,) = [b for row in receipt.reply_markup.inline_keyboard for b in row]
        assert button.text == "✖ Не то" and buttons(receipt)[0].endswith(":undo")
    assert NO_MEDIA not in live.api.texts(chat=UID)
    assert live.api.named("GetFile") == []  # the caption is read, the file is not
    assert sorted(i.title for i in await guest.items.open_items()) == ["купить молоко", "купить хлеб",
                                                                         "отчёт для работы"]


async def receipt_of(live, guest, send, msg_id: int):
    """What his message got: one receipt, a reply to it, for the item it recorded."""
    mark = live.api.mark()
    await send()
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert receipt.reply_parameters is not None and receipt.reply_parameters.message_id == msg_id
    assert len(await guest.items.by_source(UID, msg_id)) == 1
    return receipt


# --- an album: parts sharing a media_group_id, separate updates within a second; one reply, not one per file ---

ALBUM_WAIT = "planner.bot.handlers_messages.ALBUM_WAIT"


def _album(first: int, n: int, *, caption_at: int | None = None, group: str = "album-1") -> list:
    video = _contents()["video"]  # his photo albums are read (tests/test_feat_media_albums.py), videos are not
    return [_media(first + i, caption="купить хлеб" if i == caption_at else None, **video).model_copy(
        update={"media_group_id": group}) for i in range(n)]


async def concurrently(live, parts) -> None:
    """The parts as polling brings them: separate updates, each handled in its own task (aiogram's handle_as_tasks)."""
    await asyncio.gather(*(live.feed("message", part) for part in parts))


async def test_an_album_without_a_caption_gets_one_line(make_live, tmp_path, monkeypatch):
    monkeypatch.setattr(ALBUM_WAIT, 0.3)
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    mark = live.api.mark()
    await concurrently(live, _album(600, 5))
    (line,) = live.api.sends(chat=UID, since=mark)
    assert line.text == LINE and line.reply_parameters is not None and 600 <= line.reply_parameters.message_id < 605

    # the parts one after another: still the one line
    mark = live.api.mark()
    for part in _album(610, 3, group="album-2"):
        await live.feed("message", part)
    assert live.api.texts(chat=UID, since=mark) == [LINE]
    assert live.guest_gpt[UID].llm.calls == [] and await guest.items.open_items() == []


async def test_an_album_with_a_caption_on_the_first_part_gets_its_receipt_only(make_live, tmp_path, monkeypatch):
    monkeypatch.setattr(ALBUM_WAIT, 0.3)
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    live.guest_gpt[UID].on("assistant", news("купить хлеб", topic="private"))
    mark = live.api.mark()
    for part in _album(620, 4, caption_at=0):  # the caption usually rides on the first part
        await live.feed("message", part)
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert receipt.text.startswith("📌 купить хлеб") and receipt.reply_parameters.message_id == 620
    assert [i.title for i in await guest.items.open_items()] == ["купить хлеб"]


async def test_an_album_with_a_caption_on_a_later_part_gets_its_receipt_only(make_live, tmp_path, monkeypatch):
    monkeypatch.setattr(ALBUM_WAIT, 0.3)
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    live.guest_gpt[UID].on("assistant", news("купить хлеб", topic="private"))
    mark = live.api.mark()
    await concurrently(live, _album(630, 4, caption_at=2))  # two bare parts come before the caption
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert receipt.text.startswith("📌 купить хлеб") and receipt.reply_parameters.message_id == 632
    assert [i.title for i in await guest.items.open_items()] == ["купить хлеб"]

"""The bot's lobby and command loop, against the fake MUD in fake_mud.py."""

import asyncio

import pytest

from fake_mud import FakeMud
from xania_sim.core.session import MAX_PAGES, Bot, LoginError, Profile, SyncError


async def test_creates_a_character_and_sets_the_prompt(tmp_path):
    async with FakeMud() as mud:
        bot = Bot("newbie", "pass123", port=mud.port, transcript_dir=tmp_path)
        r = await bot.enter(Profile(race="dwarf", cls="cleric", sex="f", alignment="g"))
        assert bot.created and bot.name == "Newbie"
        assert r.has("prompt set") and r.prompt.max_hp == 20
        assert mud.received[:9] == ["Newbie", "y", "pass123", "pass123", "dwarf", "f", "cleric", "g", "n"]
        look = await bot.do("look")
        assert look.lines[0] == "Entrance to Mud School" and look.lines[-1] == "[Exits: north down]"
        assert "You quit reality" in await bot.quit()
        log = (tmp_path / "Newbie.log").read_text()
        assert "> look" in log and "< Entrance to Mud School" in log


async def test_logs_in_an_existing_character():
    async with FakeMud() as mud:
        bot = Bot("oldie", "secret1", port=mud.port)
        await bot.enter()
        assert not bot.created
        assert (await bot.do("look")).has(r"^Entrance to Mud School$")
        await bot.quit()


async def test_refusals_raise_login_errors():
    async with FakeMud() as mud:
        with pytest.raises(LoginError, match="Wrong password"):
            await Bot("oldie", "nope123", port=mud.port).enter()
        with pytest.raises(LoginError, match="Illegal name"):
            await Bot("illi", "pass123", port=mud.port).enter(Profile())
        with pytest.raises(LoginError, match="doesn't exist"):
            await Bot("ghost", "pass123", port=mud.port).enter()


async def test_long_output_is_paged_through():
    async with FakeMud() as mud:
        bot = Bot("pager", "pass123", port=mud.port)
        await bot.enter(Profile())
        r = await bot.do("long")
        assert [ln for ln in r.lines if ln.startswith("line")] == [f"line {i}" for i in range(30)]
        assert "[Hit Return" not in r.text
        await bot.quit()


async def test_a_page_left_waiting_doesnt_swallow_the_next_command():
    """Unprompted output that pages (a level-up while nobody reads) leaves the pager waiting; Xania would drop the
    next command, so Bot.do presses Return through the page first."""
    async with FakeMud() as mud:
        bot = Bot("pager", "pass123", port=mud.port)
        await bot.enter(Profile())
        mud.push_page("You raise a level!!\n\r", "Your gain is: 12 hp.\n\r")
        await asyncio.sleep(0.2)  # it has arrived before the bot's next command, as it does live
        seen = []
        bot.observers.append(lambda text, prompt: seen.append(text))
        look = await bot.do("look")
        assert look.has(r"^Entrance to Mud School$"), f"`look` was swallowed by the pager: {look.text!r}"
        assert "Your gain is" in "".join(seen) and "Your gain is" not in look.text
        assert "" in mud.received and mud.received.index("") < mud.received.index("look")
        await bot.quit()


async def test_sync_reads_everything_sent_so_far():
    async with FakeMud() as mud:
        bot = Bot("syncer", "pass123", port=mud.port)
        await bot.enter(Profile())
        mud.push("Someone shouts 'old news'\n\r")
        mud.push("Someone shouts 'more old news'\n\r")
        r = await bot.sync()
        assert "more old news" in r.text and "You tell the group 'sync-1'" in r.text
        assert "old news" not in (await bot.do("look")).text
        assert (await bot.sync()).has(r"You tell the group 'sync-2'")
        await bot.quit()


async def test_sync_raises_when_no_echo_comes():
    async with FakeMud() as mud:
        bot = Bot("syncer", "pass123", port=mud.port)
        await bot.enter(Profile())
        mud.play = lambda cmd: "Huh?\n\r" if cmd.startswith("gtell") else None
        with pytest.raises(SyncError, match="sync-1"):
            await bot.sync(timeout=0.5)
        await bot.quit()


async def test_a_page_that_never_finishes_gives_an_incomplete_response():
    async with FakeMud() as mud:
        bot = Bot("pager", "pass123", port=mud.port)
        await bot.enter(Profile())
        mud.page_hangs = True
        mud.push_page("You raise a level!!\n\r", "never sent\n\r")
        await asyncio.sleep(0.2)
        r = await bot.do("look", expect=r"\[Exits:", timeout=0.5)
        assert not r.complete and "look" not in mud.received
        await bot.close()


async def test_many_prompts_before_a_waiting_page_are_not_pages():
    """Only Returns count toward MAX_PAGES: a bot left unread through a long fight has many prompts queued."""
    async with FakeMud() as mud:
        bot = Bot("pager", "pass123", port=mud.port)
        await bot.enter(Profile())
        for i in range(MAX_PAGES + 10):
            mud.push(f"round {i}\n\r")
        mud.push_page("You raise a level!!\n\r", "Your gain is: 12 hp.\n\r")
        await asyncio.sleep(0.3)
        assert (await bot.do("look")).has(r"^Entrance to Mud School$")
        await bot.quit()

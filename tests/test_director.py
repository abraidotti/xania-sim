"""The director's helpers and the parsers behind them, against the fake MUD in fake_mud.py."""

import asyncio
import re
import time

import pytest

from fake_mud import FakeMud
from xania_sim.core import parsers as P
from xania_sim.core.director import Director, DirectorError, wait_for
from xania_sim.core.session import Bot, Profile


def mstat(name: str, room: int, hp: int, max_hp: int, position: str = "Standing", fighting: str = "(none)") -> str:
    """The lines act_wiz.cpp do_mstat sends, in its order, for a mob (Position.cpp name(): the enum's name)."""
    return (f"Name: {name}     Clan: (none)     Rank: (none).\n\r"
            f"Vnum: 18107  Format: npc  Race: human  Sex: male  Room: {room}\n\r"
            "Count: 1  Killed: 0\n\r"
            "Str: 13(13)  Int: 13(13)  Wis: 13(13)  Dex: 13(13)  Con: 13(13)\n\r"
            f"Hp: {hp}/{max_hp}  Mana: 100/100  Move: 100/100  Practices: 0\n\r"
            "Lv: 20  Class: mobile  Align: -500  Gold: 0d  Exp: 0\n\r"
            "Armor: pierce: 0  bash: 0  slash: 0  magic: 0\n\r"
            f"Hit: 0  Dam: 0  Saves: 0  Position: {position}  Wimpy: 0\n\r"
            "Damage: 2d4  Message: hit\n\r"
            f"Fighting: {fighting}\n\r"
            "Sentient 'victim': (none)\n\r")


# --- parsers ------------------------------------------------------------------------------------------------------

def test_parse_mstat_reads_the_fields_checks_use():
    s = P.parse_mstat(mstat("igor servant", 18103, 25, 300, "Fighting", "Bob").replace("\r", ""))
    assert (s.name, s.room, s.hp, s.max_hp, s.position, s.fighting) == ("igor servant", 18103, 25, 300, "Fighting",
                                                                          "Bob")
    assert P.parse_mstat(mstat("igor", 18103, 1, 1).replace("\r", "")).fighting == ""


def test_parse_mstat_takes_the_last_block_and_none_when_absent():
    stale = mstat("igor", 3001, 1, 1, fighting="Old").replace("\r", "")
    fresh = mstat("igor", 18103, 1, 1).replace("\r", "")
    s = P.parse_mstat(stale + "Someone shouts 'hi'\n" + fresh)
    assert (s.room, s.fighting) == (18103, "")
    assert P.parse_mstat("They aren't here.\n") is None
    assert P.parse_mstat(fresh.split("Fighting")[0]) is None  # cut short before the Fighting line


def test_page_pending_means_the_last_hit_return_follows_the_last_prompt():
    prompt, page = "<bot 20/20 100/100 100/100 0 0 0>\n", "[Hit Return to continue]\n"
    assert not P.page_pending("") and not P.page_pending("text\n" + prompt)
    assert P.page_pending("line\n" + page)
    assert P.page_pending(prompt + "line\n" + page)
    assert not P.page_pending("line\n" + page + "rest\n" + prompt)


# --- wait_for -----------------------------------------------------------------------------------------------------

async def test_wait_for_returns_the_first_truthy_value():
    calls = []

    async def third_time():
        calls.append(1)
        return "Bob" if len(calls) == 3 else ""

    assert await wait_for(third_time, 5, interval=0.01) == "Bob" and len(calls) == 3


async def test_wait_for_keeps_to_the_clock_however_slow_each_call_is():
    async def slow_nobody():
        await asyncio.sleep(0.2)
        return ""

    start = time.monotonic()
    assert await wait_for(slow_nobody, 1, interval=0.2) == ""
    # by the clock: about 1 s. Counting 1 s per call would take 5 x (0.2 + 0.2) = 2 s.
    assert time.monotonic() - start < 1.5


# --- director helpers ---------------------------------------------------------------------------------------------

class Stage:
    """What the fake MUD answers to the director's commands: one mob, Igor, in room 18103."""

    def __init__(self, bot_name: str):
        self.bot_name = bot_name
        self.hp = self.max_hp = 300
        self.fighting = "(none)"
        self.loaded = False
        self.attackable = True
        self.director_room: int | None = None  # do_at refuses the director's own room

    def __call__(self, cmd: str) -> str | None:
        if self.director_room is not None and cmd.startswith(f"at {self.director_room} "):
            return "But that's in here.......\n\r"
        cmd = re.sub(r"^at \d+ ", "", cmd)
        if cmd == "load mob 18107":
            self.loaded = True
            return "Ok.\n\r"
        if m := re.fullmatch(r"set char (\w+) hp (\d+)", cmd):
            if not 1 <= int(m.group(2)) <= 30000:
                return "Hp range is 1 to 30,000 hit points.\n\r"
            self.max_hp = int(m.group(2))
            return ""  # silent when it works
        if cmd == "peace":
            self.fighting = "(none)"
            return "Ok.\n\r"
        if cmd == "restore igor":
            self.hp = self.max_hp
            return "Ok.\n\r"
        if cmd == "stat mob igor":
            return mstat("igor servant", 18103, self.hp, self.max_hp, fighting=self.fighting) if self.loaded \
                else "They aren't here.\n\r"
        if cmd == "kill igor":
            if not self.attackable:
                return "They aren't here.\n\r"
            self.fighting = self.bot_name
            return "Your hit scratches Igor.\n\r"
        return None


async def _director(mud) -> Director:
    bot = Bot("directrix", "pass123", port=mud.port)
    await bot.enter(Profile())
    return Director(bot)


async def test_set_char_returns_at_once_when_silent_and_raises_on_a_refusal():
    async with FakeMud() as mud:
        d = await _director(mud)
        mud.play = Stage("Bob")
        start = time.monotonic()
        await d.set_char("igor", "hp", 500)
        assert time.monotonic() - start < 2, "set_char waited out its timeout on a silent success"
        with pytest.raises(DirectorError, match="Hp range"):
            await d.set_char("igor", "hp", 0)
        await d.close()


async def test_load_mob_sets_hp_and_checks_it_took():
    async with FakeMud() as mud:
        d = await _director(mud)
        mud.play = stage = Stage("Bob")
        s = await d.load_mob(18107, "igor", at=18103, hp=30000)
        assert (s.room, s.hp, s.max_hp) == (18103, 30000, 30000)
        with pytest.raises(DirectorError, match="isn't as loaded"):
            await d.load_mob(18107, "igor", at=3001)  # stat shows it in 18103
        stage.loaded = False
        mud.play = lambda cmd: "Ok.\n\r" if cmd.endswith("load mob 18107") else stage(cmd)
        with pytest.raises(DirectorError, match="not found"):
            await d.load_mob(18107, "igor", at=18103)
        await d.close()


async def test_start_fight_confirms_the_target_fights_the_bot():
    async with FakeMud() as mud:
        d = await _director(mud)
        bot = Bot("bob", "pass123", port=mud.port)
        await bot.enter(Profile())
        mud.play = stage = Stage("Bob")
        stage.loaded = True
        assert "scratches" in await d.start_fight(bot, "igor", at=18103, seconds=1)

        stage.fighting, stage.attackable = "(none)", False  # hidden: "They aren't here."
        with pytest.raises(DirectorError, match="fighting nobody"):
            await d.start_fight(bot, "igor", at=18103, seconds=0.5)

        stage.fighting = "Someoneelse"  # leftover fight with someone else
        with pytest.raises(DirectorError, match="fighting Someoneelse"):
            await d.start_fight(bot, "igor", at=18103, seconds=0.5)
        await bot.quit()
        await d.close()


async def test_at_the_directors_own_room_runs_the_command_there():
    """do_at only says "But that's in here......." for the director's own room, so the helpers run it without at."""
    async with FakeMud() as mud:
        d = await _director(mud)
        mud.play = stage = Stage("Bob")
        stage.loaded, stage.fighting, stage.director_room = True, "Bob", 18103
        start = time.monotonic()
        assert (await d.stat("igor", at=18103)).fighting == "Bob"
        await d.peace(at=18103)
        assert await d.fighting("igor", at=18103) == ""
        await d.set_char("igor", "hp", 500, at=18103)
        assert stage.max_hp == 500
        assert time.monotonic() - start < 3, "a helper waited out its timeout on 'But that's in here'"
        await d.close()


async def test_set_char_ignores_an_earlier_commands_refusal():
    async with FakeMud() as mud:
        d = await _director(mud)
        mud.play = Stage("Bob")
        mud.push("They aren't here.\n\r")  # a late reply to something earlier, still unread
        await asyncio.sleep(0.1)
        await d.set_char("igor", "hp", 500)  # silent: it worked
        await d.close()


async def test_start_fight_wants_the_bot_itself_not_a_name_containing_it():
    async with FakeMud() as mud:
        d = await _director(mud)
        bot = Bot("bob", "pass123", port=mud.port)
        await bot.enter(Profile())
        mud.play = stage = Stage("Bob12")  # kill makes Igor fight Bob12, not Bob
        stage.loaded = True
        with pytest.raises(DirectorError, match="fighting Bob12"):
            await d.start_fight(bot, "igor", at=18103, seconds=0.5)
        await bot.quit()
        await d.close()


def test_set_refused_matches_do_mset_lines_not_chatter():
    from xania_sim.core.director import SET_REFUSED
    for line in ("Hp range is 1 to 30,000 hit points.", "Training session range is 0 to 50 sessions.",
                 "Dexterity ranges is 3 to 25.", "They aren't here.", "That is not a valid race."):
        assert SET_REFUSED.search(f"<bot 1/1 1/1 1/1 0 0 0>\n{line}\n"), line
    assert not SET_REFUSED.search("Bob says 'that is not a valid plan, its range is too short'\n")

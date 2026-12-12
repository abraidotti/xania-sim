"""The director: an immortal on the test MUD that sets the stage for other bots (levels, skills, gear, rooms).

A fresh test MUD has no players, so there's no immortal to log in as. ``Director.create`` makes one without
touching Xania's code: it creates an ordinary character through the lobby, quits, rewrites the ``Levl`` line of
its player file (save.cpp / CharFileMeta.hpp: ``Levl``) in the test MUD's throwaway data directory, and logs back
in. Only ever on a ``TestMud``: the player file it edits lives under ``mud.data_dir``.

Commands it wraps (InterpreterImpl.cpp, with the level each needs; the director is level 100, IMPLEMENTOR):
``advance`` (act_wiz.cpp do_advance: keeps the victim's practice sessions as they were), ``set skill <name>
<skill|all> <0-100>``, ``set char <name> <field> <value>``, ``load obj <vnum>`` / ``load mob <vnum>``,
``transfer``, ``restore``, ``peace``, ``goto``, ``force``, ``at``.
"""

from __future__ import annotations

import asyncio
import re
import shlex
from collections.abc import Awaitable, Callable
from typing import TypeVar

from xania_sim.core import parsers as P
from xania_sim.core.session import Bot, Profile

T = TypeVar("T")

LEVEL = 100  # Constants.hpp IMPLEMENTOR
NAME = "Directrix"
PASSWORD = "directorpass1"
OK = r"Ok\.|done|You|They|is now|set|Syntax|isn't|not found|No such|Huh"
# act_wiz.cpp do_mset says nothing when it works; these are its refusals, each a line of its own
SET_REFUSED = re.compile(r"^(?:[\w ]+ ranges? is |Invalid sex|Mobiles have no class|Available classes|Not on PC's|"
                         r"Not on NPC's|Specify a |That is not a valid|They aren't here|Syntax:)", re.M)
# act_wiz.cpp do_at, when the room is the director's own: the command isn't run
SAME_ROOM = "But that's in here"
_AT = re.compile(r"^at \S+ ")


async def wait_for(predicate: Callable[[], Awaitable[T]], seconds: float, interval: float = 1.0) -> T:
    """Call ``predicate`` until it returns something truthy or ``seconds`` have passed by the clock (however long each
    call takes), sleeping ``interval`` between calls. Returns its last value: truthy if it came in time."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        value = await predicate()
        left = deadline - loop.time()
        if value or left <= 0:
            return value
        await asyncio.sleep(min(interval, left))


def _at(room: int | str | None) -> str:
    return f"at {room} " if room is not None else ""


class DirectorError(Exception):
    pass


class Director:
    """``async with await Director.create(mud) as d: await d.advance("Bob", 40)``."""

    def __init__(self, bot: Bot):
        self.bot = bot

    @classmethod
    async def create(cls, mud, name: str = NAME, password: str = PASSWORD) -> Director:
        """Log in the test MUD's immortal, creating it (and promoting it in its player file) the first time."""
        if not await cls._exists(mud, name):
            bot = Bot(name, password, host=mud.host, port=mud.port)
            await bot.enter(Profile(cls="mage"))
            await bot.quit()
            pfile = f"{mud.data_dir}/player/{name.capitalize()}"
            out = mud.run(f"test -f {shlex.quote(pfile)} && sed -i 's/^Levl .*/Levl {LEVEL}/' {shlex.quote(pfile)} "
                          f"&& grep '^Levl' {shlex.quote(pfile)}", check=False)
            if f"Levl {LEVEL}" not in out:
                raise DirectorError(f"couldn't promote {name} in {pfile}: {out.strip()}")
        bot = Bot(name, password, host=mud.host, port=mud.port)
        await bot.enter()
        d = cls(bot)
        r = await d.do("score", expect=r"Level: \S*\d+")  # act_info.cpp do_score: "Level: 100 (trust 100)"
        if not re.search(rf"Level: \S*{LEVEL}\b", r):
            raise DirectorError(f"{name} logged in but isn't level {LEVEL}:\n{r[:400]}")
        # see everything, in the dark too. holylight toggles (act_wiz.cpp do_holylight) and the player file keeps it,
        # so a second login in the same session would turn it off: toggle until it's on.
        for _ in range(2):
            if "Holy light mode on" in await d.do("holylight", expect=r"Holy light mode (?:on|off)"):
                break
        else:
            raise DirectorError(f"{name} couldn't turn holy light on")
        return d

    @staticmethod
    async def _exists(mud, name: str) -> bool:
        out = mud.run(f"test -f {shlex.quote(f'{mud.data_dir}/player/{name.capitalize()}')} && echo yes", check=False)
        return "yes" in out

    async def __aenter__(self) -> Director:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        try:
            await self.bot.quit()
        except Exception:
            await self.bot.close()

    async def do(self, command: str, expect: str | re.Pattern | None = OK, timeout: float = 10) -> str:
        """Run ``command``. ``at <room> <cmd>`` in the director's own room only gets "But that's in here......."
        (act_wiz.cpp do_at), so then ``<cmd>`` is run without the ``at``."""
        if not _AT.match(command):
            return (await self.bot.do(command, expect=expect, timeout=timeout)).text
        if isinstance(expect, re.Pattern):
            either = re.compile(rf"(?:{expect.pattern})|{SAME_ROOM}", expect.flags)
        else:
            either = rf"(?:{expect})|{SAME_ROOM}" if expect is not None else None
        text = (await self.bot.do(command, expect=either, timeout=timeout)).text
        if SAME_ROOM in text:
            return (await self.bot.do(_AT.sub("", command, count=1), expect=expect, timeout=timeout)).text
        return text

    # --- stage setting -------------------------------------------------------------------------------------------

    async def advance(self, name: str, level: int) -> str:
        """Raise (or lower) a mortal to ``level``. Hit points and mana grow level by level as in play; practice
        sessions don't (do_advance restores them), so give skills with ``set_skill``."""
        return await self.do(f"advance {name} {level}", expect=r"Raising a player|Lowering a player|"
                                                                r"already|not here|Not on NPC|Limited to|Syntax")

    async def set_skill(self, name: str, skill: str, value: int) -> str:
        """``skill`` may be ``all``. Whether the victim can *use* it still depends on its class and level
        (skills.cpp get_skill_level)."""
        # silent when it works (act_wiz.cpp do_sset), so read to the next prompt only
        cmd = f"set skill {name} all {value}" if skill == "all" else f"set skill {name} '{skill}' {value}"
        return await self.do(cmd, expect=None)

    async def set_char(self, name: str, field: str, value: int | str, at: int | None = None) -> str:
        """``set char``, which is silent when it works: sync, send it, read up to a second sync, and raise
        DirectorError on a refusal. The first sync keeps an earlier command's late reply from counting as one."""
        await self.bot.sync()
        text = await self.do(f"{_at(at)}set char {name} {field} {value}", expect=None)
        text += (await self.bot.sync()).text
        if SET_REFUSED.search(text):
            raise DirectorError(f"set char {name} {field} {value}: {text.strip()[-200:]}")
        return text

    async def stat(self, name: str, at: int | None = None) -> P.Stat | None:
        """``stat mob <name>`` (players too), parsed; None if nobody by that name is found. With ``at``, the lookup
        starts in that room (get_char_world tries the room first), so ``at 18103 stat mob igor`` finds the Lab's
        Igor and not the weaponsmith."""
        r = await self.do(f"{_at(at)}stat mob {name}",
                          expect=re.compile(r"^Fighting: .*$|They aren't here|Please be more specific", re.M))
        return P.parse_mstat(r)

    async def fighting(self, name: str, at: int | None = None) -> str:
        """Who ``name`` is fighting ("" for nobody, or if ``name`` isn't found)."""
        s = await self.stat(name, at)
        return s.fighting if s else ""

    wait_for = staticmethod(wait_for)

    async def load_mob(self, vnum: int, keyword: str, at: int | None = None, hp: int | None = None) -> P.Stat:
        """Load mob ``vnum`` (into room ``at``, or the director's room) and, with ``hp``, give it that many hit
        points, restored to full. ``keyword`` is how to name it afterwards (do_mload only says "Ok."). Checks the
        result with ``stat`` and returns it; raises DirectorError if anything didn't take."""
        r = await self.do(f"{_at(at)}load mob {vnum}", expect=r"^Ok\.|No mob has|Syntax")
        if not re.search(r"^Ok\.", r, re.M):
            raise DirectorError(f"load mob {vnum}: {r.strip()[-200:]}")
        if hp is not None:
            await self.set_char(keyword, "hp", hp, at=at)
            await self.restore(keyword, at=at)
        s = await self.stat(keyword, at=at)
        if s is None or (at is not None and s.room != at) or (hp is not None and (s.hp, s.max_hp) != (hp, hp)):
            raise DirectorError(f"mob {vnum} ({keyword!r}) isn't as loaded: "
                                + (f"room {s.room}, hp {s.hp}/{s.max_hp}" if s else "not found"))
        return s

    async def start_fight(self, bot: Bot, target: str, at: int | None = None, seconds: float = 3) -> str:
        """``bot`` attacks ``target`` (in room ``at``); returns the kill command's reply once ``target`` is fighting the
        bot. First syncs the bot, so leftover output can't be mistaken for the reply and a waiting page can't swallow
        the kill. Raises DirectorError if the fight doesn't start within ``seconds`` (a hidden or missing target, or
        one fighting someone else)."""
        await bot.sync()
        r = await bot.do(f"kill {target}", expect=None)
        who = await wait_for(lambda: self.fighting(target, at), seconds)
        if who.lower() != bot.name.lower():
            s = await self.stat(target, at)
            raise DirectorError(f"{bot.name}'s attack on {target} didn't start a fight with it "
                                f"(it's fighting {who or 'nobody'}, position {s.position if s else '?'}):\n{r.text}")
        return r.text

    async def give_obj(self, name: str, vnum: int, keyword: str | None = None) -> str:
        """Load an object and hand it to ``name`` (who must be in the director's room: see ``bring``). do_oload only
        says "Ok.", so the keyword to give it by comes from the area files unless given."""
        r = await self.do(f"load obj {vnum}", expect=r"Ok\.|No object|Syntax")
        if "Ok." not in r:
            raise DirectorError(f"load obj {vnum}: {r.strip()}")
        keyword = keyword or _keyword(vnum)
        return r + await self.do(f"give {keyword} {name}", expect=r"You give|can't carry|can't let go|"
                                                                 r"They aren't|You do not have|isn't here")

    async def transfer(self, name: str, room: int) -> str:
        """Move ``name`` to ``room``."""
        r = await self.do(f"transfer {name} {room}", expect=re.compile(
            r"^Ok\.$|They aren't here|They are in limbo|No such location|private right now|Transfer whom", re.M))
        if not re.search(r"^Ok\.$", r, re.M):
            raise DirectorError(f"transfer {name} {room}: {r.strip()[-200:]}")
        return r

    async def bring(self, name: str) -> str:
        """Move ``name`` to the director's room."""
        # act_wiz.cpp do_transfer: "Ok." to the immortal once the victim has arrived (and looked) (400)
        return await self.do(f"transfer {name}", expect=re.compile(
            r"^Ok\.$|They aren't here|They are in limbo|No such location|private right now|Transfer whom", re.M))

    async def goto(self, vnum: int | str) -> str:
        # do_goto ends with look_auto: the room's exits line (or a refusal)
        return await self.do(f"goto {vnum}", expect=r"\[Exits:|No such location|private right now|Goto where")

    async def restore(self, name: str = "all", at: int | None = None) -> str:
        return await self.do(f"{_at(at)}restore {name}", expect=r"restored|Ok\.|They aren't")

    async def peace(self, at: int | None = None) -> str:
        return await self.do(f"{_at(at)}peace", expect=r"Ok\.")

    async def force(self, name: str, command: str, at: int | None = None) -> str:
        return await self.do(f"{_at(at)}force {name} {command}", expect=r"Ok\.|They aren't|Do it yourself|Huh")


_WORLD = None


def _keyword(vnum: int) -> str:
    """The first keyword of an object, from the area files the test MUD loads."""
    global _WORLD
    if _WORLD is None:
        from xania_sim.core import world as W

        _WORLD = W.load()
    obj = _WORLD.objects.get(vnum) if hasattr(_WORLD, "objects") else None
    if obj is None:
        raise DirectorError(f"no object {vnum} in the area files")
    return obj.keywords.split()[0]

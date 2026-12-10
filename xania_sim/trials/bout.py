"""Bouts: staged fights for checks about combat moves (a mob's tail or crush, a player's headbutt).

A combat move fires on a roll, so a check about one needs many rounds under control: a bot at a chosen level with
chosen skills, in an empty arena, against a mob whose hit points are raised so the fight lasts, with everyone
restored now and then so nobody dies. ``stage`` sets that up; ``brawl`` fights for a while and returns everything
the bot saw, for a check to count what it's about (``count``). The director stages from Temple (3001) and never
stands in the arena, so it's never hit and never in the bot's output.

The weapon trial (``trials.weapon``) is a special case with its own accounting of hit points per round.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable

from xania_sim.core.director import Director
from xania_sim.core.session import Bot

ARENA = 3108  # Midgaard park, "Small path in the park": no resets, no room flags
MOB_HP = 30000  # act_wiz.cpp do_mset "hp": the most it allows
KILLED = "You have been KILLED"  # fight.cpp, to the victim on death


async def stage(d: Director, bot: Bot, level: int, skills: dict[str, int] | None = None, room: int = ARENA) -> None:
    """The bot, at ``level`` with ``skills`` (name -> percent), alone in ``room``; the director back at Temple."""
    await d.goto(room)
    await d.do("purge", expect=r"Ok\.|\n")
    await d.bring(bot.name)  # advance wants the player where the director can see it
    r = await d.advance(bot.name, level)
    if "Raising a player" not in r and level > 1:
        raise RuntimeError(f"couldn't advance the bot to {level}: {r.strip()[-160:]}")
    for skill, pct in (skills or {}).items():
        await d.set_skill(bot.name, skill, pct)
    await d.restore(bot.name)
    await d.goto(3001)


async def load_mob(d: Director, vnum: int, keyword: str, room: int = ARENA, hp: int = MOB_HP) -> None:
    """Load mob ``vnum`` into ``room`` with ``hp`` hit points, restored to full; the director back at Temple."""
    await d.goto(room)
    r = await d.do(f"load mob {vnum}", expect=r"Ok\.|No mob")
    if "Ok." not in r:
        raise RuntimeError(f"couldn't load mob {vnum}: {r.strip()[-120:]}")
    if hp:
        await d.set_char(keyword, "hp", hp)
        await d.restore(keyword)
    await d.goto(3001)


async def brawl(d: Director, bot: Bot, keyword: str, seconds: float, restore_every: float = 6,
                done: Callable[[str, float], bool] | None = None) -> str:
    """The bot attacks the mob and fights for up to ``seconds``, everyone restored every ``restore_every`` seconds
    (a restored mob keeps fighting). ``done(text so far, seconds so far)`` ends it early once the check is decided
    (fail fast, and pass fast). Everything the bot saw, in order."""
    r = await bot.do(f"kill {keyword}", expect=r"\(\d+\)|You miss|You hit|They aren't here|" + re.escape(keyword))
    if "aren't here" in r.text:
        raise RuntimeError(f"no {keyword} in the arena")
    seen = [r.text]
    start = time.monotonic()
    end = start + seconds
    next_restore = time.monotonic() + restore_every
    while time.monotonic() < end:
        out = await bot.listen(timeout=6)
        seen.append(out.text)
        if "is DEAD" in out.text:
            raise RuntimeError(f"the {keyword} died: raise its hit points")
        if KILLED in out.text:
            raise RuntimeError(f"the bot was killed by the {keyword}: restore more often, or a higher level")
        if time.monotonic() >= next_restore:
            await d.restore(bot.name)
            await d.restore(keyword)
            next_restore = time.monotonic() + restore_every
        if done and done("\n".join(seen), time.monotonic() - start):
            break
        await asyncio.sleep(0)
    await clear(d, keyword)
    return "\n".join(seen)


async def clear(d: Director, keyword: str) -> None:
    """End the fight and take the mob away: the test MUD is shared, and the next check uses the same arena."""
    await d.goto(ARENA)
    await d.peace()
    await d.do(f"purge {keyword}", expect=r"Ok\.|\n")
    await d.goto(3001)


def count(text: str, pattern: str) -> int:
    return len(re.findall(pattern, text, re.M))

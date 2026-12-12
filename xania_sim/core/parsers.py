"""Pure functions that turn MUD text into data. Kept free of I/O so they're tested against captured output."""

from __future__ import annotations

import re
from dataclasses import dataclass

# The prompt every bot sets once it's in the game (tokens: xania/src/PromptFormat.cpp). It marks the end of each
# command's output, and carries the numbers a bot watches. %c is the wait state (lag in pulses).
PROMPT_FORMAT = "<bot %h/%H %m/%M %v/%V %X %g %c>%n"
PROMPT = re.compile(r"<bot (-?\d+)/(-?\d+) (-?\d+)/(-?\d+) (-?\d+)/(-?\d+) (-?\d+) (-?\d+) (-?\d+)>\n")
HIT_RETURN = re.compile(r"\[Hit [Rr]eturn to continue\]\n?")


@dataclass(frozen=True)
class Prompt:
    hp: int
    max_hp: int
    mana: int
    max_mana: int
    moves: int
    max_moves: int
    xp: int
    gold: int
    wait: int

    @property
    def hp_share(self) -> float:
        return self.hp / self.max_hp if self.max_hp else 0.0


def parse_prompt(m: re.Match) -> Prompt:
    return Prompt(*(int(g) for g in m.groups()))


def page_pending(text: str) -> bool:
    """Whether output ends with a page still waiting for Return: its last "[Hit Return to continue]" comes after its
    last bot prompt. While paging, Xania sends that line in place of the prompt (MudImpl.cpp process_output)."""
    pages = [m.start() for m in HIT_RETURN.finditer(text)]
    if not pages:
        return False
    prompts = [m.start() for m in PROMPT.finditer(text)]
    return not prompts or pages[-1] > prompts[-1]


@dataclass(frozen=True)
class Stat:
    """The fields of act_wiz.cpp do_mstat (``stat mob <name>``) that checks use. ``fighting`` is "" for nobody."""
    name: str
    room: int
    position: str
    hp: int
    max_hp: int
    fighting: str
    text: str


def parse_mstat(text: str) -> Stat | None:
    """The last ``stat mob`` block in ``text`` (earlier output read along the way is skipped), or None if there's
    none ("They aren't here.") or it's cut short."""
    start = text.rfind("Name: ")
    if start < 0:
        return None
    block = text[start:]
    name = re.match(r"Name: (.*?)\s{2,}Clan:", block)
    room = re.search(r"\bRoom: (\d+)", block)
    hp = re.search(r"^Hp: (-?\d+)/(-?\d+)", block, re.M)
    pos = re.search(r"\bPosition: (\S+)", block)
    fighting = re.search(r"^Fighting: (.*)$", block, re.M)
    if not (name and room and hp and pos and fighting):
        return None
    who = fighting.group(1).strip()
    return Stat(name.group(1).strip(), int(room.group(1)), pos.group(1), int(hp.group(1)), int(hp.group(2)),
                "" if who == "(none)" else who, block)


def lines(text: str) -> list[str]:
    """Output split into lines, without the blank ones the MUD pads with."""
    return [ln.rstrip() for ln in text.split("\n") if ln.strip()]

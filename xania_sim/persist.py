"""``python -m xania_sim persist``: save/load round trips. Does a character come back as it left?

The director (director.py) builds a rich character on a test MUD: levels, skills, gold, worn and wielded gear, a
light, a potion and a scroll, a bag holding a box holding more, spell affects, a title, wimpy and toggles, resting
in Market Square. A ``Snapshot`` reads that state back from the game's own output (score, inventory, equipment,
affect, practice, autolist, worth, look, ``look in`` each container, and the director's ``stat char``). Each round
trip takes a snapshot, does its thing, takes another, and diffs them:

- quit: ``quit`` (act_comm.cpp do_quit: save_char_obj, extract_char) and log back in;
- restart: ``save``, the director's ``shutdown`` (act_wiz.cpp do_shutdown: ``force all save``, then terminate), a
  restart and a login;
- crash: ``save``, then more changes, then kill -9; what's lost is whatever changed after the last save. Autosave
  (update.cpp char_update:815) saves a player when ``channel % 30 == save_number`` and save_number counts ticks
  (PULSE_TICK, Constants.hpp: 30 s), so each player is saved once every 30 ticks: up to 15 minutes are lost;
- linkdead: close the socket (doorman sends PACKET_DISCONNECT; MudImpl.cpp saves level > 1 characters there and the
  character stays in the world without a descriptor), then reconnect (check_reconnect: "Reconnecting.") after a
  wait, and again at once;
- double: a second login of a character that's playing (check_playing: "Do you wish to connect anyway?"). Yes
  closes the old connection and takes the character over; no leaves it alone.

What is saved (save.cpp fwrite_char, fwrite_one_obj): level, hp/mana/moves and their maxima, gold, xp, act and
comm flags (toggles), position (fighting saved as standing), practices, trains, alignment, hit/dam roll, armour,
wimpy, stats, title, prompt, skills, groups, affects (with durations), and every carried object with its nest level,
wear location, timer, values and affects. What isn't: keys, maps with value[0] 0, and objects more than 2 levels
above the character, unless they're containers (save.cpp:202, "scupper storage characters"). There's no silver in
Xania: gold only.

Differences the code explains are reported as expected; anything else is a finding of kind ``persist``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shlex
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .session import Bot, Profile

TRIPS = ("quit", "linkdead", "double", "restart", "crash")
PASSWORD = "persistpass1"
LEVEL = 20  # do_affected shows modifiers from level 20 (act_info.cpp do_affected)
SAVE_EVERY_TICKS = 30  # update.cpp save_every_n
TICK_SECONDS = 30  # Constants.hpp PULSE_TICK / PULSE_PER_SECOND

# --- the snapshot -------------------------------------------------------------------------------------------------

VOLATILE = frozenset({"hp", "mana", "moves", "affect_hours"})  # regen and spell timers change on their own


@dataclass
class Snapshot:
    name: str = ""
    title: str = ""
    level: int = 0
    race: str = ""
    cls: str = ""
    sex: str = ""
    position: str = ""
    items: int = 0
    weight: int = 0
    gold: int = 0
    xp: int = 0
    wimpy: int = 0
    hp: int = 0
    mana: int = 0
    moves: int = 0
    max_hp: int = 0
    max_mana: int = 0
    max_moves: int = 0
    hitroll: int = 0
    damroll: int = 0
    practices: int = 0
    trains: int = 0
    alignment: int = 0
    stats: dict = field(default_factory=dict)  # "str" -> "14 (14)"
    armour: dict = field(default_factory=dict)  # "piercing" -> "hopelessly vulnerable"
    inventory: tuple = ()
    equipment: tuple = ()  # "<worn on body> a leather jerkin"
    affects: tuple = ()  # "armor: modifies armor class by -20"
    affect_hours: dict = field(default_factory=dict)
    skills: dict = field(default_factory=dict)
    toggles: dict = field(default_factory=dict)  # autolist: "autoexit" -> "OFF"
    settings: tuple = ()  # autolist's sentences ("You cannot be summoned.")
    room: str = ""
    room_vnum: int = 0
    act: tuple = ()
    comm: tuple = ()
    containers: dict = field(default_factory=dict)  # "bag" / "bag/box" -> its contents

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Change:
    """One difference: a scalar or dict entry (before -> after), or an item lost (after None) or gained (before
    None) from a list such as the inventory."""

    field: str
    before: object
    after: object

    def __str__(self) -> str:
        if self.after is None:
            return f"{self.field}: lost {self.before!r}"
        if self.before is None:
            return f"{self.field}: gained {self.after!r}"
        return f"{self.field}: {self.before!r} -> {self.after!r}"


def diff(before: Snapshot, after: Snapshot, ignore=VOLATILE) -> list[Change]:
    out: list[Change] = []
    for f in fields(Snapshot):
        if f.name in ignore:
            continue
        a, b = getattr(before, f.name), getattr(after, f.name)
        if f.name == "containers":
            for key in sorted(set(a) | set(b)):
                out += _multiset(f"container {key}", a.get(key, ()), b.get(key, ()))
        elif isinstance(a, dict):
            out += [Change(f"{f.name}.{k}", a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
        elif isinstance(a, tuple):
            out += _multiset(f.name, a, b)
        elif a != b:
            out.append(Change(f.name, a, b))
    return out


def _multiset(name: str, a, b) -> list[Change]:
    ca, cb = Counter(a), Counter(b)
    return ([Change(name, x, None) for x in sorted((ca - cb).elements())]
            + [Change(name, None, x) for x in sorted((cb - ca).elements())])


# --- parsers (pure: tested on captured text) -----------------------------------------------------------------------

def _int(pattern: str, text: str, default: int = 0) -> int:
    m = re.search(pattern, text, re.M)
    return int(m.group(1)) if m else default


def parse_score(text: str) -> dict:
    """act_info.cpp do_score."""
    out: dict = {}
    m = re.search(r"^You are: (\w+)(.*)\.$", text, re.M)
    if m:
        out["name"], out["title"] = m.group(1), m.group(2).strip()
    out["level"] = _int(r"Level: (\d+)", text)
    if m := re.search(r"Race: (\S+)\s+Class: (\S+)", text):
        out["race"], out["cls"] = m.groups()
    if m := re.search(r"Sex: (\S+)\s+Position: (\S+)", text):
        out["sex"], out["position"] = m.groups()
    if m := re.search(r"Items: (\d+) / \d+\s+Weight: (\d+) / \d+", text):
        out["items"], out["weight"] = int(m.group(1)), int(m.group(2))
    out["gold"] = _int(r"^Gold: (\d+)", text)
    out["wimpy"] = _int(r"Wimpy: (\d+)", text)
    out["xp"] = _int(r"Score: (\d+)", text)
    if m := re.search(r"Hit: (-?\d+) / (\d+)\s+Mana: (-?\d+) / (\d+)\s+Move: (-?\d+) / (\d+)", text):
        out["hp"], out["max_hp"], out["mana"], out["max_mana"], out["moves"], out["max_moves"] = map(int, m.groups())
    if m := re.search(r"Hit roll: (-?\d+)\s+Damage roll: (-?\d+)", text):
        out["hitroll"], out["damroll"] = int(m.group(1)), int(m.group(2))
    out["stats"] = {k[:3].lower(): f"{a} ({b})" for k, a, b in
                    re.findall(r"(Strength|Intelligence|Wisdom|Dexterity|Constitution): (\d+) \((\d+)\)", text)}
    out["armour"] = {kind: how for how, kind in
                     re.findall(r"^You are: (.+?) to (piercing|bashing|slashing|magic)\.$", text, re.M)}
    out["practices"] = _int(r"Practices: (\d+)", text)
    out["trains"] = _int(r"Training sessions: (\d+)", text)
    out["alignment"] = _int(r"Alignment: \S+ \((-?\d+)\)", text)
    return out


_COUNT = re.compile(r"^\(\s*(\d+)\)\s+(.*)$")


def parse_items(text: str, header: str) -> tuple:
    """The objects listed after ``header`` (inventory's "You are carrying:", "A bag contains:"), one entry per
    object: combined lines ("( 2) a bread", act_info.cpp show_list_to_char) count as two."""
    lines = text.split("\n")
    start = next((i for i, ln in enumerate(lines) if re.search(header, ln)), None)
    if start is None:
        return ()
    out = []
    for ln in lines[start + 1:]:
        if not ln.strip():
            continue
        item = ln.strip()
        if not ln.startswith(" ") and not _COUNT.match(item):
            break
        if item == "Nothing.":
            break
        if m := _COUNT.match(item):
            out += [m.group(2)] * int(m.group(1))
        else:
            out.append(item)
    return tuple(sorted(out))


def parse_equipment(text: str) -> tuple:
    """act_info.cpp do_equipment: "<worn on body>      a leather jerkin"."""
    return tuple(sorted(f"{slot} {item.strip()}" for slot, item in re.findall(r"^(<[^>]+>)\s+(.+)$", text, re.M)))


_AFFECT = re.compile(r"^(?:Spell|Skill): '([^']+)'(.*?)(?: for (\d+) hours?)?\.$", re.M)


def parse_affects(text: str) -> tuple[tuple, dict]:
    """act_info.cpp do_affected: "Spell: 'armor' modifies armor class by -20 for 24 hours." (the effect from level
    20). Returns the affects without their durations, and the hours left of each."""
    affects, hours = [], {}
    for name, effect, h in _AFFECT.findall(text):
        effect = effect.strip()
        affects.append(f"{name}: {effect}" if effect else name)
        if h:
            hours[f"{name}: {effect}" if effect else name] = int(h)
    return tuple(sorted(affects)), hours


def parse_practice(text: str) -> dict:
    """act_info.cpp do_practice: three columns of "armor               80%"."""
    return {n.strip(): int(p) for n, p in re.findall(r"([a-z][a-z' -]*?)\s+(\d+)%", text)}


def parse_autolist(text: str) -> tuple[dict, tuple]:
    """act_info.cpp do_autolist: a table of toggles, then a sentence per other setting."""
    toggles = {k.strip(): v for k, v in re.findall(r"^([a-zA-Z][a-zA-Z ]*?)\s+(ON|OFF)\s*$", text, re.M)}
    settings = tuple(ln.strip() for ln in text.split("\n")
                     if ln.strip().endswith(".") and not re.search(r"\s(ON|OFF)\s*$", ln))
    return toggles, settings


def parse_stat_char(text: str) -> dict:
    """act_wiz.cpp do_mstat (``stat char``): the room vnum and the act and comm flags."""
    out: dict = {"room_vnum": _int(r"Room: (\d+)", text)}
    for key, label in (("act", "Act"), ("comm", "Comm")):
        m = re.search(rf"^{label}: (.*)$", text, re.M)
        out[key] = tuple(sorted(m.group(1).split())) if m else ()
    return out


def parse_look_room(text: str) -> str:
    return next((ln.strip() for ln in text.split("\n") if ln.strip()), "")


# --- reading a snapshot from a live bot ---------------------------------------------------------------------------

class SnapshotError(Exception):
    pass


async def _cmd(bot: Bot, command: str, expect: str | None, timeout: float = 25) -> str:
    """Send one command after draining what's arrived unprompted, so its reply is the next thing read."""
    await bot.conn.drain_output(0.3)
    r = await bot.do(command, expect=expect, timeout=timeout)
    if not r.complete:
        raise SnapshotError(f"{bot.name}: no reply to {command!r}: {r.text[-300:]!r}")
    return r.text


async def take_snapshot(bot: Bot, director=None, containers=(("bag", ""), ("box", "bag"))) -> Snapshot:
    """Everything the character shows of itself. ``containers``: (keyword, the container it's in or ""); a nested
    one is taken out to look in it and put back."""
    s = Snapshot()
    sc = parse_score(await _cmd(bot, "score", r"Alignment: "))
    for k, v in sc.items():
        setattr(s, k, v)
    s.inventory = parse_items(await _cmd(bot, "inventory", r"You are carrying:"), r"^You are carrying:")
    s.equipment = parse_equipment(await _cmd(bot, "equipment", r"You are using:"))
    s.affects, s.affect_hours = parse_affects(await _cmd(bot, "affect", r"You are affected by:[\s\S]*\n"))
    s.skills = parse_practice(await _cmd(bot, "practice", r"practice sessions? left"))
    s.toggles, s.settings = parse_autolist(await _cmd(bot, "autolist", r"action\s+status[\s\S]*\.\n"))
    s.room = parse_look_room(await _cmd(bot, "look", None))
    for kw, parent in containers:
        s.containers[f"{parent}/{kw}" if parent else kw] = await _look_in(bot, kw, parent)
    if director is not None:
        await director.bot.conn.drain_output(0.3)
        st = parse_stat_char(await director.do(f"stat char {bot.name}", expect=r"Long  description|They aren't"))
        s.room_vnum, s.act, s.comm = st["room_vnum"], st["act"], st["comm"]
    return s


_LOOK_IN = r"contains:|It is empty|It is closed|do not see|not a container"
_GET_PUT = r"You get|You put|You do not see|You can't|isn't|aren't|You have no|Nothing"


async def _look_in(bot: Bot, kw: str, parent: str) -> tuple:
    if parent:
        got = await _cmd(bot, f"get {kw} {parent}", _GET_PUT)
        if "You get" not in got:
            return ("(missing)",)
    try:
        return parse_items(await _cmd(bot, f"look in {kw}", _LOOK_IN), r"contains:$")
    finally:
        if parent:
            await _cmd(bot, f"put {kw} {parent}", _GET_PUT)


# --- setting the stage --------------------------------------------------------------------------------------------

# (vnum, what to do with it once given): Midgaard objects (area/midgaard.are)
GEAR = (
    (3022, "wield sword"),  # a long sword
    (3060, "wear jerkin"),  # a leather jerkin
    (3061, "wear cap"),  # a leather cap
    (3043, "wear ring"),  # a ring of protection
    (3031, "hold lantern"),  # a hooded brass lantern: the light
    (3032, None),  # a bag
    (3033, None),  # a box, into the bag
    (3011, "put bread box"),  # a bread, into the box
    (3042, "put scroll box"),  # a scroll of recall, into the box
    (3083, "put cure bag"),  # a potion of cure light wounds, into the bag
    (3089, None),  # a potion of armor, carried
    (3162, None),  # a map of Midgaard (value[0] 1: saved)
    (3120, None),  # a key: never saved (save.cpp fwrite_one_obj)
    (3388, None),  # the Arbiter's shield, level 86: too high to be saved (save.cpp fwrite_one_obj)
)
SKILLS = {"armor": 85, "bless": 85, "mace": 60, "cure light": 55, "sanctuary": 40}
GOLD = 4321
TITLE = "the Unforgotten"
ROOM = 3014  # Market Square
OBJ_KEY, OBJ_MAP, OBJ_CONTAINER = 18, 28, 15  # ObjectType (xania_explorer's type codes)


def unsaved_reasons(world, vnums, level: int) -> dict[str, str]:
    """Short description -> why save.cpp won't write it (fwrite_one_obj, save.cpp:202)."""
    out = {}
    for v in vnums:
        o = world.objects.get(v)
        if o is None:
            continue
        if o.type == OBJ_KEY:
            out[o.short_descr] = "keys are never saved (save.cpp:202 fwrite_one_obj)"
        elif o.type == OBJ_MAP and not o.values[0]:
            out[o.short_descr] = "maps with value[0] 0 aren't saved (save.cpp:202 fwrite_one_obj)"
        elif level < o.level - 2 and o.type != OBJ_CONTAINER:
            out[o.short_descr] = (f"level {o.level} object on a level {level} character: more than 2 levels above "
                                  f"isn't saved (save.cpp:202 fwrite_one_obj, \"scupper storage characters\")")
    return out


async def stage(director, bot: Bot, level: int = LEVEL) -> list[str]:
    """Build the rich character. Returns notes on anything that didn't take."""
    notes = []
    name = bot.name
    await director.bring(name)
    await director.advance(name, level)
    await director.set_char(name, "gold", GOLD)
    for skill, pct in SKILLS.items():
        await director.set_skill(name, skill, pct)
    for vnum, use in GEAR:
        r = await director.give_obj(name, vnum)
        if "You give" not in r:
            notes.append(f"giving {vnum}: {r.strip()[:80]}")
    await bot.conn.drain_output(0.5)
    for vnum, use in GEAR:
        if use:
            await _cmd(bot, use, None)
    await _cmd(bot, "put box bag", _GET_PUT)  # once it's filled
    for spell, ok in (("armor", r"protecting you|already protected"), ("bless", r"righteous|already blessed")):
        for _ in range(8):
            out = await _cmd(bot, f"cast {spell}", r"concentration|" + ok + r"|You can't|don't know|enough mana")
            if re.search(ok, out):
                break
        else:
            notes.append(f"couldn't cast {spell}: {out.strip()[:80]}")
    await _cmd(bot, f"title {TITLE}", r"Ok\.")
    await _cmd(bot, "wimpy 20", r"Wimpy set")
    await _cmd(bot, "autoexit", r"Exits will")  # on by default (save.cpp try_load_player): now off
    await _cmd(bot, "autosplit", r"split")  # off by default: now on
    await _cmd(bot, "compact", r"[Cc]ompact")
    await director.do(f"transfer {name} {ROOM}", expect=r"Ok\.|They aren't|You")
    await bot.conn.drain_output(0.5)
    await _cmd(bot, "rest", r"You rest|You sit|already")
    return notes


# --- entering and leaving -----------------------------------------------------------------------------------------

async def quit_cleanly(bot: Bot, timeout: float = 30) -> str:
    """``quit`` and wait for do_quit's farewell: a quit sent while lagged (``save`` lags, act_comm.cpp do_save)
    is queued, and closing the socket before it runs would leave the character link-dead instead."""
    await bot.conn.drain_output(0.3)
    await bot.conn.send("quit")
    try:
        before, _ = await bot.conn.expect(r"You quit reality", timeout=timeout)
    finally:
        with contextlib.suppress(Exception):
            await bot.conn.drain_output(0.5)
        await bot.close()
    return before


async def save(bot: Bot) -> None:
    await _cmd(bot, "save", r"To Save is wisdom")


def _mud_pids(mud) -> str:
    d = shlex.quote(mud.data_dir)
    return f"P=$(cat {d}/xania.pid); C=$(pgrep -P $P -x xania); "


def kill_xania(mud) -> str:
    """kill -9 the xania process (under gdb it's gdb's child)."""
    return mud.run(_mud_pids(mud) + 'kill -9 ${C:-$P}; echo killed ${C:-$P}', check=False)


async def wait_dead(mud, seconds: float = 20) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not mud.alive():
            return True
        await asyncio.sleep(0.5)
    return False


def pfile_mtime(mud, name: str) -> int:
    out = mud.run(f"stat -c %Y {shlex.quote(mud.data_dir)}/player/{name.capitalize()} 2>/dev/null", check=False)
    return int(out.strip() or 0)


# --- explaining differences ---------------------------------------------------------------------------------------

LIST_FIELDS = ("inventory", "equipment", "container")


def explain(change: Change, unsaved: dict[str, str], dropped: bool) -> str | None:
    """Why the code makes ``change`` expected, or None. ``unsaved``: short description -> why save.cpp skips it;
    ``dropped``: some unsaved object went missing in this trip (so the item count and weight change too)."""
    name = change.field.split(": ", 1)[-1]
    if change.after is None and name.startswith(LIST_FIELDS):
        reason = next((r for short, r in unsaved.items() if short in str(change.before)), None)
        if reason:
            return reason
    if name in ("items", "weight") and dropped:
        return "follows from the unsaved objects above"
    return None


SEVERE = ("inventory", "equipment", "container", "gold", "level", "xp", "skills", "practices", "trains", "max_")


@dataclass
class Anomaly:
    key: str  # e.g. "duplicate-character"
    title: str
    detail: str = ""


@dataclass
class TripResult:
    trip: str
    unexpected: list[Change] = field(default_factory=list)
    expected: list[tuple[Change, str]] = field(default_factory=list)
    lost_unsaved: list[Change] = field(default_factory=list)  # crash: what changed after the last save
    anomalies: list[Anomaly] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    crash: str = ""  # an unexpected crash's report
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)

    def judge(self, before: Snapshot, after: Snapshot, unsaved: dict[str, str], label: str = "") -> None:
        """Sort the differences into expected (explained by the code) and unexpected. ``label`` names a stage of
        a trip with more than one ("immediate: ")."""
        changes = diff(before, after)
        dropped = any(explain(c, unsaved, False) for c in changes if c.after is None)
        for c in changes:
            c = Change(f"{label}{c.field}", c.before, c.after) if label else c
            why = explain(c, unsaved, dropped)
            if why:
                self.expected.append((c, why))
            else:
                self.unexpected.append(c)
        self.before.setdefault(label or "-", before.to_dict())
        self.after[label or "-"] = after.to_dict()


def findings_for(result: TripResult) -> list:
    """One finding per changed field (all its changes together), per anomaly, and for a crash."""
    from .findings import Finding, crash_finding

    out = []
    repro = f"python -m xania_sim persist --trip {result.trip}"
    by_field: dict[str, list[Change]] = {}
    for c in result.unexpected:
        base = c.field.split(": ", 1)[-1]
        base = base if base.startswith(("skills.", "toggles.", "stats.", "armour.")) else base.split(".")[0]
        by_field.setdefault(base, []).append(c)
    for base, cs in by_field.items():
        severe = base.startswith(SEVERE)
        out.append(Finding("persist", f"persist:{result.trip}:{base}",
                           f"{base} changed across a {result.trip} round trip", "high" if severe else "medium",
                           "\n".join(str(c) for c in cs), repro,
                           {"trip": result.trip, "changes": [[c.field, repr(c.before), repr(c.after)] for c in cs]}))
    for a in result.anomalies:
        out.append(Finding("persist", f"persist:{result.trip}:{a.key}", a.title, "high", a.detail, repro,
                           {"trip": result.trip}))
    if result.crash:
        out.append(crash_finding(result.crash, repro, f"persist round trip {result.trip}"))
    return out


# --- the round trips ----------------------------------------------------------------------------------------------

class Rig:
    """The test MUD, the director and the character under test."""

    def __init__(self, mud, name: str, transcripts: Path | None = None):
        self.mud, self.name, self.transcripts = mud, name, transcripts
        self.director = None
        self.bot: Bot | None = None
        self.unsaved: dict[str, str] = {}
        self.bug_log = ""

    def new_bot(self) -> Bot:
        return Bot(self.name, PASSWORD, host=self.mud.host, port=self.mud.port, transcript_dir=self.transcripts)

    async def open(self) -> list[str]:
        from . import world as W
        from .director import Director

        self.director = await Director.create(self.mud)
        self.bot = self.new_bot()
        await self.bot.enter(Profile(cls="cleric"))
        notes = await stage(self.director, self.bot)
        self.unsaved = unsaved_reasons(W.load(), [v for v, _ in GEAR], LEVEL)
        return notes

    async def snap(self, bot: Bot | None = None) -> Snapshot:
        return await take_snapshot(bot or self.bot, self.director)

    async def login(self) -> Bot:
        self.bot = self.new_bot()
        await asyncio.wait_for(self.bot.enter(), 60)
        return self.bot

    def crash_check(self) -> str:
        """The report of a crash, if xania died or AddressSanitizer spoke."""
        if not self.mud.alive() or "ERROR: AddressSanitizer" in self.mud.log("xania"):
            return self.mud.crash_report()
        return ""

    def keep_log(self) -> None:
        """Keep xania's log before a restart rotates it (for its BUG lines)."""
        self.bug_log += self.mud.log("xania")

    async def restart(self) -> None:
        from .director import Director

        self.keep_log()
        for b in (self.bot, self.director.bot if self.director else None):
            if b:
                with contextlib.suppress(Exception):
                    await b.close()
        await self.mud.restart()
        self.director = await Director.create(self.mud)
        await self.login()

    async def where_count(self) -> int:
        """How many characters by this name are in its room (a duplicate would show twice)."""
        await self.director.bot.conn.drain_output(0.3)
        r = await self.director.do(f"at {self.name} look", expect=None)
        return sum(1 for ln in r.split("\n") if re.search(rf"\b{self.name}\b", ln) and " here" in ln)

    async def sockets(self) -> list[str]:
        await self.director.bot.conn.drain_output(0.3)
        r = await self.director.do(f"sockets {self.name}", expect=r"user|No one by that name")
        return [ln.strip() for ln in r.split("\n") if self.name in ln and ln.lstrip().startswith("[")]

    async def gone(self) -> bool:
        await self.director.bot.conn.drain_output(0.3)
        r = await self.director.do(f"stat char {self.name}", expect=r"Long  description|They aren't")
        return "They aren't" in r


async def trip_quit(rig: Rig) -> TripResult:
    res = TripResult("quit")
    before = await rig.snap()
    await quit_cleanly(rig.bot)
    if not await rig.gone():
        res.anomalies.append(Anomaly("still-in-world", "the character stayed in the world after quit"))
    bot = await rig.login()
    if bot.reconnected:
        res.anomalies.append(Anomaly("quit-reconnected", "logging in after quit took over a link-dead character"))
    res.judge(before, await rig.snap(), rig.unsaved)
    return res


async def trip_restart(rig: Rig) -> TripResult:
    """``save``, then a change the explicit save didn't see (do_shutdown's ``force all save`` should catch it),
    then ``shutdown`` and a restart."""
    res = TripResult("restart")
    await save(rig.bot)
    await rig.director.set_char(rig.name, "gold", GOLD + 7)
    before = await rig.snap()
    await rig.director.bot.conn.send("shutdown")
    if not await wait_dead(rig.mud, 30):
        res.notes.append("xania was still running 30 s after shutdown; stopped it")
    if rig.mud.crashed():
        res.crash = rig.mud.crash_report()
    await rig.restart()
    res.judge(before, await rig.snap(), rig.unsaved)
    return res


async def trip_crash(rig: Rig, autosave_minutes: float = 0) -> TripResult:
    """``save``, then changes (gold, a skill, a title, standing up, a dropped potion), then kill -9. What's lost is
    what changed after the save; any other difference from the saved state is a finding."""
    res = TripResult("crash")
    await save(rig.bot)
    saved = await rig.snap()
    if autosave_minutes:
        res.notes += await autosave_probe(rig, autosave_minutes)
        saved = await rig.snap()
    await rig.director.set_char(rig.name, "gold", saved.gold + 1000)
    await rig.director.set_skill(rig.name, "mace", 70)
    await _cmd(rig.bot, "stand", r"You stand|You wake|already")
    await _cmd(rig.bot, "title the Doomed", r"Ok\.")
    await _cmd(rig.bot, "drop potion", r"You drop|You do not have")
    changed = await rig.snap()
    t_save = pfile_mtime(rig.mud, rig.name)
    res.notes.append(kill_xania(rig.mud).strip())
    t_kill = int(time.time())
    if not await wait_dead(rig.mud):
        res.notes.append("xania still alive 20 s after kill -9")
    if "ERROR: AddressSanitizer" in rig.mud.log("xania"):
        res.crash = rig.mud.crash_report()
    await rig.restart()
    after = await rig.snap()
    res.judge(saved, after, rig.unsaved)
    res.lost_unsaved = diff(changed, after)
    if t_save:
        res.notes.append(f"the player file was last written about {t_kill - t_save} s before the kill")
    return res


async def autosave_probe(rig: Rig, minutes: float) -> list[str]:
    """Watch the player file's mtime while the character stays active (idling to limbo also saves:
    update.cpp move_idle_char_to_limbo). The code: one autosave per 30 ticks of 30 s."""
    start, last = time.monotonic(), pfile_mtime(rig.mud, rig.name)
    seen, pinged = [], start
    while time.monotonic() - start < minutes * 60:
        await asyncio.sleep(10)
        m = pfile_mtime(rig.mud, rig.name)
        if m != last:
            seen.append(round(time.monotonic() - start))
            last = m
        if time.monotonic() - pinged > 60:  # stay active: idle_timer_ticks resets on input
            await _cmd(rig.bot, "score", r"Alignment: ")
            await rig.director.do("score", expect=r"Level: ")
            pinged = time.monotonic()
    gaps = [b - a for a, b in zip(seen, seen[1:])]
    return [f"autosave probe ({minutes:g} min): player file rewritten at {seen} s, gaps {gaps} s; the code: every "
            f"{SAVE_EVERY_TICKS} ticks x {TICK_SECONDS} s = {SAVE_EVERY_TICKS * TICK_SECONDS} s"]


async def trip_linkdead(rig: Rig, wait: float = 70) -> TripResult:
    res = TripResult("linkdead")
    before = await rig.snap()
    t0 = pfile_mtime(rig.mud, rig.name)
    await asyncio.sleep(1.1)  # mtimes are in whole seconds
    await rig.bot.close()
    await asyncio.sleep(2)
    if await rig.gone():
        res.anomalies.append(Anomaly("linkdead-gone", "a link-dead character left the world at once"))
    if socks := await rig.sockets():
        res.notes.append(f"still has a socket after the drop: {socks}")
    res.notes.append("dropping the link saved the player file (MudImpl.cpp PACKET_DISCONNECT)"
                     if pfile_mtime(rig.mud, rig.name) != t0 else "dropping the link didn't save the player file")
    await asyncio.sleep(wait)
    bot = await rig.login()
    res.notes.append(f"after {wait:g} s link-dead: {'Reconnecting.' if bot.reconnected else 'a fresh login'}")
    if not bot.reconnected:
        res.anomalies.append(Anomaly("linkdead-not-reconnected", f"logging in {wait:g} s after dropping the link "
                                     "didn't reconnect to the link-dead character"))
    after = await rig.snap()
    res.judge(before, after, rig.unsaved, f"after {wait:g}s: ")
    # drop and come straight back, before or while xania handles the disconnect
    await rig.bot.close()
    bot = await rig.login()
    res.notes.append(f"immediate: {'Reconnecting.' if bot.reconnected else 'a fresh login'}")
    if (n := await rig.where_count()) != 1:
        res.anomalies.append(Anomaly("duplicate-character", f"{n} copies of the character after an immediate "
                                     "reconnect"))
    res.judge(after, await rig.snap(), rig.unsaved, "immediate: ")
    return res


async def _refuse_second_login(rig: Rig, res: TripResult) -> None:
    """A second login that answers N to "connect anyway?": the first should carry on."""
    from .telnet import Closed, Connection, Timeout

    conn = await Connection.open(rig.mud.host, rig.mud.port)
    try:
        await conn.expect("State thy name", timeout=10)
        await conn.send(rig.name)
        await conn.expect(r"Password:", timeout=10)
        await conn.send(PASSWORD)
        await conn.expect(r"connect anyway \(Y/N\)\?", timeout=10)
        await conn.send("n")
        await conn.expect(r"Name:", timeout=10)
        res.notes.append("second login answering N: back to Name:")
    except (Timeout, Closed) as e:
        res.anomalies.append(Anomaly("double-no", "a second login answering N didn't get the break-connect prompt",
                                     str(e)[:300]))
    finally:
        await conn.close()
    try:
        await _cmd(rig.bot, "score", r"Alignment: ", timeout=10)
    except (SnapshotError, Closed, Timeout) as e:
        res.anomalies.append(Anomaly("double-no-kicked", "answering N to a second login disturbed the first", str(e)))


async def trip_double(rig: Rig) -> TripResult:
    from .telnet import Closed, Timeout

    res = TripResult("double")
    before = await rig.snap()
    await _refuse_second_login(rig, res)
    # a second login that answers Y takes the character over
    old = rig.bot
    new = await rig.login()
    res.notes.append(f"second login answering Y: {'Reconnecting.' if new.reconnected else 'a fresh login'}")
    try:
        r = await old.do("look", timeout=3)
        res.anomalies.append(Anomaly("double-old-alive", "the first connection still plays after a takeover",
                                     r.text[:200]))
    except (Closed, Timeout, OSError):
        res.notes.append("the first connection was closed")
    await old.close()
    if (n := await rig.where_count()) != 1:
        res.anomalies.append(Anomaly("duplicate-character", f"{n} copies of the character after a takeover"))
    after = await rig.snap()
    res.judge(before, after, rig.unsaved, "takeover: ")
    # two logins at once, from the lobby
    await quit_cleanly(rig.bot)
    bots = [rig.new_bot(), rig.new_bot()]
    outcomes = await asyncio.gather(*(asyncio.wait_for(b.enter(), 40) for b in bots), return_exceptions=True)
    playing = []
    for b, o in zip(bots, outcomes):
        if isinstance(o, BaseException):
            res.notes.append(f"simultaneous login: {type(o).__name__}: {str(o)[:120]}")
            continue
        try:
            await _cmd(b, "score", r"Alignment: ", timeout=8)
            playing.append(b)
        except Exception as e:
            res.notes.append(f"simultaneous login: entered but not playing ({type(e).__name__})")
    res.notes.append(f"simultaneous logins: {len(playing)} of 2 playing; sockets {await rig.sockets()}")
    if (n := await rig.where_count()) != 1:
        res.anomalies.append(Anomaly("duplicate-character", f"{n} copies of the character after two logins at once"))
    for b in bots:
        if b not in playing[:1]:
            await b.close()
    if playing:
        rig.bot = playing[0]
        res.judge(after, await rig.snap(), rig.unsaved, "simultaneous: ")
    else:
        await rig.login()
    return res


# --- the run ------------------------------------------------------------------------------------------------------

@dataclass
class PersistReport:
    results: list[TripResult] = field(default_factory=list)
    stage_notes: list[str] = field(default_factory=list)
    findings: list = field(default_factory=list)
    seconds: float = 0.0
    run_dir: Path | None = None


async def _one_trip(rig: Rig, trip: str, linkdead_wait: float, autosave_minutes: float) -> TripResult:
    if trip == "quit":
        return await trip_quit(rig)
    if trip == "restart":
        return await trip_restart(rig)
    if trip == "crash":
        return await trip_crash(rig, autosave_minutes)
    if trip == "linkdead":
        return await trip_linkdead(rig, linkdead_wait)
    if trip == "double":
        return await trip_double(rig)
    raise ValueError(f"unknown trip {trip!r}")


async def persist(trips=TRIPS, port: int = 9130, record: bool = True, linkdead_wait: float = 70,
                  autosave_minutes: float = 0) -> PersistReport:
    from . import world as W
    from .findings import bug_line_findings
    from .names import bot_names, mob_words
    from .server import TestMud

    rep = PersistReport(run_dir=Path("runs") / f"persist-{time.strftime('%Y%m%d-%H%M%S')}")
    rep.run_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    [name] = bot_names("keeper", 1, mob_words(W.load()))
    async with TestMud(port=port) as mud:
        rig = Rig(mud, name, rep.run_dir)
        rep.stage_notes = await rig.open()
        for trip in trips:
            try:
                r = await _one_trip(rig, trip, linkdead_wait, autosave_minutes)
            except Exception as e:  # a trip that broke off: say where, and carry on with a fresh login
                r = TripResult(trip, notes=[f"stopped: {type(e).__name__}: {str(e)[:300]}"])
                r.crash = rig.crash_check()
                if not r.crash:
                    with contextlib.suppress(Exception):
                        await rig.login()
            r.crash = r.crash or rig.crash_check()
            rep.results.append(r)
            if r.crash:
                break
        rig.keep_log()
        with contextlib.suppress(Exception):
            await quit_cleanly(rig.bot)
        with contextlib.suppress(Exception):
            await rig.director.close()
    for r in rep.results:
        rep.findings += findings_for(r)
    rep.findings += bug_line_findings(rig.bug_log, f"python -m xania_sim persist --trip {','.join(trips)}")
    rep.seconds = time.monotonic() - t0
    (rep.run_dir / "persist.json").write_text(json.dumps(
        {"stage": rep.stage_notes, "results": [_result_json(r) for r in rep.results]}, indent=1, default=repr),
        encoding="utf-8")
    if record:
        _record(rep, trips)
    return rep


def _result_json(r: TripResult) -> dict:
    return {"trip": r.trip, "unexpected": [str(c) for c in r.unexpected],
            "expected": [[str(c), why] for c, why in r.expected], "lost_unsaved": [str(c) for c in r.lost_unsaved],
            "anomalies": [asdict(a) for a in r.anomalies], "notes": r.notes, "crash": r.crash,
            "before": r.before, "after": r.after}


def _record(rep: PersistReport, trips) -> None:
    from .findings import Journal
    from .repo import GameRepo
    from .store import Lore

    v = GameRepo().version()
    lore = Lore()
    j = Journal(lore.db)
    run_id = j.start_run("persist", f"Persistence round trips: {', '.join(trips)}", v.commit, v.dirty)
    for f in rep.findings:
        j.record(run_id, f, v.commit)
    j.finish_run(run_id, trips=list(trips), seconds=round(rep.seconds), findings=len(rep.findings),
                 crashed=any(r.crash for r in rep.results))
    lore.close()


def format_report(rep: PersistReport) -> str:
    out = []
    if rep.stage_notes:
        out.append("stage: " + "; ".join(rep.stage_notes))
    for r in rep.results:
        verdict = "CRASH" if r.crash else ("DIFFERENCES" if r.unexpected or r.anomalies else "ok")
        out.append(f"== {r.trip}: {verdict}")
        out += [f"   unexpected  {c}" for c in r.unexpected]
        out += [f"   anomaly     {a.title} {a.detail}".rstrip() for a in r.anomalies]
        out += [f"   expected    {c}  [{why}]" for c, why in r.expected]
        out += [f"   rolled back to the save (expected: changed after it)  {c}" for c in r.lost_unsaved]
        out += [f"   note        {n}" for n in r.notes]
        if r.crash:
            out.append("   " + "\n   ".join(r.crash.splitlines()[:25]))
    out.append(f"{len(rep.findings)} findings in {rep.seconds:.0f} s; details in {rep.run_dir}/persist.json")
    return "\n".join(out)

"""``python -m xania_sim fuzz``: a deliberate command fuzzer for the test MUD.

Both crashes found so far were accidents: ``get all corpse`` (act_obj.cpp do_get reads ``arg1[3]`` past the end of
"all", src/act_obj.cpp:707) and a quit landing on a tick (churn.py). This drives every command on purpose, each with
a battery of awkward arguments, and watches for a crash (``mud.alive()``), for xania's own ``BUG:`` log lines, and
for commands that take a suspiciously long time.

The command list comes from the Xania source: ``add_command("name", do_x, Position::Type::Pos, LEVEL, ...)`` in
src/InterpreterImpl.cpp (InterpreterImpl.hpp: the defaults are position Dead, level 0, show true), plus the social
names from area/Socials.are. A mortal bot runs every command it is high enough for; with ``--immortal`` the director
(level 100, act_wiz.cpp) runs the immortal-only ones too. Before fuzzing, the director stages the mortal (gold, a
weapon, a container, food, skills) and loads a mob into the room so the commands have something to act on.

An explicit skip list (``SKIP``/``IMMORTAL_SKIP``) leaves out commands that would end the session, lock or stop the
MUD, or (in immortal mode) make the director lose control of itself; each entry carries its reason. On a crash the
batch is replayed one command at a time after a restart to find the single command that triggers it.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import parsers as P
from .director import NAME as DIRECTOR_NAME
from .director import Director
from .names import bot_names, mob_words
from .server import TestMud
from .session import Bot, LoginError, Profile
from .telnet import Closed, Timeout

# Level names from Constants.hpp, as InterpreterImpl.cpp's anonymous namespace defines them (MAX_LEVEL = 100).
MAX_LEVEL = 100
LEVELS = {"ML": MAX_LEVEL, "L1": MAX_LEVEL - 1, "L2": MAX_LEVEL - 2, "L3": MAX_LEVEL - 3, "L4": MAX_LEVEL - 4,
          "L5": MAX_LEVEL - 5, "L6": MAX_LEVEL - 6, "L7": MAX_LEVEL - 7, "L8": MAX_LEVEL - 8,
          "IM": MAX_LEVEL - 8, "HE": MAX_LEVEL - 9}  # LEVEL_IMMORTAL = 92, LEVEL_HERO = 91

MORTAL_LEVEL = 60  # the level we advance the mortal bot to; commands needing more run only in --immortal mode

# add_command("name", do_fun, Position::Type::Pos, level, ...). name may be a quoted word or a quoted symbol.
_ADD = re.compile(
    r'add_command\(\s*"((?:[^"\\]|\\.)*)"\s*,\s*(do_\w+)\s*'
    r'(?:,\s*Position::Type::(\w+)\s*)?'
    r'(?:,\s*([A-Za-z0-9_]+)\s*)?'
    r'(?:,\s*CommandLogLevel::\w+\s*)?'
    r'(?:,\s*(true|false)\s*)?'
    r'\)')


@dataclass(frozen=True)
class Command:
    name: str
    func: str
    position: str = "Dead"
    level: int = 0
    show: bool = True


def _level(token: str | None) -> int:
    if not token:
        return 0
    if token in LEVELS:
        return LEVELS[token]
    return int(token) if token.lstrip("-").isdigit() else 0


def parse_commands(src: str) -> list[Command]:
    """Every ``add_command`` in InterpreterImpl.cpp, de-duplicated by name (later wins), first occurrence order kept."""
    out: dict[str, Command] = {}
    for m in _ADD.finditer(src):
        name, func, pos, lvl, show = m.groups()
        out[name] = Command(name, func, pos or "Dead", _level(lvl), show != "false")
    return list(out.values())


def parse_socials(are: str) -> list[str]:
    """Social names from area/Socials.are: the first line of each block between ``#`` separators."""
    out: list[str] = []
    for block in are.split("\n#"):
        for line in block.splitlines():
            line = line.strip()
            if not line or line.lstrip("#").strip() == "SOCIALS":
                continue  # blank lines and the "#SOCIALS" header
            name = line.lstrip("#").strip()
            if re.fullmatch(r"[a-z][a-z'.]*", name):
                out.append(name)
            break  # the social name is the first real line of the block
    return out


def load_commands(src_dir: Path, area_dir: Path) -> tuple[list[Command], list[str]]:
    interp = (src_dir / "InterpreterImpl.cpp").read_text(encoding="utf-8", errors="replace")
    socials_path = area_dir / "Socials.are"
    socials = parse_socials(socials_path.read_text(encoding="utf-8", errors="replace")) if socials_path.exists() else []
    return parse_commands(interp), socials


# -- argument shapes ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Ctx:
    """The names the staged mortal can act on, so fuzzed arguments have real targets."""
    self_name: str
    director_name: str = DIRECTOR_NAME
    mob_kw: str = "dawnstone"
    obj_kw: str = "sword"
    container_kw: str = "bag"
    inside_kw: str = "bread"


LONG = "x" * 500


def arg_shapes(ctx: Ctx, rng: random.Random, combos: int = 2) -> list[str]:
    """The battery of arguments tried against one command. Deterministic for a given ``rng``; one entry per shape
    the task calls for (empty, all/all.x/2.sword, self/own/director/mob/object names, numbers, a long string,
    quotes and unbalanced ones, format-like strings, colour codes, unicode) plus a couple of random combinations."""
    toks = [
        "", "all", "all.x", "2.sword", f"all.{ctx.obj_kw}",
        "self", ctx.self_name, ctx.director_name, ctx.mob_kw, ctx.obj_kw, ctx.container_kw,
        "0", "-1", "999999999", LONG,
        "'", '"', 'say "hi',  # quotes, incl. an unbalanced one
        "$n", "%s%s%s%s%n", "{}", "|R|G|W |w", "汉字テスト",
        f"{ctx.inside_kw} {ctx.container_kw}", f"all {ctx.container_kw}",  # two-argument paths (put/get into container)
    ]
    pool = ["all", ctx.obj_kw, ctx.mob_kw, ctx.container_kw, "0", "-1", "999999999", "%s", "|R", "$n", '"',
            "2.x", ctx.self_name, LONG[:50]]
    for _ in range(combos):
        toks.append(" ".join(rng.choice(pool) for _ in range(rng.randint(2, 3))))
    return toks


def social_shapes(ctx: Ctx, rng: random.Random) -> list[str]:
    """Socials only take a target (Socials.cpp / InterpreterImpl.cpp check_social), so a smaller battery."""
    return ["", "self", ctx.self_name, ctx.director_name, ctx.mob_kw, ctx.obj_kw, "0", LONG, "%s", "$n |R",
            "汉字", rng.choice([f"{ctx.mob_kw} {ctx.mob_kw}", "2.x", "all"])]


# -- skip lists --------------------------------------------------------------------------------------------------

SKIP = {
    "quit": "ends the session", "qui": "quit prefix, ends the session",
    "delete": "deletes the character", "delet": "delete prefix",
    "reboot": "reboots the MUD", "reboo": "reboot prefix",
    "shutdown": "stops the MUD", "shutdow": "shutdown prefix",
    "copyover": "hot-restarts the MUD", "password": "changes the password (could lock us out)",
    "murder": "flagged player-killing", "murde": "murder prefix", "duel": "initiates player-versus-player",
    "save": "pure churn, nothing to find", "setinfo": "rewrites the info screen, pure churn",
}

IMMORTAL_SKIP = {
    "force": "can force the director or others to quit; we drive it explicitly",
    "switch": "switches the director into a mob, losing the connection", "return": "only meaningful after switch",
    "snoop": "redirects another descriptor's output", "freeze": "freezes a player",
    "disconnect": "drops a descriptor", "deny": "denies site access",
    "ban": "bans a site", "permban": "permanently bans a site", "permit": "toggles a site ban",
    "wizlock": "locks the game to mortals", "newlock": "locks out new characters",
    "purge": "could purge the staged actors in the room",
    "slay": "kills the target outright", "sla": "slay prefix", "smite": "heavy damage", "smit": "smite prefix",
    "coma": "incapacitates the target",
    "goto": "moves the director out of the staged room", "at": "runs a command elsewhere",
    "transfer": "teleports players unpredictably", "teleport": "transfer alias",
    "set": "can corrupt the director (e.g. drop its own level), losing immortality",
    "advance": "we level via the director deliberately", "trust": "changes trust levels",
    "string": "edits object/mob strings, could rename the director", "clone": "can duplicate objects without end",
    "load": "we load via the director deliberately",
    "poofin": "sets the entry message, pure churn", "poofout": "sets the exit message, pure churn",
    "log": "toggles per-player logging",
}


def is_skipped(cmd: Command, immortal: bool) -> str | None:
    if cmd.name in SKIP:
        return SKIP[cmd.name]
    if immortal and cmd.name in IMMORTAL_SKIP:
        return IMMORTAL_SKIP[cmd.name]
    return None


# -- the plan ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    scope: str  # "mortal" or "immortal"
    name: str
    arg: str


def build_plan(commands: list[Command], socials: list[str], ctx: Ctx, seed: int, immortal: bool,
               only: set[str] | None) -> tuple[list[Case], dict[str, str]]:
    """The ordered list of (scope, command, argument) cases, and the {command: reason} skip map actually applied.

    Commands run as the mortal if its level allows; the rest run as the director only when ``immortal`` is set.
    Socials are fuzzed as the mortal (always level 0). ``only`` keeps just those command/social names."""
    skipped: dict[str, str] = {}
    names = sorted({c.name for c in commands} | set(socials))
    by_name = {c.name: c for c in commands}
    per_name: list[tuple[str, str, list[str]]] = []  # (scope, name, its shapes) in name order
    for name in names:
        if only is not None and name not in only:
            continue
        cmd = by_name.get(name)
        if cmd is None:  # a social
            scope = "mortal"
        else:
            reason = is_skipped(cmd, immortal)
            if reason:
                skipped[name] = reason
                continue
            if cmd.level <= MORTAL_LEVEL:
                scope = "mortal"
            elif immortal:
                scope = "immortal"
            else:
                continue
        rng = random.Random(f"{seed}:{name}")
        shapes = arg_shapes(ctx, rng) if cmd is not None else social_shapes(ctx, rng)
        per_name.append((scope, name, shapes))
    # Breadth-first: every command's first shape, then every command's second shape, ... so a time-capped run still
    # reaches every command at least once early on. The widest shape set bounds the number of rounds.
    plan: list[Case] = []
    width = max((len(s) for _, _, s in per_name), default=0)
    for k in range(width):
        for scope, name, shapes in per_name:
            if k < len(shapes):
                plan.append(Case(scope, name, shapes[k]))
    return plan, skipped


# -- the run -----------------------------------------------------------------------------------------------------

@dataclass
class Crash:
    command: str
    report: str
    minimal: bool


@dataclass
class FuzzReport:
    tried: int = 0
    commands: int = 0
    skipped: dict[str, str] = field(default_factory=dict)
    crashes: list[Crash] = field(default_factory=list)
    slow: list[tuple[str, float]] = field(default_factory=list)  # (command, seconds)
    bugs: list[str] = field(default_factory=list)  # xania BUG: log messages
    seconds: float = 0.0
    errors: list[str] = field(default_factory=list)


SLOW_SECONDS = 5.0
BATCH = 25
STAGE_OBJS = [(3021, "sword"), (3032, "bag"), (3011, "bread")]  # Midgaard: short sword, a bag, a bread
STAGE_MOB = 3000  # Midgaard: Dawnstone (keyword "dawnstone")


POSITION_CHANGERS = {"sleep", "rest", "sit", "nap", "meditate"}  # leave the bot prone; stand it before the next command
RESYNC_AFTER = {"prompt", "scroll"}  # change how replies end; put the bot prompt back after each


async def _stage(d: Director, bot: Bot, ctx: Ctx) -> None:
    """Give the mortal state to act on: level, gold, all skills, a weapon, a container, food, a mob in the room, and
    one object dropped on the floor (so room-iterating commands such as do_get's "all" path have something to hit)."""
    await d.bring(bot.name)
    await d.advance(bot.name, MORTAL_LEVEL)
    with contextlib.suppress(Exception):
        await d.set_char(bot.name, "gold", 100000)
    await d.set_skill(bot.name, "all", 75)
    for vnum, kw in STAGE_OBJS:
        with contextlib.suppress(Exception):
            await d.give_obj(bot.name, vnum, kw)
    with contextlib.suppress(Exception):
        await d.do(f"load mob {STAGE_MOB}", expect=r"Ok\.|No mob|Syntax")
    with contextlib.suppress(Exception):
        await bot.do("stand", expect=None, timeout=5)
        await bot.do(f"drop {ctx.inside_kw}", expect=None, timeout=5)  # an object on the room floor


async def _connect(mud: TestMud, mortal_name: str, ctx: Ctx, runs: Path) -> tuple[Director, Bot]:
    """A staged director + mortal, for the initial run and after every restart."""
    d = await Director.create(mud)
    bot = Bot(mortal_name, "fuzzpass1", host=mud.host, port=mud.port, transcript_dir=runs, autoloot=False)
    try:
        await bot.enter(Profile(cls="knight"))
    except LoginError:  # already exists from a run before the restart
        bot = Bot(mortal_name, "fuzzpass1", host=mud.host, port=mud.port, transcript_dir=runs, autoloot=False)
        await bot.enter()
    await _stage(d, bot, ctx)
    return d, bot


async def _resync(bot: Bot) -> None:
    """Put back what the bot reads replies by (as Bot.enter sets it): no paging and the machine-readable prompt. A
    fuzzed ``prompt``/``scroll`` (act_info.cpp do_prompt, do_scroll) or a stuck reply would otherwise make every
    later command wait out its timeout."""
    with contextlib.suppress(Exception):
        await bot.conn.send("scroll 0")
        await bot.conn.send(f"prompt {P.PROMPT_FORMAT}")
        await bot.conn.expect(r"Ok - prompt set\.\n", timeout=10)
        await bot.conn.expect(P.PROMPT, timeout=10)


async def _run_case(case: Case, d: Director, bot: Bot, rep: FuzzReport) -> bool:
    """Send one case. Returns False if the send failed outright (a likely crash). Records slow commands, and puts
    back the bot's reading state after commands that change it."""
    actor = bot if case.scope == "mortal" else d.bot
    command = f"{case.name} {case.arg}".rstrip()
    t0 = time.monotonic()
    if case.name in RESYNC_AFTER:  # its reply ends in whatever prompt it set, not ours: send it and resync straight away
        try:
            await actor.conn.send(command)
        except (Closed, OSError) as e:
            rep.errors.append(f"{case.name!r}: {type(e).__name__}: {str(e)[:80]}")
            return False
        await _resync(actor)
        return True
    try:
        r = await actor.do(command, expect=None, timeout=SLOW_SECONDS + 3)
    except (Closed, Timeout, OSError) as e:
        rep.errors.append(f"{case.name!r}: {type(e).__name__}: {str(e)[:80]}")
        return False
    elapsed = time.monotonic() - t0
    if elapsed > SLOW_SECONDS:
        rep.slow.append((command[:80], round(elapsed, 1)))
    if case.name in ("color", "colour") and "more" in r.text:  # do_colour toggles (act_info.cpp): turn it back off
        with contextlib.suppress(Exception):
            await actor.do("colour", expect=r"less COLOURFUL", timeout=5)
    return True


def _repro(cmd: str, immortal: bool) -> str:
    who = "the director (level 100)" if immortal else "a mortal bot"
    return f"fuzz: {who} sent  {cmd}"


async def _find_trigger(mud: TestMud, batch: list[Case], mortal_name: str, ctx: Ctx, runs: Path) -> tuple[str, bool]:
    """After a crash in ``batch``, restart and replay it one command at a time to find the single trigger.

    Returns (command-or-batch-description, isolated?)."""
    await mud.restart()
    d, bot = await _connect(mud, mortal_name, ctx, runs)
    try:
        rep = FuzzReport()
        last = None
        for case in batch:
            if case.scope == "mortal" and case.name != last:
                with contextlib.suppress(Exception):
                    await bot.do("stand", expect=None, timeout=5)
                last = case.name
            await _run_case(case, d, bot, rep)
            if not mud.alive():
                return f"{case.name} {case.arg}".rstrip(), True
    finally:
        with contextlib.suppress(Exception):
            await bot.close()
        with contextlib.suppress(Exception):
            await d.close()
    commands = "; ".join(f"{c.name} {c.arg}".rstrip() for c in batch[-5:])
    return f"(not isolated) last commands: {commands}", False


async def fuzz(seed: int = 0, minutes: float = 30, immortal: bool = False, only: set[str] | None = None,
               port: int = 9110, record: bool = True) -> FuzzReport:
    from .repo import GameRepo

    repo = GameRepo()
    commands, socials = load_commands(repo.src_dir, repo.path / "area")
    runs = Path("runs") / f"fuzz-{time.strftime('%Y%m%d-%H%M%S')}"
    [mortal_name] = bot_names("fuzzer", 1, mob_words(_world_or_empty()))
    ctx = Ctx(self_name=mortal_name)
    plan, skipped = build_plan(commands, socials, ctx, seed, immortal, only)
    rep = FuzzReport(skipped=skipped, commands=len({c.name for c in plan}))
    crashed_names: set[str] = set()  # once a command crashes, skip its remaining shapes (don't keep crashing the MUD)
    t0 = time.monotonic()
    end = t0 + minutes * 60
    async with TestMud(port=port) as mud:
        d, bot = await _connect(mud, mortal_name, ctx, runs)
        i = batch_start = 0
        prone = False  # set when a position-changing command (sleep/rest/sit) left the bot down
        while i < len(plan) and time.monotonic() < end:
            case = plan[i]
            if case.name in crashed_names:
                i += 1
                continue
            if prone and case.scope == "mortal":  # stand up before a command that needs a higher position
                with contextlib.suppress(Exception):
                    await bot.do("stand", expect=None, timeout=5)
                prone = False
            ok = await _run_case(case, d, bot, rep)
            if case.scope == "mortal" and case.name in POSITION_CHANGERS:
                prone = True
            rep.tried += 1
            i += 1
            if not ok or i - batch_start >= BATCH:
                if not mud.alive():
                    report = mud.crash_report()
                    batch = [c for c in plan[batch_start:i] if c.name not in crashed_names]
                    trigger, isolated = await _find_trigger(mud, batch, mortal_name, ctx, runs)
                    rep.crashes.append(Crash(trigger, report, isolated))
                    crashed_names.update(c.name for c in batch) if not isolated else crashed_names.add(trigger.split()[0])
                    await mud.restart()
                    d, bot = await _connect(mud, mortal_name, ctx, runs)
                    prone = False
                else:
                    if not ok:  # alive but the reply never ended in a bot prompt: put the reading state back
                        await _resync(bot if case.scope == "mortal" else d.bot)
                    with contextlib.suppress(Exception):  # keep the mortal alive, standing and out of combat
                        await d.peace()
                        await d.restore(mortal_name)
                        await bot.do("stand", expect=None, timeout=5)
                        prone = False
                batch_start = i
        with contextlib.suppress(Exception):
            await bot.close()
        with contextlib.suppress(Exception):
            await d.close()
        rep.bugs = _bug_messages(mud)
    rep.seconds = time.monotonic() - t0
    if record and (rep.crashes or rep.bugs):
        _record(rep, seed, immortal)
    return rep


def _world_or_empty():
    from . import world as W

    with contextlib.suppress(Exception):
        return W.load()
    return type("Empty", (), {"mobs": {}})()


def _bug_messages(mud: TestMud) -> list[str]:
    from .findings import bug_line_findings

    log = mud.run(f"cat {mud.data_dir}/log/xania*.log 2>/dev/null", check=False)
    return sorted({m for f in bug_line_findings(log) for m in f.evidence.get("lines", [])})


def _record(rep: FuzzReport, seed: int, immortal: bool) -> None:
    from .findings import Journal, bug_line_findings, crash_finding, transcript_tails
    from .repo import GameRepo
    from .store import Lore

    v = GameRepo().version()
    lore = Lore()
    j = Journal(lore.db)
    run_id = j.start_run("fuzz", f"Fuzz: seed {seed}{', immortal' if immortal else ''}", v.commit, v.dirty)
    found = 0
    tails = transcript_tails(Path("runs"))
    for c in rep.crashes:
        f = crash_finding(c.report, _repro(c.command, immortal),
                          f"Command fuzzer (seed {seed}); trigger {'isolated' if c.minimal else 'not isolated'}.",
                          tails)
        j.record(run_id, f, v.commit)
        found += 1
    bug_log = "\n".join(f"[*****] BUG: {m}" for m in rep.bugs)
    for f in bug_line_findings(bug_log, f"fuzz: seed {seed}"):
        j.record(run_id, f, v.commit)
        found += 1
    j.finish_run(run_id, tried=rep.tried, commands=rep.commands, seconds=round(rep.seconds),
                 crashes=len(rep.crashes), bugs=len(rep.bugs), findings=found)
    lore.close()

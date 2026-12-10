"""``python -m xania_sim helps``: does ``help <topic>`` answer for every command, skill, spell, class, race and
common concept a player would look up? A bot asks the test MUD, and the gaps become findings.

How Xania answers (the rules this module copies, so most of it can be predicted from the files alone):
- The help files are the ``#HELPS`` sections of the area files, loaded in ``area.lst`` order (db.cpp:296
  load_helps, Help.cpp:13 Help::load): ``level keywords~ text~``, until the keyword ``$``. A file that isn't in
  area.lst is never loaded.
- ``help <topic>`` (act_info.cpp:1140 do_help) shows the *first* entry, in load order, whose level is at most the
  player's trust and whose keywords match (Help.cpp:35 HelpList::lookup, Help.cpp:25 Help::matches). Matching is
  string_utils.cpp:295 is_name: the whole topic equal to one keyword, or every word of the topic a prefix of some
  keyword. So ``help ar`` shows AREAS, and a later entry with the same keyword is never seen. Keywords split on
  spaces only (ArgParser.cpp:5), so two keywords separated by a line break are one keyword.
- Entries of level >= 0 start with their keyword line; level -1 entries show only their text. No match prints
  "No help on that word." (act_info.cpp:1147).
- Commands and their levels are the ``add_command`` calls in InterpreterImpl.cpp (InterpreterImpl.hpp:44: position,
  level, log level, show); skills, spells and groups are SkillTables.cpp (via Xania Explorer).

Gap kinds (finding kind ``help-<kind>``, signature ``help:<scope>:<kind>:<key>``, so a re-run adds occurrences and
only new gaps show as new). Per topic: missing, wrong-entry (another topic's entry answers, e.g. an earlier entry
shadows its own), stub (very short), mismatch (the live game showed something the files don't predict). Per help
entry: shadowed (no keyword ever reaches it), duplicate (a keyword claimed by several entries), unreachable (a
mortal topic whose only entry is above hero level), bad-ref (a "Syntax:" line naming no command or spell, or a
"see also" naming no help), garbled (a "|" the game swallows as a colour code), orphan (no keyword is a command,
skill, spell, class, race, known topic, nor mentioned by another entry), unloaded (a help file not in area.lst).
"""

from __future__ import annotations

import asyncio
import difflib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

MAX_LEVEL = 100  # Constants.hpp:19
LEVEL_HERO = MAX_LEVEL - 9  # Constants.hpp:20: the highest mortal level
LEVEL_IMMORTAL = MAX_LEVEL - 8  # Constants.hpp:21
LEVEL_NAMES = {"ML": MAX_LEVEL, "IM": LEVEL_IMMORTAL, "HE": LEVEL_HERO} | {f"L{i}": MAX_LEVEL - i for i in range(1, 9)}
NO_HELP = "No help on that word."  # act_info.cpp:1147
STUB_CHARS = 80  # an entry with fewer non-blank characters of text than this is a stub
DIRECTIONS = ("north", "east", "south", "west", "up", "down")  # hidden in "commands", but everyone's first

# Things players look up that aren't a command, skill or spell (and the words newbies try first).
CONCEPTS = ("practice", "train", "alignment", "recall", "autoloot", "notes", "note", "clan", "pk", "experience",
            "exp", "level", "gain", "stats", "strength", "intelligence", "wisdom", "dexterity", "constitution",
            "hit points", "mana", "movement", "armor class", "saves", "death", "corpse", "newbie", "rules", "groups",
            "channels", "races", "classes", "immortal", "pets", "mount", "riding", "hunger", "thirst", "weapons",
            "damage", "wimpy", "prompt", "colour", "socials", "spells", "skills", "money", "gold", "shops", "bank",
            "healer", "quest", "duel", "afk", "tips", "summary", "motd", "credits", "magic", "religion",
            "sacrifice", "position", "flee", "regeneration")

_ADD_COMMAND = re.compile(r'^\s*add_command\("(?P<name>[^"]+)",\s*(?P<fun>\w+)(?:,\s*Position::Type::\w+)?'
                          r'(?:,\s*(?P<level>\w+))?(?:,\s*CommandLogLevel::\w+)?(?:,\s*(?P<show>true|false))?\);', re.M)
_SOURCE_HELP = re.compile(r'(?:\bdo_help\(|help_?\(?\)?\.lookup\()[^;"]*?,\s*"(?P<topic>[^"]+)"\)')
_STRING = re.compile(r'"([^"\\\n]{2,40})"')
_GUARD = re.compile(r"spell it out|full command", re.I)  # do_qui, do_delet, do_smit ...: "spell it out"
_COLOUR = re.compile(r"\|(.)", re.S)
COLOUR_CODES = set("rgybmpcwRGYBMPCW")  # string_utils.cpp:174 decode_colour
_SYNTAX = re.compile(r"^\s*syntax:\s*(?P<rest>.+)$", re.I | re.M)
_SEE = re.compile(r"\bsee\s+(?P<how>also|help)\b(?:\s+on)?:?(?P<rest>[^\n()]*)", re.I)
_HELP_REF = re.compile(r"\bhelp\s+'?(?P<ref>[\w-]+)", re.I)
_QUOTED = re.compile(r"'([^']+)'")
_HIT_RETURN = re.compile(r"\s*\[hit return to continue\]\s*")


# -- the game's matching rules --------------------------------------------------------------------------------------
def split_args(text: str) -> list[str]:
    """ArgParser::shift (ArgParser.cpp:5) until empty: words up to a space (only a space: a line break doesn't end
    one), or 'quoted phrases' / "quoted phrases"; leading whitespace is skipped."""
    out, rest = [], text
    while rest := rest.lstrip():
        term = " "
        if rest[0] in "'\"":
            term, rest = rest[0], rest[1:]
        i = rest.find(term)
        if i < 0:
            out.append(rest)
            break
        out.append(rest[:i])
        rest = rest[i + 1:]
    return out


def is_name(text: str, namelist: str) -> bool:
    """string_utils.cpp:295 is_name: ``text`` equals one name, or each of its words prefixes some name."""
    names = [n.lower() for n in split_args(namelist)]
    whole = text.lower()
    for part in split_args(whole):
        for name in names:
            if whole == name:
                return True
            if part and name.startswith(part):
                break
        else:
            return False
    return True


def strip_colour(text: str) -> str:
    """What colourise_mud_string (string_utils.cpp:201) sends a client without ANSI: a colour code (|W, |w ...)
    vanishes, || is a bar, and a bar before anything else is dropped (|d becomes d)."""
    return _COLOUR.sub(lambda m: "" if m.group(1) in COLOUR_CODES else m.group(1), text)


def lost_bars(text: str) -> list[str]:
    """Bars the game swallows: ``<object|direction>`` shows as ``<objectdirection>``."""
    return [line.strip() for line in text.splitlines()
            if any(m.group(1) not in COLOUR_CODES and m.group(1) != "|" for m in _COLOUR.finditer(line + "\n"))]


def _norm(text: str) -> str:
    return " ".join(strip_colour(text).split()).lower()


# -- help entries -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class HelpEntry:
    level: int
    keywords: str  # as in the file: may hold quotes and line breaks
    text: str
    file: str = ""
    line: int = 0

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(n.lower() for n in split_args(self.keywords))

    @property
    def label(self) -> str:
        return " ".join(self.keywords.split())

    @property
    def where(self) -> str:
        return f"{self.file}:{self.line}"

    @property
    def size(self) -> int:
        return len("".join(strip_colour(self.text).split()))

    def exact(self, topic: str) -> bool:
        return topic.lower() in self.names

    def shown(self) -> str:
        """What do_help sends: the keyword line (level >= 0), then the text."""
        return (self.keywords + "\n" if self.level >= 0 else "") + self.text


def entries_from_world(world) -> list[HelpEntry]:
    """Every help entry of an Explorer World, in the order the game loads them."""
    return [HelpEntry(h.level, h.keywords, h.text, f.filename, h.line) for f in world.files for h in f.helps]


def lookup(entries: list[HelpEntry], trust: int, topic: str) -> HelpEntry | None:
    """HelpList::lookup (Help.cpp:35): the first entry at or below ``trust`` whose keywords match."""
    return next((e for e in entries if e.level <= trust and is_name(topic, e.keywords)), None)


def identify(reply: str, entries: list[HelpEntry]) -> HelpEntry | None:
    """The entry a live ``help`` reply shows (None if it isn't one of ``entries``): the longest match wins, the
    first in load order on a tie (as the game would)."""
    got = _norm(reply)
    best, best_len = None, 0
    for e in entries:
        for want in (_norm(e.shown()), _norm(e.text)):  # "help imotd" leaves out the keyword line
            want = _HIT_RETURN.sub("", want).strip()[:160]  # the session answers these (IMOTD has one), so no echo
            if want and len(want) > best_len and want in got:
                best, best_len = e, len(want)
    return best


def near(entries: list[HelpEntry], topic: str, trust: int = MAX_LEVEL) -> list[str]:
    """Keywords close to a topic that found nothing (a plural, a typo, two keywords glued by a line break)."""
    names = sorted({n for e in entries if e.level <= trust for n in e.names})
    t = topic.lower()
    close = [n for n in names if len(n) >= 4 and (t.startswith(n) or t in n.split())]
    return list(dict.fromkeys(close + difflib.get_close_matches(t, names, n=3, cutoff=0.8)))[:4]


# -- what the game has -----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Command:
    name: str
    level: int
    show: bool = True  # listed by "commands"; hidden ones are aliases, abbreviation guards and mob programs
    fun: str = ""


def parse_commands(cpp: str) -> list[Command]:
    """The ``add_command`` calls of InterpreterImpl.cpp, first registration of each name."""
    out: dict[str, Command] = {}
    for m in _ADD_COMMAND.finditer(cpp):
        lv = m.group("level") or "0"
        level = LEVEL_NAMES.get(lv, int(lv) if lv.lstrip("-").isdigit() else 0)
        out.setdefault(m.group("name"), Command(m.group("name"), level, m.group("show") != "false", m.group("fun")))
    return list(out.values())


def guard_commands(commands: list[Command], sources: dict[str, str]) -> set[str]:
    """Abbreviation guards: ``qui`` only says to spell out ``quit`` (act_comm.cpp do_qui), so it needs no help."""
    out = set()
    for c in commands:
        for text in sources.values():
            if (i := text.find(f"void {c.fun}(")) >= 0:
                if _GUARD.search(text[i:i + 240].split("\n}", 1)[0]):
                    out.add(c.name)
                break
    return out


def source_help_topics(sources: dict[str, str]) -> dict[str, str]:
    """Topics the game itself shows with do_help (the MOTD, the creation menus ...) -> the file asking."""
    out = {}
    for fname, text in sources.items():
        for m in _SOURCE_HELP.finditer(text):
            out.setdefault(m.group("topic").lower(), fname)
    return out


def unloaded_help_files(area_dir: Path, listed: list[str]) -> dict[str, int]:
    """Area files with a #HELPS section that area.lst doesn't load -> how many entries they hold."""
    out = {}
    for p in sorted(area_dir.glob("*.are")):
        if p.name in listed or p.name == "proto.are":
            continue
        text = p.read_text(encoding="latin-1")
        if "#HELPS" in text:
            out[p.name] = len(re.findall(r"^-?\d+ [^\n]*~\s*$", text.split("#HELPS", 1)[1], re.M))
    return out


@dataclass(frozen=True)
class Topic:
    name: str
    category: str  # command, immortal-command, hidden-command, skill, spell, group, class, race, concept, source
    level: int = 0  # the lowest level that can use it (commands) or learn it (skills, spells)


SEVERITY = {"command": "medium", "skill": "medium", "spell": "medium", "class": "medium", "race": "medium",
            "source": "medium", "group": "low", "concept": "low", "hidden-command": "low", "immortal-command": "low",
            "extra": "low"}


@dataclass
class Catalog:
    entries: list[HelpEntry]
    commands: list[Command]
    skills: dict[str, tuple[bool, int | None]]  # name -> (is a spell, lowest level a class learns it)
    groups: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    races: list[str] = field(default_factory=list)
    socials: list[str] = field(default_factory=list)
    source_topics: dict[str, str] = field(default_factory=dict)
    guards: set[str] = field(default_factory=set)
    unloaded: dict[str, int] = field(default_factory=dict)
    source_strings: set[str] = field(default_factory=set)  # every short string literal in src/, lower case

    @classmethod
    def load(cls, checkout: Path | str | None = None) -> Catalog:
        """From the Xania checkout the test MUD runs (default), via Xania Explorer for areas and skill tables."""
        from xania_explorer import api
        from xania_explorer.source.cpp_tables import load_groups, load_skills

        from . import world as W
        from .server import checkout_path

        root = Path(checkout or checkout_path())
        world = W.load(str(root)) if checkout else W.load()
        src = root / "src"
        sources = {p.name: p.read_text(encoding="latin-1") for p in sorted(src.glob("*.cpp"))}
        skills = {}
        for name, s in load_skills(src).items():
            if name == "reserved":
                continue
            levels = [lv for c in api.classes() if (lv := s.learn_level(c)) is not None and lv <= LEVEL_HERO]
            skills[name] = (bool(s.is_spell), min(levels) if levels else None)
        commands = parse_commands(sources["InterpreterImpl.cpp"])
        return cls(entries_from_world(world), commands, skills, list(load_groups(src)), api.classes(),
                   api.pc_races(src), [s.name for f in world.files for s in f.socials], source_help_topics(sources),
                   guard_commands(commands, sources), unloaded_help_files(root / "area", world.load_order),
                   {s.lower() for text in sources.values() for s in _STRING.findall(text)})

    # -- names ----------------------------------------------------------------------------------------------------
    def command_for(self, word: str) -> Command | None:
        """The command a typed word runs: exact, else the first in table order it abbreviates."""
        w = word.lower()
        exact = next((c for c in self.commands if c.name == w), None)
        return exact or next((c for c in self.commands if c.name.startswith(w)), None)

    def skill_for(self, name: str) -> str | None:
        n = name.lower()
        return n if n in self.skills else next((s for s in self.skills if s.startswith(n)), None)

    def topics(self, immortal: bool = False) -> list[Topic]:
        """What a mortal (or, with ``immortal``, an immortal) would look up, without repeats."""
        out: dict[str, Topic] = {}

        def add(name: str, category: str, level: int = 0) -> None:
            out.setdefault(name.lower(), Topic(name.lower(), category, level))

        real = [c for c in self.commands if c.name not in self.guards and c.name.isalpha()
                and not c.name.startswith("mp")]  # mob program commands: NPCs only
        if immortal:
            for c in real:
                if c.level > LEVEL_HERO:
                    add(c.name, "immortal-command", c.level)
            return list(out.values())
        for c in real:
            if c.level <= LEVEL_HERO and (c.show or c.name in DIRECTIONS):
                add(c.name, "command", c.level)
        for name, (spell, level) in sorted(self.skills.items()):
            if level is not None:
                add(name, "spell" if spell else "skill", level)
        for c in self.classes:
            add(c, "class")
        for r in self.races:
            add(r, "race")
        for t in sorted(self.source_topics):
            if t != "imotd":
                add(t, "source")
        for c in real:
            if c.level <= LEVEL_HERO and not c.show:
                add(c.name, "hidden-command", c.level)
        for g in self.groups:
            add(g, "group")
        for t in CONCEPTS:
            add(t, "concept")
        return list(out.values())


# -- classification ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Gap:
    kind: str  # missing, wrong-entry, stub, mismatch, shadowed, duplicate, unreachable, bad-ref, orphan, unloaded
    key: str  # the topic, or the entry's keywords
    title: str
    severity: str
    detail: str = ""
    evidence: dict = field(default_factory=dict, hash=False, compare=False)


def _entry_ev(e: HelpEntry | None) -> dict:
    return {} if e is None else {"keywords": e.label, "level": e.level, "where": e.where, "chars": e.size}


def _related(shown: HelpEntry, topic: str) -> bool:
    """A prefix match that is still about the topic: a plural or longer form (hobbit -> HOBBITS), or a phrase
    whose words are all keywords of the entry (WEAPON CRAFT, unquoted)."""
    t = topic.lower()
    return any(n.startswith(t) for n in shown.names) or all(w in shown.names for w in t.split())


def classify(topic: Topic, shown: HelpEntry | None, entries: list[HelpEntry], trust: int) -> list[Gap]:
    """The gaps for one topic, given the entry the game shows for it (None: "No help on that word.")."""
    sev = SEVERITY.get(topic.category, "low")
    what = f"the {topic.category.replace('-', ' ')} '{topic.name}'"
    exact = [e for e in entries if e.exact(topic.name)]
    if shown is None:
        if exact:
            return []  # above this character's level for now, or immortal-only (reported as unreachable)
        close, docs = near(entries, topic.name), documented_in(entries, topic.name)
        return [Gap("missing", topic.name, f"No help for {what}", sev,
                    f"help {topic.name}: {NO_HELP}" + (f" Documented under: {', '.join(docs)}." if docs else "")
                    + (f" Close keywords: {', '.join(close)}." if close else ""),
                    {"category": topic.category, "near": close, "documented_in": docs})]
    shadowed = [e for e in exact if e.level <= trust and e is not shown]
    if not shown.exact(topic.name) and (shadowed or not _related(shown, topic.name)):
        why = (f"; its own entry ({shadowed[0].label[:60]}, {shadowed[0].where}) comes later and is never shown"
               if shadowed else "; there is no entry of its own")
        return [Gap("wrong-entry", topic.name, f"help {topic.name} shows {shown.label[:50]} instead", sev,
                    f"The first match is {shown.label[:80]} ({shown.where}), by prefix{why}.",
                    {"category": topic.category, "shown": _entry_ev(shown),
                     "own": _entry_ev(shadowed[0]) if shadowed else {}})]
    if shown.size < STUB_CHARS:
        return [Gap("stub", topic.name, f"The help for {what} is a stub ({shown.size} characters)", "low",
                    " ".join(strip_colour(shown.text).split())[:200], {"category": topic.category,
                                                                       "entry": _entry_ev(shown)})]
    return []


def shadowed(entries: list[HelpEntry]) -> list[Gap]:
    """Entries no keyword ever shows: for each of its keywords, an earlier entry the same characters can read
    matches first."""
    out = []
    for e in entries:
        trust = max(e.level, 0)
        if e.names and all(lookup(entries, trust, n) is not e for n in e.names):
            winners = {lookup(entries, trust, n).label[:40] for n in e.names}
            out.append(Gap("shadowed", e.label, f"Help {e.label[:50]} ({e.where}) is never shown", "medium",
                           f"Every keyword finds an earlier entry first: {'; '.join(sorted(winners))}.",
                           {"entry": _entry_ev(e), "winners": sorted(winners)}))
    return out


def duplicates(entries: list[HelpEntry]) -> list[Gap]:
    """Keywords claimed by more than one entry: the game shows only the first a character's level reaches."""
    claims: dict[str, list[HelpEntry]] = defaultdict(list)
    for e in entries:
        for n in dict.fromkeys(e.names):
            claims[n].append(e)
    out = []
    for name, es in sorted(claims.items()):
        if len(es) > 1:
            where = "; ".join(f"{e.label[:40]} (level {e.level}, {e.where})" for e in es)
            out.append(Gap("duplicate", name, f"{len(es)} help entries claim '{name}'", "low",
                           f"Only the first one a character's level reaches is shown: {where}.",
                           {"entries": [_entry_ev(e) for e in es]}))
    return out


def unreachable(entries: list[HelpEntry], mortal_topics: list[Topic]) -> list[Gap]:
    """Mortal topics whose only exact entries are above hero level, so no player ever reads them."""
    out = []
    for t in mortal_topics:
        exact = [e for e in entries if e.exact(t.name)]
        if exact and all(e.level > LEVEL_HERO for e in exact):
            e = exact[0]
            out.append(Gap("unreachable", t.name, f"The help for the {t.category} '{t.name}' is immortal-only "
                           f"(level {e.level})", SEVERITY.get(t.category, "low"),
                           f"{e.label} at {e.where} needs level {e.level}; mortals stop at {LEVEL_HERO}.",
                           {"entry": _entry_ev(e)}))
    return out


def references(text: str) -> list[str]:
    """The help topics an entry points to: "see also X, Y", "see also help X", "see help X", "'help X'"."""
    refs = []
    for m in _SEE.finditer(strip_colour(text)):
        rest = m.group("rest")
        if m.group("how").lower() == "help":
            rest = "help " + rest
        named = []
        if rest.lstrip(" :'\"").lower().startswith("help"):
            named = [r.group("ref") for r in _HELP_REF.finditer(rest)]
        else:
            named = [r.strip().strip(".'\"") for r in re.split(r",|\band\b", rest)]
            named = [r for r in named if r and len(r.split()) <= 2]
        refs += named
    return list(dict.fromkeys(r for r in refs if r and r[0].isalpha()))


def bad_refs(entry: HelpEntry, catalog: Catalog) -> list[str]:
    """Commands, spells and helps an entry names that don't exist."""
    text = strip_colour(entry.text)
    socials = {s.lower() for s in catalog.socials}
    bad = []
    for m in _SYNTAX.finditer(text):
        words = m.group("rest").split()
        word = words[0].strip(".,;:") if words else ""
        if not word or not word[0].isalpha():
            continue
        cmd = catalog.command_for(word)
        if cmd is None and word.lower() not in socials and catalog.skill_for(word) is None:
            bad.append(f"Syntax names no command: {word}")
        elif cmd is not None and cmd.name == "cast":
            q = _QUOTED.search(m.group("rest"))
            spell = q.group(1) if q else (words[1] if len(words) > 1 else "")
            if spell and spell[0].isalpha() and catalog.skill_for(spell) is None:
                bad.append(f"Syntax casts no spell: {spell}")
    for ref in references(text):
        if not lookup(catalog.entries, MAX_LEVEL, ref):
            bad.append(f"refers to help {ref}, which doesn't exist")
    return list(dict.fromkeys(bad))


def orphans(scope: list[HelpEntry], catalog: Catalog) -> list[Gap]:
    """Entries none of whose keywords names anything: not a command (or its abbreviation), skill, spell, group,
    class, race, social, known topic or a topic the game asks for, nor mentioned by any other entry. Help for
    something that no longer exists, or that nobody can find."""
    known = ({c.name for c in catalog.commands} | set(catalog.skills) | set(catalog.groups) | set(catalog.classes)
             | {r.lower() for r in catalog.races} | {s.lower() for s in catalog.socials} | set(CONCEPTS)
             | set(catalog.source_topics) | catalog.source_strings | {"!"})
    texts = {id(e): _norm(e.text) for e in catalog.entries}

    def mentioned(name: str, e: HelpEntry) -> bool:
        pat = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
        return any(pat.search(t) for k, t in texts.items() if k != id(e))

    def real(name: str, e: HelpEntry) -> bool:
        if name in known or name.removesuffix("s") in known:
            return True
        if len(name) >= 3 and (catalog.command_for(name) or catalog.skill_for(name)) is not None:
            return True
        return mentioned(name, e)

    return [Gap("orphan", e.label, f"Help {e.label[:50]} is about nothing in the game", "low",
                f"No keyword of {e.label} ({e.where}) is a command, skill, spell, group, class, race, social or "
                f"known topic, and no other help mentions it.", {"entry": _entry_ev(e)})
            for e in scope if e.names and not any(real(n, e) for n in e.names)]


def documented_in(entries: list[HelpEntry], topic: str) -> list[str]:
    """Entries with a "Syntax:" line for ``topic`` (help clantalk finds nothing, but CLANCHANNELS documents it)."""
    t = topic.lower()
    return [e.label for e in entries
            if any((m.group("rest").split() or [""])[0].lower() == t for m in _SYNTAX.finditer(strip_colour(e.text)))]


def entry_gaps(catalog: Catalog, immortal: bool) -> list[Gap]:
    """The per-entry checks, over the entries mortals can read (or, with ``immortal``, the immortal-only ones)."""
    scope = [e for e in catalog.entries if (e.level > LEVEL_HERO) == immortal]
    gaps = [g for g in shadowed(catalog.entries) if (g.evidence["entry"]["level"] > LEVEL_HERO) == immortal]
    gaps += duplicates(scope)
    if not immortal:
        gaps += unreachable(catalog.entries, catalog.topics(False))
        gaps += [Gap("unloaded", f, f"Help file {f} ({n} entries) isn't in area.lst, so the game never loads it",
                     "medium", "Add it to area/area.lst, or delete it.", {"file": f, "entries": n})
                 for f, n in catalog.unloaded.items()]
    for e in scope:
        refs = bad_refs(e, catalog)
        if refs:
            gaps.append(Gap("bad-ref", e.label, f"Help {e.label[:50]} names things that don't exist",
                            "low", "; ".join(refs), {"entry": _entry_ev(e), "refs": refs}))
        if bars := lost_bars(e.text):
            gaps.append(Gap("garbled", e.label, f"Help {e.label[:50]} loses {len(bars)} '|' (read as colour codes)",
                            "low", f"{e.where}: " + "; ".join(repr(b) for b in bars[:4]) + ". Write || for a bar.",
                            {"entry": _entry_ev(e), "bars": bars}))
    return gaps + orphans(scope, catalog)


# -- the live run -----------------------------------------------------------------------------------------------------
@dataclass
class HelpReport:
    scope: str
    topics: int = 0
    asked: int = 0
    gaps: list[Gap] = field(default_factory=list)
    new: set[str] = field(default_factory=set)  # signatures first seen this run
    resolved: list[str] = field(default_factory=list)  # titles of earlier gaps not seen this time
    static_agrees: int = 0  # topics where the files predicted exactly what the game showed
    errors: list[str] = field(default_factory=list)


def signature(scope: str, g: Gap) -> str:
    return f"help:{scope}:{g.kind}:{' '.join(g.key.lower().split())}"


def to_finding(scope: str, g: Gap, repro: str):
    from .findings import Finding

    return Finding(f"help-{g.kind}", signature(scope, g), g.title, g.severity, g.detail, repro,
                   g.evidence | {"scope": scope, "key": g.key})


def _is_no_help(reply: str) -> bool:
    """The game's "No help on that word." (perhaps with a tip or other unprompted output alongside)."""
    return NO_HELP.lower() in _norm(reply)


def check_reply(topic: Topic, reply: str, catalog: Catalog, trust: int) -> tuple[list[Gap], bool]:
    """Classify one live reply; also whether the help files predicted it exactly."""
    predicted = lookup(catalog.entries, trust, topic.name)
    shown = identify(reply, catalog.entries)  # first: unprompted output (a tip, a tick) may come along with it
    if shown is None and not _is_no_help(reply):
        return [Gap("mismatch", topic.name, f"help {topic.name} shows text the help files don't have", "medium",
                    " ".join(reply.split())[:300], {"predicted": _entry_ev(predicted), "reply": reply[:2000]})], False
    gaps = classify(topic, shown, catalog.entries, trust)
    if shown != predicted:
        gaps.append(Gap("mismatch", topic.name, f"help {topic.name}: the game and the help files disagree", "medium",
                        f"The files predict {predicted.label if predicted else NO_HELP!r}; the game shows "
                        f"{shown.label if shown else NO_HELP!r}.",
                        {"predicted": _entry_ev(predicted), "shown": _entry_ev(shown), "reply": reply[:2000]}))
    return gaps, shown == predicted


async def survey(bot, catalog: Catalog, topics: list[Topic], trust: int, rep: HelpReport) -> None:
    """Ask the game about each topic and classify what it shows: the live reply is the source of truth."""
    for t in topics:
        try:
            # A tick's bare prompt would otherwise end this reply early and every reply after it would be one behind:
            # drop what's waiting, and read on past prompts with nothing before them.
            await bot.conn.drain_output(quiet=0.05)
            reply = (await bot.do(f"help {t.name}", expect=r"\S", timeout=10)).text
        except Exception as e:  # noqa: BLE001 - one topic failing shouldn't end the survey
            rep.errors.append(f"help {t.name}: {type(e).__name__}: {e}")
            continue
        rep.asked += 1
        gaps, agrees = check_reply(t, reply, catalog, trust)
        rep.gaps += gaps
        rep.static_agrees += agrees


def select(catalog: Catalog, immortal: bool, only: list[str] | None) -> list[Topic]:
    if not only:
        return catalog.topics(immortal)
    by_name = {t.name: t for t in catalog.topics(False) + catalog.topics(True)}
    names = [" ".join(n.lower().split()) for n in only]
    return [by_name.get(n, Topic(n, "extra")) for n in names if n]


async def run(port: int = 9120, immortal: bool = False, record: bool = True, only: list[str] | None = None,
              catalog: Catalog | None = None) -> HelpReport:
    """Start a test MUD, ask a fresh level 1 character (or the director, with ``immortal``) for help on every
    topic, check the help entries themselves (on a full run), and record the gaps as findings."""
    from . import world as W
    from .director import Director
    from .names import bot_names, mob_words
    from .server import TestMud
    from .session import Bot, Profile

    catalog = catalog or Catalog.load()
    topics = select(catalog, immortal, only)
    rep = HelpReport("immortal" if immortal else "mortal", len(topics))
    async with TestMud(port=port) as mud:
        if immortal:
            d = await Director.create(mud)
            try:
                await survey(d.bot, catalog, topics, MAX_LEVEL, rep)
            finally:
                await d.close()
        else:
            [name] = bot_names("helper", 1, mob_words(W.load()))
            bot = Bot(name, "helppass1", host=mud.host, port=mud.port)
            await bot.enter(Profile(cls="mage"))
            try:
                await survey(bot, catalog, topics, 1, rep)
            finally:
                await bot.quit()
    if not only:
        rep.gaps += entry_gaps(catalog, immortal)
    if record:
        _record(rep, full=not only)
    return rep


def static_report(catalog: Catalog, immortal: bool = False) -> HelpReport:
    """What the help files alone predict, without a MUD (the live run checks it)."""
    rep = HelpReport("immortal" if immortal else "mortal")
    trust = MAX_LEVEL if immortal else 1
    for t in catalog.topics(immortal):
        rep.topics += 1
        rep.gaps += classify(t, lookup(catalog.entries, trust, t.name), catalog.entries, trust)
    rep.gaps += entry_gaps(catalog, immortal)
    return rep


def _record(rep: HelpReport, full: bool) -> None:
    from .findings import Journal
    from .repo import GameRepo
    from .store import Lore

    v = GameRepo().version()
    lore = Lore()
    try:
        j = Journal(lore.db)
        run_id = j.start_run("helps", f"Help coverage ({rep.scope})", v.commit, v.dirty)
        base = f"python -m xania_sim helps{' --immortal' if rep.scope == 'immortal' else ''}"
        sigs: set[str] = set()
        for g in rep.gaps:
            per_topic = g.kind in ("missing", "wrong-entry", "stub", "mismatch")
            f = to_finding(rep.scope, g, base + (f" --only '{g.key}'" if per_topic else ""))
            if f.signature in sigs:
                continue
            sigs.add(f.signature)
            if j.record(run_id, f, v.commit):
                rep.new.add(f.signature)
        if full:
            prefix = f"help:{rep.scope}:"
            rep.resolved = [t for s, t, st in lore.db.execute("SELECT signature, title, status FROM findings")
                            if s.startswith(prefix) and s not in sigs and st != "ignored"]
        counts: dict[str, int] = defaultdict(int)
        for g in rep.gaps:
            counts[g.kind.replace("-", "_")] += 1
        j.finish_run(run_id, topics=rep.topics, asked=rep.asked, findings=len(sigs), new=len(rep.new), **counts)
    finally:
        lore.close()


ORDER = ("missing", "wrong-entry", "unreachable", "unloaded", "shadowed", "mismatch", "stub", "duplicate", "bad-ref",
         "garbled", "orphan")


def summary(rep: HelpReport, limit: int = 30) -> str:
    """The gaps grouped by kind (missing ones by category); new findings are marked with *."""
    by_kind: dict[str, list[Gap]] = defaultdict(list)
    for g in rep.gaps:
        by_kind[g.kind].append(g)
    lines = [f"help coverage ({rep.scope}): {rep.asked}/{rep.topics} topics asked, {len(rep.gaps)} gaps"
             + (f", {len(rep.new)} new" if rep.new else "")
             + (f"; the help files predicted {rep.static_agrees} of {rep.asked} replies exactly" if rep.asked else "")]
    for kind in sorted(by_kind, key=lambda k: ORDER.index(k) if k in ORDER else 99):
        gaps = by_kind[kind]
        lines.append(f"\n{kind} ({len(gaps)}):")
        if kind == "missing":
            cats: dict[str, list[str]] = defaultdict(list)
            for g in gaps:
                mark = "*" if signature(rep.scope, g) in rep.new else ""
                cats[g.evidence.get("category", "?")].append(mark + g.key)
            for cat, keys in sorted(cats.items()):
                lines.append(f"  {cat} ({len(keys)}): {', '.join(keys[:limit])}{', ...' if len(keys) > limit else ''}")
            continue
        for g in gaps[:limit]:
            mark = "*" if signature(rep.scope, g) in rep.new else " "
            lines.append(f" {mark} {g.title}" + (f"\n      {g.detail[:160]}" if g.detail else ""))
        if len(gaps) > limit:
            lines.append(f"   ... and {len(gaps) - limit} more")
    if rep.resolved:
        lines.append(f"\nnot seen this time ({len(rep.resolved)}): " + "; ".join(rep.resolved[:limit]))
    lines += [f"error: {e}" for e in rep.errors[:10]]
    return "\n".join(lines)


def main(port: int = 9120, immortal: bool = False, record: bool = True, only: list[str] | None = None) -> HelpReport:
    rep = asyncio.run(run(port, immortal, record, only))
    print(summary(rep))
    return rep

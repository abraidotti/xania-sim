"""Unit tests for the command fuzzer's parser and argument generator (no MUD)."""

from __future__ import annotations

import random

from xania_sim.fuzz import (
    LONG,
    Command,
    Ctx,
    arg_shapes,
    build_plan,
    is_skipped,
    parse_commands,
    parse_socials,
)

SAMPLE = """
    add_command("north", do_north, Position::Type::Standing, 0, CommandLogLevel::Never, false);
    add_command("get", do_get, Position::Type::Resting);
    add_command("quit", do_quit);
    add_command("score", do_score);
    add_command("shout", do_shout, Position::Type::Resting, 3);
    add_command("advance", do_advance, Position::Type::Dead, ML, CommandLogLevel::Always);
    add_command("peace", do_peace, Position::Type::Dead, L5);
    add_command("holylight", do_holylight, Position::Type::Dead, IM);
    add_command("'", do_say, Position::Type::Resting, 0, CommandLogLevel::Normal, false);
"""


def test_parse_commands_basic_fields():
    cmds = {c.name: c for c in parse_commands(SAMPLE)}
    assert cmds["get"] == Command("get", "do_get", "Resting", 0, True)
    # defaults when omitted: position Dead, level 0, show true
    assert cmds["quit"] == Command("quit", "do_quit", "Dead", 0, True)
    assert cmds["score"].position == "Dead"


def test_parse_commands_levels_and_show():
    cmds = {c.name: c for c in parse_commands(SAMPLE)}
    assert cmds["shout"].level == 3
    assert cmds["advance"].level == 100  # ML = MAX_LEVEL
    assert cmds["peace"].level == 95  # L5 = MAX_LEVEL - 5
    assert cmds["holylight"].level == 92  # IM = LEVEL_IMMORTAL
    assert cmds["north"].show is False
    assert cmds["'"].name == "'"  # symbol commands parse too


def test_parse_commands_dedupes_by_name():
    src = SAMPLE + '\n    add_command("north", do_north, Position::Type::Standing, 0);'
    names = [c.name for c in parse_commands(src)]
    assert names.count("north") == 1


def test_parse_socials():
    are = ("#SOCIALS\n\nsmile\nYou smile.\n$n smiles.\n$\n$\n#\n\n"
           "grin\nYou grin.\n$n grins.\n$\n#\n\n#0\n#$\n")
    assert parse_socials(are) == ["smile", "grin"]


def test_is_skipped():
    quit_cmd = Command("quit", "do_quit")
    assert is_skipped(quit_cmd, immortal=False)  # always skipped
    force = Command("force", "do_force", level=93)
    assert is_skipped(force, immortal=False) is None  # not skipped when mortal-only run
    assert is_skipped(force, immortal=True)  # skipped when driving the director
    assert is_skipped(Command("get", "do_get"), immortal=True) is None


def test_arg_shapes_deterministic_and_cover_cases():
    ctx = Ctx(self_name="Fuzzera")
    a = arg_shapes(ctx, random.Random("7:get"))
    b = arg_shapes(ctx, random.Random("7:get"))
    assert a == b  # same seed -> same shapes
    assert "" in a and "all" in a and "all.x" in a and "2.sword" in a
    assert "self" in a and "Fuzzera" in a and "dawnstone" in a
    assert "0" in a and "-1" in a and "999999999" in a
    assert LONG in a and any("%s" in s for s in a) and any("|R" in s for s in a)
    assert any(c > "\u007f" for s in a for c in s)  # unicode present


def test_arg_shapes_differ_by_command_seed():
    ctx = Ctx(self_name="Fuzzera")
    assert arg_shapes(ctx, random.Random("7:get")) != arg_shapes(ctx, random.Random("7:drop"))


def test_build_plan_scopes_and_skips():
    cmds = parse_commands(SAMPLE)
    ctx = Ctx(self_name="Fuzzera")
    # mortal run: immortal-level commands (advance/peace/holylight) are left out of the plan entirely
    plan, skipped = build_plan(cmds, ["smile"], ctx, seed=1, immortal=False, only=None)
    names = {c.name for c in plan}
    assert "get" in names and "score" in names and "smile" in names
    assert "advance" not in names and "peace" not in names and "holylight" not in names
    assert "quit" in skipped  # skipped with a reason
    assert all(c.scope == "mortal" for c in plan)

    # immortal run: the immortal commands appear with the immortal scope
    plan2, _ = build_plan(cmds, [], ctx, seed=1, immortal=True, only=None)
    imm = {c.name: c.scope for c in plan2}
    assert imm.get("peace") == "immortal" and imm.get("holylight") == "immortal"
    assert imm.get("get") == "mortal"


def test_build_plan_only_filters():
    cmds = parse_commands(SAMPLE)
    ctx = Ctx(self_name="Fuzzera")
    plan, _ = build_plan(cmds, ["smile"], ctx, seed=1, immortal=False, only={"get", "smile"})
    assert {c.name for c in plan} == {"get", "smile"}

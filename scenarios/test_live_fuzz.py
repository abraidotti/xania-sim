"""The command fuzzer, end to end on a small, safe set of commands: it should finish without crashing xania."""

import pytest

from xania_sim.fuzz import fuzz

pytestmark = pytest.mark.live

# Read-only / harmless commands only: enough to exercise the fuzzer end to end without tripping a known crash
# (e.g. "get all" aborts this debug build, act_obj.cpp do_get; that is what the real run is for).
SAFE = {"look", "score", "inventory", "consider", "say", "smile", "emote", "time", "who"}


async def test_fuzz_small_set_does_not_crash():
    rep = await fuzz(seed=1, minutes=5, immortal=False, only=SAFE, port=9110, record=False)
    assert rep.tried > 0, "no commands were tried"
    assert rep.commands >= len(SAFE) - 1, f"expected most of the only-set to run, got {rep.commands}"
    assert not rep.crashes, "xania crashed:\n" + "\n".join(c.report for c in rep.crashes)

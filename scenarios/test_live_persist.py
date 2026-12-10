"""Save/load round trips (persist.py): a richly equipped character quits and logs back in unchanged."""

import pytest

from xania_sim.persist import Rig, trip_linkdead, trip_quit
from xania_sim.server import TestMud

pytestmark = pytest.mark.live


async def test_quit_round_trip_keeps_the_character():
    async with TestMud(port=9130) as mud:
        rig = Rig(mud, "Keeperq")
        assert await rig.open() == []
        res = await trip_quit(rig)
        assert not res.crash, res.crash
        assert not res.anomalies, res.anomalies
        assert res.unexpected == [], [str(c) for c in res.unexpected]
        # the key and the level-86 shield are the only things save.cpp drops
        lost = {str(c.before) for c, _ in res.expected if c.after is None}
        assert any("key" in x for x in lost) and any("Arbiter" in x for x in lost), lost
        before = res.before["-"]
        assert before["containers"]["bag/box"] and before["affects"] and before["equipment"]
        res = await trip_linkdead(rig, wait=5)
        assert not res.crash and res.unexpected == [], [str(c) for c in res.unexpected]
        assert rig.bot.reconnected
        await rig.director.close()

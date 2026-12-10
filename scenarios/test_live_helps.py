"""Help coverage on a live test MUD: a bot asks for help on a few topics, and what the game shows is what the help
files predict (present, a prefix match shadowing its own entry, missing)."""

import pytest

from xania_sim import helps as H

pytestmark = pytest.mark.live
TOPICS = ["bash", "magic missile", "ar", "pick lock", "sit", "clantalk"]


async def test_help_survey_matches_the_files():
    catalog = H.Catalog.load()
    rep = await H.run(port=9120, record=False, only=TOPICS, catalog=catalog)
    assert rep.asked == len(TOPICS) and not rep.errors, rep.errors
    assert rep.static_agrees == len(TOPICS), H.summary(rep)
    assert not [g for g in rep.gaps if g.kind == "mismatch"], H.summary(rep)
    kinds = {(g.kind, g.key) for g in rep.gaps}
    assert not {k for k, t in kinds if t in ("bash", "magic missile", "ar")}, kinds
    first = H.lookup(catalog.entries, 1, "pick lock")
    if first is not None and not first.exact("pick lock"):
        assert ("wrong-entry", "pick lock") in kinds  # OPEN CLOSE LOCK UNLOCK PICK answers before PICK LOCK
    for topic in ("sit", "clantalk"):  # no help in today's files; the game must agree either way
        assert (("missing", topic) in kinds) == (H.lookup(catalog.entries, 1, topic) is None), kinds

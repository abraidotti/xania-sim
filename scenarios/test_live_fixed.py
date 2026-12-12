"""Xania bugs that were fixed upstream, kept as live regression checks: each test passes while the fix holds and
fails (recording the crash as a finding, if there is one) if the bug comes back. They began in test_live_bugs.py,
pinning each bug, and were flipped when its fix was merged."""

import asyncio
import re

import pytest
from xania_explorer import api

from xania_sim.activities.move import Navigator
from xania_sim.activities.practice import practice_rooms
from xania_sim.record.findings import crash_finding
from xania_sim.record.rooms import Fingerprints
from xania_sim.core.director import Director
from xania_sim.core.session import Bot, Profile

from conftest import RUNS  # every bot keeps a transcript, so a failure in a full run can be read afterwards


async def _crashes_after(mud, bot, command) -> bool:
    try:
        await bot.do(command, timeout=5)
    except Exception:  # noqa: BLE001 - the connection may hang or close as xania dies
        pass
    for _ in range(40):
        if not mud.alive():
            return True
        await asyncio.sleep(0.25)
    return False


async def _regressed(mud, found, repro: str, what: str) -> str:
    """xania died: record it as a finding, restart the MUD for the next test, and return the crash report."""
    report = mud.crash_report()
    found.append(crash_finding(report, repro, what))
    await mud.restart()
    return report


async def test_get_all_in_an_empty_room_survives(mud, names, found):
    """act_obj.cpp do_get read ``arg1[3]`` of "all" when nothing was found (abraidotti/xania#1), aborting debug
    builds. Fixed upstream in mattgodbolt/xania#307."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port, transcript_dir=RUNS)
    await bot.enter(Profile())
    crashed = await _crashes_after(mud, bot, "get all")
    if crashed:
        report = await _regressed(mud, found, "python -m pytest scenarios/test_live_fixed.py -k get_all",
                                  "A bot typed 'get all' in an empty room (a regression check for xania#307).")
        pytest.fail(f"'get all' crashes xania again (mattgodbolt/xania#307 regressed):\n{report}")
    await bot.close()


async def test_practice_empty_quotes_at_a_trainer_survives(mud, names, found, world):
    """act_info.cpp do_practice -> lookup.cpp skill_lookup read ``name[0]`` of the empty view ``practice ''`` makes
    (abraidotti/xania#7). Fixed upstream in mattgodbolt/xania#310: an empty name matches nothing."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port, transcript_dir=RUNS)
    await bot.enter(Profile())
    nav = Navigator(bot, world, Fingerprints(world))
    await nav.locate()
    dist = api.distances(world, nav.here) if nav.here is not None else {}
    rooms = sorted((v for v in practice_rooms(world) if v in dist), key=lambda v: dist[v])
    at_trainer = crashed = False
    for room in rooms[:4]:
        if not (await nav.walk_to(room)).reached:
            continue
        # A real practice first: proves a trainer is here (and that the bot has sessions) before the odd one.
        r = await bot.do("practice sword", expect=r"You practice|already learned|can't practice|can't do that here|"
                                                  r"no practice sessions")
        if "can't do that here" in r.text:
            continue
        at_trainer = "no practice sessions" not in r.text
        if at_trainer:
            crashed = await _crashes_after(mud, bot, "practice ''")
        break
    if crashed:
        report = await _regressed(mud, found, "python -m pytest scenarios/test_live_fixed.py -k practice_empty",
                                  "A bot typed practice '' at a trainer (a regression check for xania#310).")
        pytest.fail(f"practice '' crashes xania again (mattgodbolt/xania#310 regressed):\n{report}")
    await bot.close()
    if not at_trainer:
        pytest.skip("no trainer with a session to spare was reached; the check didn't run")


async def test_empty_reply_at_each_lobby_prompt_survives(mud, names, found):
    """MudImpl.cpp nanny read ``argument[0]`` of an empty reply at five lobby prompts (abraidotti/xania#3), aborting
    debug builds. Fixed upstream in mattgodbolt/xania#308: an empty reply asks again. One connection per prompt,
    as the lobby trial does (``python -m xania_sim lobby``); the MUD restarts after any crash."""
    from xania_sim.core.telnet import Connection
    from xania_sim.trials.lobby import PASSWORD, PROMPTS, _press_enter, to_prompt

    died: list[str] = []
    for target, (state, line) in PROMPTS.items():
        name = names()
        first = conn = None
        try:
            if target == "break_connect":  # the character has to be playing already
                first = Bot(name, PASSWORD, host=mud.host, port=mud.port)
                await first.enter(Profile())
            conn = await Connection.open(mud.host, mud.port)
            await to_prompt(conn, target, name)
            alive, _ = await _press_enter(mud, conn)
        finally:
            for c in (conn, first):
                if c is not None:
                    try:
                        await asyncio.wait_for(c.close(), timeout=5)
                    except Exception:  # noqa: BLE001
                        pass
        if not alive:
            died.append(f"{state} (MudImpl.cpp:{line})")
            await _regressed(mud, found, "python -m pytest scenarios/test_live_fixed.py -k empty_reply_at_each_lobby",
                             f"An empty reply at the {state} lobby prompt (a regression check for xania#308).")
    if died:
        pytest.fail(f"an empty reply at a lobby prompt crashes xania again (mattgodbolt/xania#308 regressed): "
                    f"{', '.join(died)}")


async def _read_paged(bot, command: str) -> bool:
    """Send ``command`` on the raw connection (Bot.do presses Return at a pager prompt by itself) and say whether
    the pager stopped at "[Hit Return to continue]" before the next prompt."""
    from xania_sim.core import parsers as P

    await bot.conn.drain_output()
    await bot.conn.send(command)
    _, m = await bot.conn.expect(P.PROMPT, P.HIT_RETURN, timeout=10)
    paged = m.re is P.HIT_RETURN
    if paged:
        await bot.conn.send("")
        await bot.conn.expect(P.PROMPT, timeout=10)
    return paged


async def _post_note(bot, subject: str, lines: list[str]) -> None:
    await bot.do("note clear")
    await bot.do("note to all")
    await bot.do(f"note subject {subject}")
    for line in lines:
        await bot.do(f"note + {line}".rstrip())
    await bot.do("note post")


async def test_pager_holds_back_nothing_but_trailing_blank_lines(mud, names):
    """Descriptor.cpp's pager trimmed only the last trailing blank line, so text ending in several blank lines made
    the reader press Return to see nothing (mattgodbolt/xania#225). Fixed upstream in mattgodbolt/xania#319. With
    ``scroll 10`` (8 lines a page): a note of 8 lines then 3 blank ones must not page; a control note of 9 lines
    must, which shows the page size is what this check assumes."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile())
    await bot.do("scroll 10")
    await _post_note(bot, "control", [f"control line {i}" for i in range(1, 10)])
    await _post_note(bot, "blanks", [f"line {i}" for i in range(1, 9)] + ["", "", ""])
    control_paged = await _read_paged(bot, "note read 0")
    blanks_paged = await _read_paged(bot, "note read 1")
    await bot.close()
    if not control_paged:
        pytest.fail("the 9-line control note didn't page with scroll 10, so this check can't tell anything")
    if blanks_paged:
        pytest.fail("a note ending in blank lines stops at the pager again, with nothing left to show "
                    "(mattgodbolt/xania#319 regressed)")


async def test_at_room_quit_leaves_no_ghost(mud, names, found):
    """act_wiz.cpp do_at put the immortal back in their room after ``at <room> quit`` had extracted them, so the room
    kept a pointer to a freed char and the next update that walked it read freed memory (abraidotti/xania#18,
    ``heap-use-after-free`` in aggr_update on a Debug build). Fixed upstream in mattgodbolt/xania#323."""
    d = await Director.create(mud)
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile())
    await d.goto(3001)
    await d.bring(bot.name)
    try:
        await d.bot.do("at 3054 quit", timeout=5)
    except Exception:  # noqa: BLE001 - quitting closes the immortal's connection
        pass
    await d.bot.close()
    crashed = False
    for _ in range(3):  # each look walks 3001's people while aggr_update keeps running
        if await _crashes_after(mud, bot, "look"):
            crashed = True
            break
    if crashed:
        report = await _regressed(mud, found, "python -m pytest scenarios/test_live_fixed.py -k at_room_quit",
                                  "An immortal in 3001 with a player typed 'at 3054 quit', then the player looked "
                                  "(a regression check for xania#323).")
        pytest.fail(f"'at <room> quit' crashes xania again (mattgodbolt/xania#323 regressed):\n{report}")
    await bot.close()


async def test_cast_empty_quotes_survives(mud, names, found):
    """magic.cpp do_cast -> lookup.cpp skill_lookup: ``cast ''`` anywhere, like practice ''. Fixed upstream in
    mattgodbolt/xania#310."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port, transcript_dir=RUNS)
    await bot.enter(Profile())
    crashed = await _crashes_after(mud, bot, "cast ''")
    if crashed:
        report = await _regressed(mud, found, "python -m pytest scenarios/test_live_fixed.py -k cast_empty",
                                  "A bot typed cast '' (a regression check for xania#310).")
        pytest.fail(f"cast '' crashes xania again (mattgodbolt/xania#310 regressed):\n{report}")
    await bot.close()


async def test_autoloot_of_a_corpse_with_something_in_it_survives(mud, names, found):
    """act_obj.cpp do_get (abraidotti/xania#1): autoloot runs ``get all corpse``, and for each object in the corpse
    the undroppable-item guard read ``arg1[3]`` of "all". Fixed upstream in mattgodbolt/xania#307. The director
    makes sure the mob carries something: a beggar given a small sword, killed by a level-30 bot with autoloot on."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port, transcript_dir=RUNS)
    await bot.enter(Profile())
    await bot.set_autoloot(True)
    d = await Director.create(mud)
    try:
        # The Dump: not a safe room, and no-mob, so nothing wanders in. In Temple Square, Concordius and his eagle
        # Aquila walk by, and Aquila killed the level 30 bot mid-fight with one claw (it failed full runs that way).
        await d.goto(3030)
        await d.bring(bot.name)
        await d.do("load mob 3065", expect=r"Ok\.|No mob")  # a beggar (level 1, sentinel)
        r = await d.give_obj("beggar", 3021, "sword")  # a small sword (Midgaard)
        assert "You give" in r, r
        await d.advance(bot.name, 30)  # so the level-1 beggar dies in the first round or two
    finally:
        await d.close()
    # The fight takes a few rounds; autoloot runs when the beggar dies. Wait for whichever comes first: xania dying,
    # or the sword in the bot's inventory (looted, so the guard ran and survived).
    looted = crashed = False
    try:
        await bot.do("kill beggar", timeout=5)
    except Exception:  # noqa: BLE001
        pass
    for _ in range(15):
        await asyncio.sleep(3)
        if not mud.alive():
            crashed = True
            break
        try:
            inv = await bot.do("inventory", expect=r"You are carrying", timeout=5)
        except Exception:  # noqa: BLE001 - the connection may close as xania dies
            continue
        if "a small sword" in inv.text.split("You are carrying", 1)[-1]:  # not the bot's title ("the Swordpupil")
            looted = True
            break
    if crashed:
        report = await _regressed(mud, found, "python -m pytest scenarios/test_live_fixed.py -k autoloot_of_a_corpse",
                                  "A bot with autoloot on killed a mob carrying a sword (a regression check for "
                                  "xania#307).")
        pytest.fail(f"autoloot crashes xania again (mattgodbolt/xania#307 regressed):\n{report}")
    await bot.close()
    assert looted, "the beggar wasn't killed and looted in 45 s, so the check didn't run"


# DamageMessages.cpp: the verbs only DamageType::Fire uses (none of them is a generic, DamageType::None, verb).
FIRE_VERBS = {"touches", "hurts", "stings", "scalds", "blisters", "burns", "torches", "sizzles", "frazzles", "bakes",
              "grills", "roasts", "sears", "chars", "BRANDS", "MELTS", "ENGULFS", "NUKES", "ATOMIZES"}


# SkillTables.cpp: the damage noun each spell's messages use ("Your harm spell hits...", "Your spell hits...").
NOUNS = {"harm": "harm spell", "cause critical": "spell"}


async def _cast(bot: Bot, spell: str, mob: str) -> str:
    """What one cast at ``mob`` did: "unaffected", or the verb of the hit (else the reply, for the failure)."""
    noun = NOUNS[spell]
    r = await bot.do(f"cast '{spell}' {mob}", timeout=20,
                     expect=rf"unaffected by your {noun}|Your {noun} (?:does )?\W*\w+\W* (?:things to )?the [\w ]*{mob}|"
                            r"lost your concentration|"
                            r"aren't here|enough mana|You can't")
    if re.search(rf"unaffected by your {noun}", r.text):
        return "unaffected"
    # big hits: "<<<  ERADICATES  >>>", and the biggest: "does UNSPEAKABLE things to"
    m = re.search(rf"Your {noun} (?:does )?\W*(\w+)\W* (?:things to )?the [\w ]*{mob}", r.text)
    return m.group(1) if m else f"?? {r.text.strip()}"


async def test_harm_deals_harm_damage_like_the_rest_of_its_group(mud, names):
    """magic.cpp spell_harm dealt DamageType::Fire from d165e77 (abraidotti/xania#11) while the rest of the Harmful
    group (cause light/serious/critical) dealt Harm, which DamageTolerance.cpp checks against the Magic tolerance.
    #11's option A, restoring DamageType::Harm, was merged upstream as mattgodbolt/xania#312. Immunity shows the type
    exactly ("$N is unaffected by your harm"), so a controlled pair:

    - the snotling (13015, Flying Citadel, level 20): immune to Magic (its area flags), no Fire tolerance;
    - the red bat (4151, Moria, level 7): immune to Fire, no Magic tolerance;

    each cast at by a level-30 cleric with harm and cause critical at 100% (so no cast fails), in Temple Square.
    cause critical is the control, and harm must now behave like it: it can't touch the snotling, does hurt the bat,
    and doesn't use a fire verb. Each cast gets a freshly loaded mob, since one hit can kill the bat."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port, transcript_dir=RUNS)
    await bot.enter(Profile(cls="cleric"))
    d = await Director.create(mud)
    seen: dict[tuple[str, str], str] = {}
    try:
        await d.goto(3005)  # Temple Square: lit, not a safe room
        await d.bring(bot.name)
        await d.advance(bot.name, 30)
        for spell in ("harm", "cause critical"):
            await d.set_skill(bot.name, spell, 100)
        for vnum, mob in ((13015, "snotling"), (4151, "bat")):
            for spell in ("harm", "cause critical"):  # a fresh mob for each, the only one in the room
                await d.restore(bot.name)
                r = await d.do(f"load mob {vnum}", expect=r"Ok\.|No mob")
                assert "Ok." in r, r
                seen[mob, spell] = await _cast(bot, spell, mob)
                await d.peace()
                await d.do(f"purge {mob}", expect=None)
    finally:
        try:
            await d.peace()
            await d.restore(bot.name)
        finally:
            await d.close()
    await bot.close()
    assert not any(v.startswith("??") for v in seen.values()), f"a cast neither hit nor was shrugged off, so the " \
                                                               f"check didn't run: {seen}"
    # the control: Harm damage checks Magic
    assert seen["snotling", "cause critical"] == "unaffected", seen
    assert seen["bat", "cause critical"] != "unaffected", seen
    # harm, the same
    assert seen["snotling", "harm"] == "unaffected", (
        f"harm hurts a Magic-immune mob again: it deals Fire damage (mattgodbolt/xania#312 regressed). {seen}")
    assert seen["bat", "harm"] != "unaffected", seen
    assert seen["bat", "harm"] not in FIRE_VERBS, seen


async def test_dragon_race_mobs_have_a_tail(mud):
    """mattgodbolt/xania#317: the dragon race had wings and scales but no tail, so dragon-race mobs (and players)
    had no tail to be hit on or, later, to attack with (#258). A draconian warrior (13011, race dragon) is loaded
    next to the director; `stat mob` lists its body parts (act_wiz.cpp do_mstat's "Parts:" line)."""
    d = await Director.create(mud)
    try:
        await d.goto(3001)
        r = await d.do("load mob 13011", expect=r"Ok\.|No mob")
        assert "Ok." in r, r
        r = await d.do("stat mob draconian", expect=r"Parts: .*")
        await d.do("purge draconian", expect=r"Ok\.|.*")
    finally:
        await d.close()
    parts = re.search(r"Parts: (.*)", r).group(1)
    assert "wings" in parts and "scales" in parts, f"not a dragon-race mob? Parts: {parts}"
    assert "tail" in parts, f"the dragon race has no tail again. Parts: {parts}"

async def test_a_vampiric_weapon_drains_at_level_20(mud, names):
    """mattgodbolt/xania#311: vampiric drain was (damage / 100) * 10, so below about level 65 (hits under 100) it
    drained nothing: 0 in 98 hits with the black demon blade at level 20. Now 5% of each hit, rounded, with a
    "$p drinks from $N." message. Uses the weapon trial's own setup (a knight with the blade against a beggar with
    30,000 hp, the bot's max hp raised so a drain is never capped) and accounting (hp change + damage taken)."""
    from xania_sim.core import world as W
    from xania_sim.trials import weapon

    world = W.load()
    obj = world.objects[4100]
    case = weapon.Case(4100, 20, obj.short_descr)
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile(cls="knight", alignment=weapon.alignment_for(obj)))
    d = await Director.create(mud)
    try:
        await weapon._setup(d, bot, world, case, "knight")
        await weapon._fight(bot, case, 15)
    finally:
        await d.goto(weapon.ARENA)
        await d.peace()
        await d.close()
        await bot.quit()
    assert case.hits, "the bot landed no hits in 15 rounds"
    assert case.hp_gained > 0, f"no drain in {len(case.hits)} hits {case.hits}: vampiric does nothing at level 20 again"
    assert case.drink_messages > 0, "hit points were drained, but the wielder saw no \"drinks from\" message"

async def test_bat_race_mobs_no_longer_list_dark_vision(mud):
    """mattgodbolt/xania#318 removed AffectFlag::DarkVision, which nothing ever read (seeing in the dark is
    infravision's job): the bat, cat, centipede and fox races lost it, and `stat` stopped listing it. A blue bat
    (4150, race bat) is loaded next to the director and stat'd; before the change its affects included dark_vision.
    Its other affects stay, so the stat line is still there to read."""
    d = await Director.create(mud)
    try:
        await d.goto(3001)
        r = await d.do("load mob 4150", expect=r"Ok\.|No mob")
        assert "Ok." in r, r
        r = await d.do("stat mob bat", expect=r"Affected by: .*")
        await d.do("purge bat", expect=r"Ok\.|.*")
    finally:
        await d.close()
    affects = re.search(r"Affected by: (.*)", r).group(1)
    assert "dark_vision" not in affects, f"the dark_vision flag is back. Affected by: {affects}"

async def test_quits_survive_a_tick_landing_in_the_same_pulse():
    """mattgodbolt/xania#309: a quitting char stays in char_list until the end of the pulse but kept its ``desc``,
    which the game loop had already freed; on the 1 pulse in 120 that's a tick, char_update followed it (ASan:
    heap-use-after-free in get_trust). Twelve bots create characters and quit in a loop for 4 minutes (Sim's churn
    trial, which runs its own test MUD). A probability, not a certainty: with 6 bots for 3 minutes, regress saw it
    crash 2 runs out of 3 before the fix (after about a minute), so twice the quits for a little longer should miss
    about one run in 20, if crashes scale with quits; regress shows whether they do. It didn't: the old build crashed
    in 1 of 2 runs (2026-12-10), so this is a manual crash check, not a proven regression check."""
    from xania_sim.trials.churn import churn

    rep = await churn(bots=12, minutes=4, port=9102)  # its own fresh MUD, as in test_live_activities (9101: server test)
    assert not rep.crashed, f"a quit crashed xania after {rep.quits} quits (mattgodbolt/xania#309 regressed?):\n" \
                            f"{rep.report[-1500:]}"
    assert rep.quits >= 150, f"only {rep.quits} quits in 4 minutes: too few to have met a tick ({rep.errors[:3]})"


DRACONIAN_ATTACK = r"^The draconian warrior's (?!tail)|^You (?:dodge|parry|block) the draconian warrior's"
TAIL = r"draconian warrior's tail \w+ (?:you|your)\b|sweeps you off your feet"


async def test_a_dragon_race_mob_attacks_with_its_tail(mud, names):
    """mattgodbolt/xania#322: mob_hit's Tail move (one of nine special moves a round) did nothing, as in ROM 2.4b6;
    now a mob with the Tail flag and a tail lashes at whoever it's fighting. A draconian warrior (13011, dragon race,
    Tail flag), raised to 30,000 hp, fights a level-36 bot until its tail attacks, for at most 150 s (probes saw
    3 tail attacks a minute at this level, so none in 150 s is very unlikely), and stops within a minute if the
    fight stalls. Lines like "Your slash hits the draconian warrior's tail" are #317's hit location, not the
    attack: only the tail's own damage and sweep lines count."""
    from xania_sim.trials import bout

    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile())
    d = await Director.create(mud)
    try:
        await bout.stage(d, bot, 36)
        await bout.load_mob(d, 13011, "draconian")
        seen = await bout.brawl(d, bot, "draconian", seconds=150, done=lambda text, secs: bool(
            bout.count(text, TAIL) or (secs > 60 and bout.count(text, DRACONIAN_ATTACK) < 10)))
    finally:
        await d.close()
        await bot.quit()
    rounds = bout.count(seen, DRACONIAN_ATTACK)
    tail = bout.count(seen, TAIL)
    assert tail or rounds >= 20, f"too little fighting to judge ({rounds} attack lines from the draconian)"
    assert tail > 0, f"no tail attack in {rounds} attack lines: the Tail move does nothing again (#322 regressed)"


HEADBUTT_LANDED = r"^Your headbutt \w+ the Minotaur High Lord"
HEADBUTT_BLINDED = r"^The Minotaur High Lord is blinded by the blood"
# The bot's own answer to "headbutt": landed or missed, or refused. Anchored, so the mob's headbutt ("You dodge the
# Minotaur High Lord's headbutt") doesn't count as the bot's reply.
HEADBUTT_REPLY = r"^Your headbutt|aren't here|still fighting|not a good idea|Try standing"


async def test_a_landed_headbutt_rarely_blinds_an_equal_level_victim(mud, names):
    """mattgodbolt/xania#315: a landed headbutt blinded every victim who could see, whatever the roll (`||` for
    `&&`): 56 of 56 in the PR's live run. Now only a level-adjusted roll under 5 does: about 4% at equal levels. A
    level-50 minotaur bot headbutts a freshly loaded level-50 minotaur (13017) to open each fight (headbutt refuses
    once a fight has started), up to 30 times. It stops as soon as it's decided: failing at the 5th blinding (5
    or more of 15 at 4% is about 1 run in 5,000), passing at 15 landed, or failing once 10 tries have landed
    fewer than 3.

    The mob is aggressive and, unblinded, out-fights the bot, so the bot gets 30,000 hit points (the blind roll
    only looks at levels), each fight is cut short once the headbutt's lines are in (the blinding line comes with
    them), and each try starts with the bot back in the arena, standing and restored. If the bot dies anyway,
    that's a setup problem, not #315."""
    from xania_sim.trials import bout

    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile(race="minotaur"))
    d = await Director.create(mud)
    seen = []
    try:
        await bout.stage(d, bot, 50, {"headbutt": 100})
        await d.set_char(bot.name, "hp", bout.MOB_HP)  # so the mob can't kill it; hit points don't touch the roll
        for tries in range(1, 31):
            await d.goto(bout.ARENA)
            await d.bring(bot.name)  # back from wherever it is (a bash, a death's respawn)
            await d.restore(bot.name)
            await d.goto(3001)
            await bot.do("stand", expect=r"stand|already|What\?")
            await bout.load_mob(d, 13017, "minotaur", hp=0)
            r = await bot.do("headbutt minotaur", expect=HEADBUTT_REPLY)
            this = [r.text, (await bot.listen(timeout=1)).text]  # a line or two may trail the reply's prompt
            await bout.clear(d, "minotaur")
            seen += this
            if bout.KILLED in "\n".join(this):
                pytest.fail(f"the bot was killed on try {tries}: the fights run too long (a setup problem, not #315)")
            text = "\n".join(seen)
            landed, blinded = bout.count(text, HEADBUTT_LANDED), bout.count(text, HEADBUTT_BLINDED)
            if blinded >= 5 or landed >= 15 or (tries >= 10 and landed < 3):
                break
    finally:
        await d.close()
        await bot.quit()
    # Counted over everything seen: a reply's lines can arrive with the next command's, and the mob headbutts too.
    text = "\n".join(seen)
    landed, blinded = bout.count(text, HEADBUTT_LANDED), bout.count(text, HEADBUTT_BLINDED)
    refused = bout.count(text, r"still fighting|Try standing")
    assert landed >= 10 or blinded >= 5, (f"only {landed} of {tries} headbutts landed ({refused} refused: already "
                                          "fighting, or not standing): too few to judge")
    assert blinded < 5, (f"{blinded} of {landed} landed headbutts blinded an equal-level victim (about 4% "
                         "expected): the blind roll is ignored again (#315 regressed)")
"""Known Xania bugs, kept as live checks: each test passes while the bug is still there and fails (telling you to
retire or flip it) once a fix changes the behaviour. Fixed bugs move to test_live_fixed.py as regression checks.
The bots' autoloot default (off: they loot by hand) is checked here too."""

import asyncio
import re

import pytest

from xania_sim.core.director import Director
from xania_sim.core.session import Bot, Profile
from xania_sim.core.telnet import Connection


async def test_bots_turn_autoloot_off(new_bot):
    bot = await new_bot()
    r = await bot.do("autoloot", expect=r"Autolooting removed|Automatic corpse looting set")
    assert "Automatic corpse looting set" in r.text  # it was off: toggling turned it back on
    await bot.set_autoloot(False)


async def _who_line(bot: Bot, title: str) -> str:
    """Set ``title`` and return the bot's own line from ``who``: the name and title as act_info.cpp who_line_for
    joins them (``{name}{title}``, so the space before a title is whatever Char::set_title stored)."""
    r = await bot.do(f"title {title}", expect=r"^Ok\.")
    assert "Ok." in r.text, f"`title {title}` wasn't accepted:\n{r.text}"
    r = await bot.do("who", expect=r"[Pp]layers? found")
    line = next((ln for ln in r.text.splitlines() if re.search(rf"\] {bot.name}\b", ln, re.I)), "")
    assert line, f"the bot's own line isn't in `who`:\n{r.text}"
    return line[line.lower().index(bot.name.lower()):].rstrip()


async def test_title_abuts_every_punctuation_mark(mud, names):
    """Char::set_title (Char.cpp) puts a space between name and title unless the title starts with ``ispunct``, which
    is true for every printable non-alphanumeric character, so ``title (alt)`` shows as ``Name(alt)``
    (mattgodbolt/xania#174, since b70d655 in 2020; ROM only abutted ``. , ! ?``). Controls that hold either way: a
    title starting with a letter gets its space, and one starting with a comma abuts.

    Once fixed, the bracket line fails here: move this to test_live_fixed.py and flip it."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile())
    try:
        name = bot.name.capitalize()
        assert await _who_line(bot, "the tester") == f"{name} the tester", "a plain title lost its space"
        assert await _who_line(bot, ", the tester") == f"{name}, the tester", "a comma title no longer abuts"
        bracket = await _who_line(bot, "(sim alt)")
    finally:
        await bot.quit()
    if bracket == f"{name} (sim alt)":
        pytest.fail("looks fixed: a title starting with '(' gets its space (mattgodbolt/xania#174); "
                    "move me to test_live_fixed.py and flip me")
    assert bracket == f"{name}(sim alt)", f"unexpected who line for title '(sim alt)': {bracket!r}"


async def _fighting(d: Director, name: str, at: int | None = None) -> str:
    """Who ``name`` is fighting, from act_wiz.cpp do_mstat's "Fighting: <name>" line ("" for nobody). With ``at``,
    the lookup starts in that room (get_char_world tries the room first)."""
    r = await d.do(f"{f'at {at} ' if at else ''}stat mob {name}", expect=r"Fighting: .*")
    m = re.search(r"Fighting: (.*)", r)
    return "" if m is None or m.group(1).strip() == "(none)" else m.group(1).strip()


async def _attacked_within(d: Director, name: str, seconds: int, at: int | None = None) -> str:
    for _ in range(seconds):
        if who := await _fighting(d, name, at):
            return who
        await asyncio.sleep(1)
    return ""


async def test_dark_vision_does_nothing_an_aggressive_bat_ignores_a_lightless_player(mud, names):
    """AffectFlag::DarkVision is never read (abraidotti/xania#10, upstream mattgodbolt/xania#246). Moria's bats get it
    from their race and have no infravision, so in a dark room Char::can_see fails for them and aggr_update (which
    needs can_see) skips a player without a light. A controlled pair, same bot, same bats, same room:

    - room 4155 "The large tunnel" (flags Dark | Indoors), with a blue bat (4150, level 7, aggressive, sentinel)
      loaded on top of the bats its resets put there;
    - the bot, a level-10 human (no infravision; within aggr_update's `ch->level >= vch->level - 5` of the bats),
      first with no light: no fight for 15 s (aggr_update runs every pulse, 4 a second, and each bat rolls 50%, so a
      bat that could see the bot would attack within a second or two);
    - then holding its light again, which makes the room not dark (room->light > 0): the bats attack.

    Every new character starts holding a lit war banner (3365), so the bot takes it off first; the director has one
    too, so it stages the tunnel from Temple with `at` and `transfer <bot> 4155` and never stands in it. The lit half
    shows the stage can produce an attack, so the quiet unlit half means "couldn't see", not "never would".

    If dark vision ever works (#10's options B or C), the unlit half fails: flip or retire this test. Under option A
    (remove the flag) it keeps passing, and then pins that the removal changed nothing for players."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile())
    d = await Director.create(mud)
    try:
        await d.advance(bot.name, 10)  # enough hp for a few bites; still within the level-7 bats' reach
        r = await bot.do("remove banner", expect=r"You stop using|You aren't|can't remove")
        assert "You stop using" in r.text, f"the bot couldn't put its light away:\n{r.text}"
        # Staged from afar: the director's own banner would light the tunnel while the bot arrived.
        await d.goto(3001)
        await d.do("at 4155 load mob 4150", expect=r"Ok\.|No mob")
        await d.do(f"transfer {bot.name} 4155", expect=re.compile(r"^Ok\.$|They aren't here|No such location", re.M))

        look = await bot.do("look", expect=r"pitch black|\[Exits:")
        assert "It is pitch black" in look.text, f"room 4155 wasn't dark for the bot, the check can't run:\n{look.text}"
        unlit = await _attacked_within(d, bot.name, 15)

        if not unlit:  # the control: same bot, same bats, with a light
            r = await bot.do("wear banner", expect=r"You light|You hold|You can't|You do not have")
            assert "You light" in r.text, f"the bot couldn't light its banner again:\n{r.text}"
            lit = await _attacked_within(d, bot.name, 15)
        else:
            lit = ""
    finally:
        try:
            await d.do("at 4155 peace", expect=r"Ok\.")
            await d.restore(bot.name)
        finally:
            await d.close()
    await bot.close()
    assert not unlit, (f"{unlit} attacked a player without a light in a dark room: dark vision seems to work now "
                       "(abraidotti/xania#10 option B or C), flip or retire this test")
    assert lit, "no bat attacked even with a lit lantern in 15 s, so the stage is wrong and the check proved nothing"


async def test_permit_empty_name_crashes_debug_builds(mud):
    """act_wiz.cpp do_permit tests ``args.empty()``, then reads ``player[0]`` of the first argument; ``permit ''``
    makes that an empty view, so debug builds abort (draft fork issue, found 2026-12-10 by sweeping Builder's
    string_view detector over every function; the same mistake as cast '' in mattgodbolt/xania#310). Immortal-only
    (level L2). Passes while the bug is there; once a fix lands it fails: move it to test_live_fixed.py."""
    d = await Director.create(mud)
    r = await d.do("permit", expect=r"Permit whom\?")  # control: no argument at all is handled
    assert "Permit whom?" in r
    try:
        await d.do("permit ''", expect=None, timeout=4)
    except Exception:  # noqa: BLE001 - the connection hangs or closes as xania dies
        pass
    for _ in range(40):
        if not mud.alive():
            break
        await asyncio.sleep(0.25)
    crashed = not mud.alive()
    if crashed:
        report = mud.crash_report()
        await mud.restart()
        assert "do_permit" in report, f"xania died, but not in do_permit:\n{report}"
    else:
        await d.close()
    assert crashed, "permit '' no longer crashes xania: the bug looks fixed, so move this check to test_live_fixed.py"

async def test_reboot_sends_a_reconnected_player_to_the_login_screen(mud, names):
    """After a reconnect, xania never tells doorman the player is logged in (abraidotti/xania#30, upstream
    mattgodbolt/xania#178). Doorman logs a player back in after a reboot only if xania sent PACKET_AUTHORIZED for
    their connection, and only the MOTD step of the lobby sends it; check_reconnect (taking over a link-dead
    character, or answering Y to "connect anyway") skips the MOTD. A controlled pair in one reboot:

    - the control logs in normally; after the reboot doorman sends xania "Incoming reconnection ... for <name>";
    - the other player logs in, drops the link, and logs in again on a new connection ("Reconnecting."); after the
      reboot doorman sends a plain "Incoming connection", and the player sees the login screen.

    The director reboots xania (doorman and every connection stay up) and the test MUD starts it again
    (TestMud.relaunch_xania). The control logging back in shows the stage works, so the other player not being
    logged in means "doorman didn't know", not "nobody gets logged back in". Once fixed, the second player is logged
    back in too: move this check to test_live_fixed.py and flip it."""
    d = await Director.create(mud)
    control = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    back = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    again = None
    try:
        await control.enter(Profile())
        await back.enter(Profile())
        await d.advance(back.name, 2)  # a level 1 character isn't saved, and logging in again needs its file
        r = await back.do("save", expect=r"To Save is wisdom|must be at least")
        assert "To Save is wisdom" in r.text, f"{back.name} couldn't save:\n{r.text}"
        await back.close()  # link-dead

        again = await Connection.open(mud.host, mud.port)
        await again.expect(r"State thy name and enter the realm of Xania: ?$")
        await again.send(back.name)
        await again.expect(r"Password: ?$")
        await again.send(back.password)
        # "Reconnecting." takes over the link-dead character; if doorman hasn't closed the old link yet, xania asks
        # first, and Y goes through check_reconnect too.
        _, m = await again.expect(r"Reconnecting\.|Do you wish to connect anyway \(Y/N\)\? ?$")
        if m.group(0) != "Reconnecting.":
            await again.send("y")
            await again.expect(r"Reconnecting\.")

        await d.bot.conn.send("reboot")  # xania exits; doorman keeps every connection and waits for it
        await mud.relaunch_xania()
        log = ""
        for _ in range(20):  # doorman sends every channel together once xania has booted
            log = mud.log("xania")
            if f"for {control.name}." in log:
                break
            await asyncio.sleep(0.5)
    finally:
        for conn in (again, control.conn, back.conn, d.bot.conn):
            if conn:
                await conn.close()
    connects = "\n".join(ln for ln in log.splitlines() if "Incoming" in ln)
    assert "Incoming reconnection on channel" in log and f"for {control.name}." in log, (
        f"the control {control.name} wasn't logged back in after the reboot, so the stage is wrong and the check "
        f"proved nothing:\n{connects}")
    assert f"for {back.name}." not in log, (
        f"{back.name}, who had reconnected, was logged back in after the reboot: mattgodbolt/xania#178 looks fixed, "
        f"so move this check to test_live_fixed.py and flip it\n{connects}")


async def test_spec_guard_makes_frankenstein_attack_his_own_servant(mud, names):
    """special.cpp spec_guard attacks whoever in its room is fighting (not the guard) with the lowest alignment under
    300, whoever started it and whatever the guard's own alignment (as ROM 2.4b6 does). Doctor Frankenstein (18108,
    alignment -1000, spec_guard and AssistAlign) stands in The Lab (18103) with Igor (18107, -500), "waiting to help
    his master". When a good player (750, so never a candidate) fights Igor, Igor is the only candidate, so
    Frankenstein screams "PROTECT THE INNOCENT!!" and attacks Igor.

    It's a race: spec_guard runs every PULSE_MOBILE (4 s) and check_assist's AssistAlign makes him help Igor with a
    coin flip every PULSE_VIOLENCE (3 s), so each fight he joins one side or the other. Up to 8 fights, each stopped
    the moment he picks a side; it passes at the first attack on Igor. If he picked Igor even one fight in three, 8
    misses in a row would be about 4% likely. The control: he joins every fight within 12 s, so a fight without him
    means the stage is wrong, not the bug gone.

    Once fixed (guards judge the aggressor, or Frankenstein loses spec_guard), he always sides with Igor and this
    fails: move it to test_live_fixed.py and flip it."""
    bot = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await bot.enter(Profile(alignment="g"))
    d = await Director.create(mud)
    sides = []
    try:
        await d.advance(bot.name, 91)
        # survives Igor and the doctor together; do_mset is silent when it works
        await d.do(f"set char {bot.name} hp 30000", expect=None)
        await d.goto(3001)  # the director stays out of the Lab
        await d.do(f"transfer {bot.name} 18103", expect=re.compile(r"^Ok\.$|They aren't here|No such location", re.M))
        # "at 18103": get_char_world looks in the room first, so these find the Lab's Igor, not Igor the weaponsmith
        for mob in ("igor", "frankenstein"):  # do_mstat's "Room: <vnum>": both where their resets put them
            r = await d.do(f"at 18103 stat mob {mob}", expect=r"Room: \d+|They aren't here")
            assert re.search(r"Room: 18103\b", r), f"{mob} isn't in the Lab (18103), so the check can't run:\n{r}"
        # Igor hides (his file's affects HPQVX include hide), so a player without detect hidden can't target him:
        # he drops it here (do_visible), which changes nothing spec_guard or check_assist look at.
        await d.do("at 18103 force igor visible", expect=r"Ok\.|They aren't")
        for _ in range(8):
            await d.restore(bot.name)
            await d.do("at 18103 restore igor", expect=r"Ok\.|They aren't")
            # Read everything up to now (advance's level-ups page, and a pending pager would swallow the next
            # command): a say, and wait for its echo.
            await bot.do("say ready", expect=r"You say 'ready'", timeout=20)
            r = await bot.do("kill igor", expect=None)
            if not await _attacked_within(d, "igor", 3, at=18103):
                more = [(await bot.listen(1)).text for _ in range(3)]
                pytest.fail("the bot's attack on Igor didn't start a fight, so the check can't run:\n"
                            + r.text + "\n".join(more))
            side = await _attacked_within(d, "frankenstein", 12, at=18103)
            if not side:
                stats = [await d.do(f"at 18103 stat mob {m}", expect=r"Fighting: .*") for m in ("igor", "frankenstein")]
                pos = [ln for st in stats for ln in st.splitlines() if re.search(r"Position|Fighting|^Hp:", ln)]
                pytest.fail("Doctor Frankenstein joined no fight within 12 s, so the stage is wrong and proved "
                            f"nothing\nkill: {r.text}\n" + "\n".join(pos))
            sides.append(side)
            await d.do("at 18103 peace", expect=r"Ok\.")
            if "igor" in side.lower():
                break
    finally:
        try:
            await d.do("at 18103 peace", expect=r"Ok\.")
            await d.restore(bot.name)
        finally:
            await d.close()
    await bot.quit()
    print(f"Doctor Frankenstein attacked, fight by fight: {sides}")
    if not any("igor" in s.lower() for s in sides):
        pytest.fail(f"looks fixed: Doctor Frankenstein sided with Igor in all {len(sides)} fights ({sides}); "
                    "move me to test_live_fixed.py and flip me")


async def _guards_target(d: Director, room: int, seconds: int) -> str:
    """Who the first two cityguards in ``room`` fight within ``seconds`` ("" if neither joins a fight)."""
    for _ in range(seconds):
        for n in (1, 2):
            r = await d.do(f"at {room} stat mob {n}.cityguard", expect=r"Fighting: .*|They aren't here")
            m = re.search(r"Fighting: (.*)", r)
            if m and m.group(1).strip() != "(none)":
                return m.group(1).strip()
        await asyncio.sleep(1)
    return ""


async def _start_fight(d: Director, bot: Bot, room: int, mob: str) -> None:
    """``bot`` attacks ``mob`` in ``room``; fails the test if no fight starts."""
    await bot.do("say ready", expect=r"You say 'ready'", timeout=20)  # read everything first (see the skill)
    r = await bot.do(f"kill {mob}", expect=None)
    for _ in range(3):
        if (await _fighting(d, mob, at=room)):
            return
        await asyncio.sleep(1)
    pytest.fail(f"{bot.name}'s attack on {mob} didn't start a fight, so the check can't run:\n{r.text}")


async def test_spec_guard_attacks_a_neutral_player_but_not_a_good_one_for_the_same_fight(mud, names):
    """special.cpp spec_guard attacks the lowest-alignment fighter in its room if it's under 300 (abraidotti/xania#38).
    So for the same fight, against the Midgaard janitor (3061, alignment 900), a neutral player (0) is attacked and a
    good one (750) isn't. At the East Gate (3041), where two sentinel cityguards (3067, spec_guard) stand:

    - control: a good bot fights "the resident" (10088, -500, no affects, specs or assist flags), loaded there; the
      guards join against the resident. Every option on #38 keeps this, so a quiet guard here means a broken stage;
    - the same good bot fights the janitor: no guard joins in 12 s (spec_guard runs every 4 s and, with a candidate,
      always acts, so 3 chances);
    - a neutral bot fights the janitor: a guard attacks the bot.

    Both bots stay at level 1 (no advance, so no pager) with 30,000 hp, and the mobs get 30,000 hp too, so no fight
    ends early (the janitor is Wimpy and would flee). Once #38 changes the rule, one of the two janitor halves fails
    and says which way it changed: move this to test_live_fixed.py and flip it to the new behaviour."""
    room = 3041
    good = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    neutral = Bot(names(), "simpass1", host=mud.host, port=mud.port)
    await good.enter(Profile(alignment="g"))
    await neutral.enter(Profile(alignment="n"))
    d = await Director.create(mud)
    try:
        await d.goto(3001)  # the director stays out of the gate
        for bot in (good, neutral):
            await d.do(f"set char {bot.name} hp 30000", expect=None)  # silent when it works
            await d.restore(bot.name)
        await d.do(f"transfer {good.name} {room}", expect=re.compile(r"^Ok\.$|They aren't here|No such location", re.M))
        for vnum, kw in ((10088, "resident"), (3061, "janitor")):
            r = await d.do(f"at {room} load mob {vnum}", expect=r"Ok\.|No mob")
            assert "Ok." in r, f"couldn't load mob {vnum}: {r}"
            await d.do(f"at {room} set char {kw} hp 30000", expect=None)
            await d.do(f"at {room} restore {kw}", expect=r"Ok\.|They aren't")
        r = await d.do(f"at {room} stat mob 1.cityguard", expect=r"Room: \d+|They aren't here")
        assert re.search(rf"Room: {room}\b", r), f"no cityguard at the East Gate, so the check can't run:\n{r}"

        await _start_fight(d, good, room, "resident")
        control = await _guards_target(d, room, 12)
        await d.do(f"at {room} peace", expect=r"Ok\.")
        await d.do(f"at {room} purge resident", expect=None)
        assert "resident" in control.lower(), (
            f"the cityguards didn't join against an evil resident (they fought {control or 'nobody'}), so the stage "
            "is wrong and the check proved nothing")

        await _start_fight(d, good, room, "janitor")
        good_half = await _guards_target(d, room, 12)
        await d.do(f"at {room} peace", expect=r"Ok\.")

        await d.do(f"transfer {good.name} 3001", expect=re.compile(r"^Ok\.$|They aren't here", re.M))
        await d.do(f"transfer {neutral.name} {room}", expect=re.compile(r"^Ok\.$|They aren't here", re.M))
        await d.do(f"at {room} restore janitor", expect=r"Ok\.|They aren't")
        await _start_fight(d, neutral, room, "janitor")
        neutral_half = await _guards_target(d, room, 12)
    finally:
        try:
            await d.do(f"at {room} peace", expect=r"Ok\.")
        finally:
            await d.close()
    await good.quit()
    await neutral.quit()
    print(f"control: {control}; good vs janitor: {good_half or 'nobody'}; neutral vs janitor: {neutral_half or 'nobody'}")
    if good_half:
        pytest.fail(f"looks changed: a cityguard attacked {good_half} when a good player fought the janitor, so good "
                    "players are no longer exempt (abraidotti/xania#38 option C?); move me to test_live_fixed.py "
                    "and flip me")
    if not neutral_half:
        pytest.fail("looks changed: no cityguard attacked a neutral player fighting the janitor "
                    "(abraidotti/xania#38 option B?); move me to test_live_fixed.py and flip me")
    assert neutral.name.lower() in neutral_half.lower(), (
        f"a cityguard joined the neutral player's fight against the janitor, but attacked {neutral_half}")

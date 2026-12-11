"""Known Xania bugs, kept as live checks: each test passes while the bug is still there and fails (telling you to
retire or flip it) once a fix changes the behaviour. Fixed bugs move to test_live_fixed.py as regression checks.
The bots' autoloot default (off: they loot by hand) is checked here too."""

import asyncio
import re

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


async def _fighting(d: Director, name: str) -> str:
    """Who ``name`` is fighting, from act_wiz.cpp do_mstat's "Fighting: <name>" line ("" for nobody)."""
    r = await d.do(f"stat mob {name}", expect=r"Fighting: .*")
    m = re.search(r"Fighting: (.*)", r)
    return "" if m is None or m.group(1).strip() == "(none)" else m.group(1).strip()


async def _attacked_within(d: Director, name: str, seconds: int) -> str:
    for _ in range(seconds):
        if who := await _fighting(d, name):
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
